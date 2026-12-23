"""SQLite session/message persistence helpers.

本模块为 Agent 提供轻量级的会话持久化能力：
- sessions 表：保存会话元信息
- messages 表：保存具体的历史消息（按顺序存储）

这样不仅可以在进程退出后恢复上下文，还能为后续的 Context Compression
与跨 Session 记忆做基础。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Any, Literal

from text_tokenize import tokenize, TOKENIZE_VERSION


# ============================================================
# 三种"非正常结果"的占位文案
# ============================================================
# ============ 为什么要区分(2026-09-18 诊断,2026-10-16 实施) ============
# 用户实测:模型一次调了 2 个 terminal,用户按 /p 打断,历史里出现
#   [tool] [用户打断,工具未执行]   ← 第 1 个(其实**已经执行完了**)
#   [tool] [工具结果缺失:...]      ← 第 2 个
#
# 两个问题:
#   ① 第 1 个工具明明跑完了(result 已拿到、结果还打印给用户看了),
#      却被占位符顶掉 → 模型以为"未执行",与用户看到的不一致。
#   ② 下面这两种情况的**副作用风险完全不同**,不能用语义相近的文案:
#
#        SKIPPED_TEXT    工具没开始跑 → 肯定没副作用 → 重试安全
#        CANCELLED_TEXT  跑到一半中断 → 可能已改文件   → 重试危险
#
# 语义设计:
#   两者都以 [...] 开头,便于 lessons.NOOP_MARKERS 用前缀识别为"非成功";
#   但前缀不同,便于事后排查时一眼分清是哪一类。

# 工具**未执行**(用户打断时它还没轮到 / 批次里排在后面的)—— 无副作用
SKIPPED_TEXT = (
    "[未执行] 用户在它之前请求了中断,这次调用没有开始,"
    "因此不产生任何副作用。如果确实需要,可以安全地重新调用。"
)

# 工具**执行到一半被打断**(最坏情况:已经产生了副作用但结果未知)
CANCELLED_TEXT = (
    "[结果未知] 这次调用已开始执行,期间用户请求了中断,"
    "未取得完整结果。它可能已经产生了副作用(改文件 / 发请求等),"
    "请不要假设它成功了;需要的话先核实再决定下一步。"
)

INTERRUPT_UNKNOWN_TEXT = (
    "[结果未知] 用户请求了中断，无法确认这次调用是否开始或产生副作用。"
    "请先核实实际状态，再决定是否重试。"
)

# 缺失 tool 回复时补入的占位内容(**自愈场景** —— 不知道当时发生了什么)
#
# ============ 为什么前缀必须是「[结果未知]」(2026-12-13) ============
# 原文案:「[工具结果缺失:该次调用未执行或被中断]」
# 两个问题:
#
# ① 前缀对不上 NOOP_MARKERS
#    上面两段的注释写明了设计意图:「两者都以 [...] 开头,便于
#    lessons.NOOP_MARKERS 用前缀识别为"非成功"」。但 NOOP_MARKERS 收的是
#    「[未执行]」「[结果未知]」,而这条的前缀是「[工具结果缺失:...]」——
#    带冒号、且字面不同,一个都匹配不上。于是 is_tool_error() 对它返回
#    False,即**被判成成功**。
#
# ② 给模型的话不够明确
#    原文案说"未执行或被中断",把两种性质完全不同的情况并列在一起:
#      - 未执行   → 一定没有副作用,可以安全重试
#      - 执行了一半 → 可能已经改了文件 / 发了请求
#    模型分不清该不该先核实,最自然的反应是直接重试。
#
# 改后:沿用 CANCELLED_TEXT 的前缀「[结果未知]」(最坏情况假设),
# 措辞按"没有记录"来说 —— 这是自愈场景的真实处境:我们确实不知道。
#
# ============ 今天有没有造成实际后果 ============
# 没有。修复前实测过:这条占位由 repair_tool_pairing() 直接写进 history,
# 而 is_tool_error 的 4 个调用点拿的都是 dispatch() 的返回值,两条路不交汇。
# 所以是**潜在**不一致,不是已发生的错误 —— 但任何将来"读历史做判定"的
# 消费方都会读错,而且模型看到的话本身就有歧义。
MISSING_TOOL_REPLY = (
    "[结果未知] 这次调用的结果没有记录 —— 可能执行了也可能没有,"
    "无法确定是否产生了副作用。请不要假设它成功了;需要的话先核实再决定下一步。"
)

# 用户打断导致本轮工具循环中止时,chat() 的返回值。
# 为什么要有它(2026-11-25):打断必须真的停下并交还控制权,
# 但调用方(main/测试)需要能区分"正常完成"与"被打断中止"。
INTERRUPTED_TEXT = "[本轮已被用户中断，工具循环已停止]"

# 工具**已执行完成**、但期间用户请求了中断 —— 附在真实结果后面的旁注。
#
# 与上面两个占位符的区别:这里**不替换结果**,只在尾巴上加一句说明。
# 因为工具确实跑完了、可能已经产生了副作用,真实输出对模型判断
# "接下来该怎么办"是必要的(旧实现把它整个顶掉,信息就丢了)。
INTERRUPTED_RESULT_NOTE = (
    "\n\n[附注] 用户在这次调用执行期间请求了中断 —— "
    "命令已执行完毕,以上是它的真实输出。"
)



def repair_tool_pairing(history: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """修复 history 中 assistant.tool_calls 与 tool 消息的配对关系。

    ============ 为什么需要这个函数 ============
    OpenAI/DeepSeek 的 Chat Completions API 有一条硬性约束:

        assistant 消息里声明了 N 个 tool_calls,
        其**紧随其后**必须有 N 条 role="tool" 且 tool_call_id 一一对应的消息。

    违反任一条都会被拒:
      - 少回复  → 400 "An assistant message with 'tool_calls' must be
                       followed by tool messages responding to each
                       'tool_call_id'. (insufficient tool messages ...)"
      - 多回复/位置错 → 400 "Messages with role 'tool' must be a response
                             to a preceding message with 'tool_calls'"

    而工具循环存在若干"提前跳出"的出口(Ctrl+C 中断、/p 打断后提示词为空、
    handler 抛非 InterruptSignal 异常等),这些出口未必来得及给同一批里
    其余 tool_call 补上占位回复。一旦残缺的历史被落库,后续每次 resume
    都会稳定复现 400,属于"一次损坏,永久失效"。

    所以这里做**双向**修复:
      0. 删掉**尾部悬空块**:末尾是 assistant(tool_calls) 且**一个回复都没有**
         → 整块删除(理由见下"零回复"一节);
      1. 补:assistant.tool_calls 里缺 tool 回复的 → 补占位消息;
      2. 删:没有归属 assistant.tool_calls 的孤儿 tool 消息 → 丢弃
            (孤儿同样会触发 400);
      3. 顺带修正重复回复(同一 tool_call_id 出现多次时只保留第一条)。

    ============ 为什么"零回复的尾部"要删而不是补 ============
    零回复意味着这次调用**从来没发生过**——典型场景是进程被强杀在
    "assistant.tool_calls 已落库、tool 结果还没落库"之间(比如 terminal
    跑了个重启类命令把自己重启了)。这种情况补一条"结果缺失"占位有两个坏处:
      1. 每轮都往上下文里塞一次噪音,而且永远不会自愈;
      2. 更容易诱导模型**重新执行那个危险调用**——它看到"我声明过这个调用、
         结果缺失",最自然的反应就是再来一次(即无限重启循环)。

    边界(照 Hermes 的 strip_dangling_tool_call_tail):**只处理尾巴**。
    非尾部、或"有任一回复"的块一律走"补"——部分回复说明这次工具循环
    真在进行中,必须保持结构完整,好让它继续跑完。

    ============ 设计取舍 ============
    - 纯函数、不碰数据库、不改输入(返回新列表),便于单测与复用;
    - 幂等:对已合法的历史调用返回原顺序、零改动;
    - 只在"最小必要处"改动:补/删都发生在违规点,不动其他消息。

    返回 (修复后的历史, 统计字典)。统计字典字段:
      dropped_dangling / backfilled / dropped_orphans / dropped_duplicates / total
    """
    stats = {"dropped_dangling": 0, "backfilled": 0,
             "dropped_orphans": 0, "dropped_duplicates": 0, "total": 0}
    if not history:
        return history, stats

    # ---------- 第零遍:尾部悬空块 ----------
    # 必须在"补"之前判断:补齐之后就分辨不出"零回复"了。
    # 末尾是 assistant(tool_calls) 即说明它后面没有任何 tool 回复,整块删掉。
    history = list(history)
    while history:
        last = history[-1]
        if (last.get("role") == "assistant" and last.get("tool_calls")):
            stats["dropped_dangling"] += 1
            history.pop()
        else:
            break

    # ---------- 第一遍:按顺序重建,处理"补"与"去重" ----------
    out: list[dict[str, Any]] = []
    i = 0
    n = len(history)
    while i < n:
        msg = history[i]
        role = msg.get("role")

        # 非 assistant 的 tool 消息:先原样带过,第二遍再判孤儿
        if role != "assistant":
            out.append(msg)
            i += 1
            continue

        out.append(msg)
        declared = [tc.get("id") for tc in (msg.get("tool_calls") or [])]
        if not declared:
            i += 1
            continue

        # 紧随其后的连续 tool 消息块(收集同时去重:每个 id 只留第一条)
        i += 1
        seen: set[str] = set()
        while i < n and history[i].get("role") == "tool":
            tid = history[i].get("tool_call_id")
            if tid in seen:
                stats["dropped_duplicates"] += 1   # 同一 id 重复回复
            else:
                seen.add(tid)
                out.append(history[i])
            i += 1

        # 声明了但没回复的 → 补占位(保持声明顺序,插在该批次末尾)
        for tid in declared:
            if tid not in seen:
                out.append({
                    "role": "tool",
                    "tool_call_id": tid,
                    "content": MISSING_TOOL_REPLY,
                })
                stats["backfilled"] += 1

    # ---------- 第二遍:清理孤儿 / 位置非法的 tool 消息 ----------
    # ============ 为什么不能只按 id 判(2026-12-02 实测 400) ============
    # 原先这里用 owned 集合判"这个 id 有没有被声明过",声明过的就留下。
    # 但 API 约束不只是"有归属",而是**紧跟在声明它的 assistant 之后**。
    #
    # 实测故障(user 报 400 "Messages with role 'tool' must be a response to a
    # preceding message with 'tool_calls'"):
    #     assistant(tool_calls=[c1,c2]) → tool(c1) → user("插一句") → tool(c2)
    # 第一遍给 c2 补了占位,产出:
    #     assistant(c1,c2) → tool(c1) → tool(c2占位) → user → tool(c2真实)
    # c2 在 owned 里,所以第二遍把**最后那条真实的 c2** 也留下了 ——
    # 但它前面紧邻的是 user,API 照样 400。
    #
    # 改法:顺序扫,只认紧跟在 assistant 之后的连续 tool 块。
    # 一个块里每个 id 只收一次(重复的丢),块外的 tool 一律丢。
    cleaned: list[dict[str, Any]] = []
    i = 0
    m_total = len(out)
    while i < m_total:
        msg = out[i]
        if msg.get("role") != "assistant" or not msg.get("tool_calls"):
            if msg.get("role") == "tool":
                stats["dropped_orphans"] += 1     # 不在任何 assistant 之后
            else:
                cleaned.append(msg)
            i += 1
            continue

        # 进入一个 assistant(tool_calls) 块:收它紧跟着的连续 tool 消息
        cleaned.append(msg)
        declared = {tc.get("id") for tc in msg["tool_calls"] if tc.get("id")}
        answered: set[str] = set()
        i += 1
        while i < m_total and out[i].get("role") == "tool":
            tid = out[i].get("tool_call_id")
            if tid in declared and tid not in answered:
                cleaned.append(out[i])
                answered.add(tid)
            else:
                # id 无主,或同一 id 重复回复(第一遍已补过占位)
                stats["dropped_orphans"] += 1
            i += 1

    stats["total"] = (
        stats["dropped_dangling"] + stats["backfilled"]
        + stats["dropped_orphans"] + stats["dropped_duplicates"]
    )
    return cleaned, stats


# 中断收尾时补的合成 assistant 轮次内容
INTERRUPT_CLOSE_TEXT = "操作被中断。"


def close_interrupted_tool_sequence(
    history: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """若历史停在裸 tool 消息上,补一条合成 assistant 轮次,闭合这一轮。

    ============ 为什么需要 ============
    一次被中断的轮次可能停在"工具都回复了、但模型没来得及产出收尾发言",
    于是历史尾巴是 role="tool"。用户的下一条消息接上去,序列就成了

        ... tool → user

    这违反**角色交替**。OpenAI/DeepSeek 容忍,Gemini/Claude 这类严格 provider
    会据此幻觉续写并忽略前文,用户体感是"上下文丢了"(Hermes 源码注释引
    issue #48879 记录的就是这个现象)。

    ============ 为什么只在"追加 user 消息前"调用 ============
    工具循环**中途**尾巴是 tool 是**正常状态**——API 正等着模型对工具结果
    作回应。那时补一条假发言会插在 tool 与模型回答之间,语义被破坏。
    所以本函数只在"准备追加新的 user 消息"这一刻调用(见
    core.DummyAgent._append_user_turn 这个单点)。

    - 纯函数,不改输入(返回新列表),便于单测;
    - 幂等:尾巴不是 tool 时原样返回、changed=False。
    """
    if history and history[-1].get("role") == "tool":
        return history + [{"role": "assistant", "content": INTERRUPT_CLOSE_TEXT}], True
    return history, False


PREVIEW_TOOLS = frozenset({"read_file", "lookup_context"})


def preview_allowed(tool, action=None):
    return tool in PREVIEW_TOOLS or (tool == "plan" and action == "read")



class PendingAttemptError(RuntimeError):
    """An unresolved operation in this session must be checked first."""

    def __init__(self, session_id):
        self.session_id = session_id
        super().__init__("会话存在未决操作，请先核实。")


class ProtectedMemoryError(Exception):
    """会话删除会连带删除 P0 记忆。"""


@dataclass(frozen=True)
class MemoryWriteResult:
    outcome: Literal["created", "updated", "rejected"]
    memory_id: int | None = None
    version_id: int | None = None
    reason: str = ""


class SessionStore:
    """持久化会话消息到 SQLite。"""

    def __init__(self, db_path: str | None = None):
        if db_path is None:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            db_path = os.path.join(base_dir, "session.db")
        self.db_path = db_path
        # 索引一致性只在进程内第一次 search 时校验一次(见 ensure_search_index)
        self._index_checked = False
        self._ensure_schema()

    @contextmanager
    def _connect(self, *, row_factory=None):
        """统一 SQLite 连接工厂（设置 busy_timeout，退出时必关连接）。

        注意：with self._connect() 只负责 finally: conn.close()，
        不会自动提交事务；写操作仍需显式 conn.commit() / conn.rollback()。
        """
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        try:
            conn.execute("PRAGMA busy_timeout = 10000")
            if row_factory is not None:
                conn.row_factory = row_factory
            yield conn
        finally:
            conn.close()

    def _ensure_schema(self) -> None:
        """创建必要的数据表。"""
        with self._connect() as conn:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
            self._init_schema(conn)
            # Q07 migration is its own atomic, idempotent writer transaction.
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                self._add_column_if_missing(
                    conn, "sessions", "control_generation",
                    "INTEGER NOT NULL DEFAULT 0 CHECK(typeof(control_generation)='integer' "
                    "AND control_generation>=0)")

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                cached_tokens INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        # 旧库迁移:早期 sessions 表无 usage 列,缺失时补列
        cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        for col, ddl in [
            ("prompt_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("completion_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("cached_tokens", "INTEGER NOT NULL DEFAULT 0"),
            # 会话占用锁(2026-08-21 多进程防双开)
            ("locked_by", "TEXT"),
            ("locked_at", "TEXT"),
            ("control_state", "TEXT NOT NULL DEFAULT 'ready'"),
            ("custom_prompt", "TEXT"),
        ]:
            if col not in cols:
                conn.execute(
                    f"ALTER TABLE sessions ADD COLUMN {col} {ddl}"
                )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS runtime_attempts (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, owner TEXT NOT NULL,
                tool TEXT NOT NULL, call_id TEXT NOT NULL, started_at TEXT NOT NULL,
                status TEXT NOT NULL, receipt TEXT, resolved_at TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS runtime_pending "
                     "ON runtime_attempts(session_id, status)")
        # Legacy writes have no reliable target. NULL remains conservative.
        self._add_column_if_missing(conn, "runtime_attempts", "resource_key", "TEXT")
        self._add_column_if_missing(conn, "runtime_attempts", "task_id", "TEXT")
        self._add_column_if_missing(conn, "runtime_attempts", "task_revision", "INTEGER")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS foreground_tasks (
                session_id TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL,
                revision INTEGER NOT NULL, goal TEXT NOT NULL, notes TEXT NOT NULL
            )
        """)
        self._add_column_if_missing(conn, "foreground_tasks", "cwd", "TEXT")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS suspended_tasks (
                session_id TEXT NOT NULL, id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                goal TEXT NOT NULL, notes TEXT NOT NULL, cwd TEXT, history TEXT NOT NULL
            )
        """)
        for table in ("foreground_tasks", "suspended_tasks"):
            self._add_column_if_missing(conn, table, "preview", "INTEGER NOT NULL DEFAULT 0")
        self._add_column_if_missing(conn, "suspended_tasks", "return_depth", "INTEGER")
        self._add_column_if_missing(conn, "suspended_tasks", "status", "TEXT NOT NULL DEFAULT 'suspended'")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_files (
                session_id TEXT NOT NULL, task_id TEXT NOT NULL, path TEXT NOT NULL,
                version TEXT NOT NULL, verification TEXT, PRIMARY KEY(task_id,path)
            )
        """)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT,
                tool_call_id TEXT,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(session_id) REFERENCES sessions(id)
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_session_sequence
            ON messages(session_id, sequence)
            """
        )
        # 折叠原文归档表(决策 C 2026-08-07):
        # L1 折叠掉的超长 tool 结果原文,供未来的 agent 工具按需取回。
        # 键 = (session_id, tool_call_id):tool_call_id 在压缩重写后保持稳定。
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tool_result_archive (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                tool_call_id TEXT NOT NULL,
                folded_at TEXT NOT NULL,
                original_len INTEGER NOT NULL,
                content TEXT NOT NULL,
                UNIQUE(session_id, tool_call_id)
            )
            """
        )
        # 全文搜索索引(Phase 2.3b 2026-08-10,见 docs/fts-search.md):
        # 双表方案——FTS5 的 tokenizer 是表级的,无法单表双分词。
        # fts_en: porter 词干化,服务英文/数字(词级 + 前缀查询)
        # fts_zh: **2026-12-07 起改为词级** —— 存 jieba 分词结果(空格连接),
        #         分词器也从 trigram 换成 porter。理由见 text_tokenize 模块头:
        #         trigram 最小匹配 3 字符,中文 2 字词(晋升/唤醒/教案)全部搜不到,
        #         实测 16 个真实主题查询命中率 0%。
        #
        # ============ 旧库兼容 ============
        # 老的 fts_zh 是 trigram 建的。SQLite 无法改已存在虚表的分词器,
        # 所以检测到旧表时直接 DROP 重建 —— 索引是派生数据,重建无副作用,
        # 实测全量重建 3.4 秒。
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS fts_en USING fts5(
                source UNINDEXED, session_id UNINDEXED, seq UNINDEXED, content,
                tokenize = 'porter'
            )
            """
        )
        # 探测 fts_zh 用的是哪个分词器:trigram 建的表,其 sql 里含 'trigram'
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='fts_zh'"
        ).fetchone()
        if row and row[0] and "trigram" in row[0].lower():
            conn.execute("DROP TABLE fts_zh")
            conn.execute("DELETE FROM meta WHERE k = 'fts_snapshot'")
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS fts_zh USING fts5(
                source UNINDEXED, session_id UNINDEXED, seq UNINDEXED, content,
                tokenize = 'porter'
            )
            """
        )
        # 跨 Session 记忆表(Phase 2.4 2026-08-11,见 docs/cross-session-memory.md):
        # 对话结束由 LLM 抽取事实存入;后续会话按需检索注入 system prompt。
        # replace_id 覆盖:保留原 id 与 hits(使用统计),更新事实与置信度。
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                fact TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                confidence REAL NOT NULL DEFAULT 0.8,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                hits INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT 'unknown'
            )
            """
        )
        # ============ 老库补 source 列(2026-12-01) ============
        # 为什么要有 source:记忆原来只分 category(偏好/项目/技术/其他),
        # 不区分"谁说的"。实测后果 —— 模型自己脑补的排版规格
        # ("独立表格 + 20 行留白 + 强制另起一页")被存成 [偏好] conf=0.95,
        # 下次会话注入时和用户明说的要求长得一模一样,于是模型把它当成
        # 用户偏好继续照做,加戏被固化。
        #
        # 取值:
        #   user_said      用户在这轮对话里明确说过的
        #   model_inferred 模型自己推断/主张的(不能当验收标准)
        #   unknown        老数据(迁移前的条目,来源不可考)
        self._add_column_if_missing(conn, "memories", "source",
                                    "TEXT NOT NULL DEFAULT 'unknown'")
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_memories_category
            ON memories(category)
            """
        )
        # 教训表(Phase 3 Step 3):错误学习——规则(do/don't),与记忆(事实)分库
        # status: pending(未验证)/ verified(用户确认或检索命中>=2 自动转正)
        #         / retired(已退役,不再注入 —— Phase 3 Step 5)
        # applies_when: 这条规则**在什么条件下成立**(模型生成,自由文本)。
        #   用途:注入时一并展示,让模型自己判断"现在还适用吗"。
        #   例:"在受 30 秒超时限制的终端中" —— 当默认超时改成 120 秒后,
        #   模型看到这个条件就知道该规则过时了。**代码不解析它**,
        #   只负责展示(判断归模型,见 design.html §2)。
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                lesson TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                hits INTEGER NOT NULL DEFAULT 0,
                applies_when TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_lessons_status
            ON lessons(status)
            """
        )
        # FTS 索引的"脏标记"元数据(2026-11-23)。
        # 只存两类键:
        #   fts_dirty      —— 1 表示索引需要重建(预留,供未来增量同步)
        #   fts_snapshot   —— 上次重建时四个源表的行数快照,格式 "a,b,c,d"
        # 用行数快照而当门控主判据:写入四张表的入口有 10+ 处,逐处插标记容易漏;
        # 行数一变必然重建,索引不会静默过期。
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """
        )
        # ============ MIG-3: A1.3 对象表(2026-12-16) ============
        # A1.3「核心数据对象概念模型」里的 4 个对象先落成表/列:
        #   OBJ-2 Evidence      → evidence 表
        #   OBJ-4 Version       → memory_versions 表
        #   OBJ-5 State         → memories.state + memories.lifecycle 两列
        #   OBJ-6 Entity        → entities 表(含别名列,一实体多叫法)
        # 其余对象(Event / Relationship / CognitiveEvent / GovernanceAction)
        # 见后续 MIG。这里只「加表」:不加读写逻辑。
        # SDD: A1.3-OBJ2-1, A1.3-OBJ2-3, A1.3-OBJ4-1, A1.3-OBJ6-1, A1.3-OBJ5-3
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS evidence (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_id INTEGER,
                event_id INTEGER,
                snippet TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'direct',
                strength TEXT NOT NULL DEFAULT 'weak',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_evidence_memory
            ON evidence(memory_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_id INTEGER NOT NULL,
                fact TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                confidence REAL NOT NULL DEFAULT 0.8,
                source TEXT NOT NULL DEFAULT 'unknown',
                state TEXT NOT NULL DEFAULT 'inferred',
                lifecycle TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                superseded_by INTEGER
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_memory_versions_memory
            ON memory_versions(memory_id)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS entities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                entity_type TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                aliases TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_entities_name
            ON entities(name)
            """
        )
        # ============ MIG-4: OBJ-1 Event 表(2026-12-16) ============
        # A1.3 OBJ-1「事件」:发生过的一件真实事情。
        #   occurred_at 发生时间 / recorded_at 被记录时间(可以不同 —— OBJ1-2)
        #   kind        类型(对话 / 工具 / 文件 / 外部…)
        #   content     原文或摘要引用; source 来源通道
        # 给 evidence.event_id 指向它(证据「指向一个具体 Event」—— OBJ2-1)。
        # SDD: A1.3-OBJ1-1, A1.3-OBJ1-2, A1.3-OBJ1-3
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'message',
                content TEXT NOT NULL DEFAULT '',
                occurred_at TEXT NOT NULL DEFAULT '',
                recorded_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_events_session
            ON events(session_id)
            """
        )
        # ============ MIG-6: OBJ-9 GovernanceAction 表（2026-12-18）============
        # 治理动作记录（谁、何时、对哪条记忆、做了什么、为什么）—— 可审计。
        # action: evict（降级）/ archive（归档）/ forget（遗忘=真删）/ restore（恢复）
        # SDD: A1.3-OBJ9-3, A1.4-FLOW6-5
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS governance_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                actor TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_governance_memory
            ON governance_actions(memory_id)
            """
        )

        # ---- 迁移:老库补列(CREATE TABLE IF NOT EXISTS 不会给已有表加列) ----
        # SQLite 的 ALTER TABLE ADD COLUMN 不幂等(列已存在会报错),
        # 所以先查 PRAGMA 再决定加不加。
        self._add_column_if_missing(conn, "lessons", "applies_when",
                                    "TEXT NOT NULL DEFAULT ''")
        self._add_column_if_missing(conn, "memories", "state",
                                    "TEXT NOT NULL DEFAULT 'inferred'")
        self._add_column_if_missing(conn, "memories", "lifecycle",
                                    "TEXT NOT NULL DEFAULT 'active'")
        # MIG-4: A1.3 OBJ-3 的两列（语义类型 / 上下文约束）
        self._add_column_if_missing(conn, "memories", "semantic_type",
                                    "TEXT NOT NULL DEFAULT 'fact'")
        self._add_column_if_missing(conn, "memories", "constraints",
                                    "TEXT NOT NULL DEFAULT ''")
        # MIG-5.3（2026-12-18）：evidence 绑版本 —— version_id 指向 memory_versions.id
        #   NULL = 旧数据（MIG-5.2 之前写的）/ 还没绑版本
        self._add_column_if_missing(conn, "evidence", "version_id", "INTEGER")
        # MIG-5.2：memory_versions 要和 memories 对齐（语义类型/约束）
        self._add_column_if_missing(conn, "memory_versions", "semantic_type",
                                    "TEXT NOT NULL DEFAULT 'fact'")
        self._add_column_if_missing(conn, "memory_versions", "constraints",
                                    "TEXT NOT NULL DEFAULT ''")
        # MIG-6（2026-12-18）：P0~P3 等级（OBJ-9）
        #   P0 核心 / P1 有价值 / P2 普通 / P3 临时。默认 P2（普通）。
        self._add_column_if_missing(conn, "memories", "priority",
                                    "TEXT NOT NULL DEFAULT 'P2'")
        conn.commit()
        # ============ MIG-5.4：老 memories 没有版本 → 补 v1（幂等）============
        # 老库（MIG-3 之前）的 memories 行没有 memory_versions 记录 →
        # 下次 replace 时没有旧版本可标 historical（A1.3-OBJ4-1 就守不住）。
        # 迁移：给**每个没有版本**的 memories 建一条 v1（取自当前行）。
        # 幂等：只补「一条版本都没有」的 memory；有版本的绝不动。
        # 旧记录 state 保持原样（不把 source=user_said 的回填成 confirmed ——
        #   MIG-5.1 之后 source 不再能单独决定 confirmed）。
        try:
            rows = conn.execute(
                "SELECT m.id, m.fact, m.category, m.confidence, m.source,"
                " m.state, m.lifecycle, m.created_at,"
                " m.semantic_type, m.constraints"
                " FROM memories m"
                " WHERE NOT EXISTS (SELECT 1 FROM memory_versions v"
                "                   WHERE v.memory_id = m.id)"
            ).fetchall()
            for r in rows:
                self._create_version(conn, r[0], r[1], r[2], r[3], r[4],
                                     r[5], r[6], r[7], r[8], r[9])
            if rows:
                conn.commit()
        except Exception:
            pass

    @staticmethod
    def _add_column_if_missing(conn: sqlite3.Connection, table: str,
                              column: str, decl: str) -> None:
        """给已有表补列(幂等)。

        为什么需要它:`CREATE TABLE IF NOT EXISTS` 对**已存在**的表什么都不做,
        所以新加的列在老的 .db 文件里不存在。而 SQLite 的
        `ALTER TABLE ... ADD COLUMN` 不幂等 —— 列已存在会抛
        OperationalError("duplicate column name")。所以先查 PRAGMA 再决定。
        """
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    @staticmethod
    def _now_iso() -> str:
        """返回 UTC 时间戳字符串。"""
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    def create_session(self) -> str:
        """创建一个新会话并返回 session_id。"""
        session_id = uuid.uuid4().hex
        now = self._now_iso()
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO sessions (id, created_at, updated_at)
                   VALUES (?, ?, ?)""",
                (session_id, now, now),
            )
            conn.commit()
        return session_id

    def add_usage(self, session_id: str, prompt: int, completion: int, cached: int) -> None:
        """累计 token 用量到会话(输入/输出/缓存命中,增量累加)。"""
        with self._connect() as conn:
            conn.execute(
                """UPDATE sessions SET
                   prompt_tokens = prompt_tokens + ?,
                   completion_tokens = completion_tokens + ?,
                   cached_tokens = cached_tokens + ?,
                   updated_at = ?
                   WHERE id = ?""",
                (prompt, completion, cached, self._now_iso(), session_id),
            )
            conn.commit()

    def get_session_usage(self, session_id: str) -> dict[str, int]:
        """读取会话累计用量;会话不存在返回全 0。"""
        with self._connect() as conn:
            row = conn.execute(
                """SELECT prompt_tokens, completion_tokens, cached_tokens
                   FROM sessions WHERE id = ?""",
                (session_id,),
            ).fetchone()
            if row is None:
                return {"prompt": 0, "completion": 0, "cached": 0}
            return {"prompt": row[0], "completion": row[1], "cached": row[2]}

    def list_sessions(self) -> list[dict[str, str | int]]:
        """返回最近的会话列表，并附带消息数量统计。

        返回结构示例：
        {
            "id": "...",
            "created_at": "...",
            "updated_at": "...",
            "message_count": 12,
        }
        """
        with self._connect(row_factory=sqlite3.Row) as conn:
            rows = conn.execute(
                """
                SELECT
                    s.id,
                    s.created_at,
                    s.updated_at,
                    COUNT(m.id) AS message_count
                FROM sessions AS s
                LEFT JOIN messages AS m
                    ON m.session_id = s.id
                GROUP BY s.id, s.created_at, s.updated_at
                ORDER BY s.updated_at DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get_latest_session_id(self) -> str | None:
        """返回最近更新的会话 ID。

        排序加 rowid 次级键:created_at/updated_at 是秒级精度,
        同秒创建的会话排序不稳定(测试抓到),rowid 保证取后插入的。
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM sessions ORDER BY updated_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        return row[0] if row else None

    def _lighten_content(self, content):
        """把多部分 content 里的图片替换成路径文字(落库用)。

        ============ 为什么在这一层做(2026-11-27) ============
        core 的 self.history 同时是"发给模型的上下文"和"落库的源" ——
        同一个对象。所以不能在建历史时就丢图片(模型当轮要看),
        也不能原样落库(126 条图片消息 = 16.6 MB,FTS 索引再膨胀 20 倍)。

        分叉点就在这里:内存保留完整版,落库时换轻量版。
        轻量版从哪来?工具返回时已给 `_persisted`(read_image 提供)。
        但落库时手上只有 content 数组,拿不到原始返回 —— 所以这里
        从 image_url 块反推:把 data URL 换成一句可操作的说明。

        没图片的 content 原样返回(零开销、零行为变化)。
        """
        if not isinstance(content, list):
            return content
        if not any(isinstance(b, dict) and b.get("type") == "image_url"
                   for b in content):
            return content
        out = []
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "image_url":
                # 图片块 → 一行说明。路径已在同条消息的 text 里([已存盘] xxx)
                out.append({
                    "type": "text",
                    "text": "[图片数据未入库] 图片已存盘,路径见上一条文字块;"
                            "需要重看请再调 read_image。",
                })
            else:
                out.append(blk)
        return out

    @staticmethod
    def _owned_control(conn, sid, owner):
        row = conn.execute(
            "SELECT control_state FROM sessions WHERE id=? AND locked_by=?", (sid, owner)
        ).fetchone()
        if not row:
            raise RuntimeError("会话已释放或被接管，已禁止旧运行段继续写入或派发。")
        return row[0]

    @staticmethod
    def _task(conn, sid):
        row = conn.execute("SELECT id,revision,goal,notes,cwd,preview FROM foreground_tasks WHERE session_id=?",
                           (sid,)).fetchone()
        return dict(id=row[0], revision=row[1], goal=row[2], notes=json.loads(row[3]),
                    cwd=row[4], preview=bool(row[5])) if row else None

    def task_files(self, sid, task_id):
        with self._connect() as conn:
            return conn.execute("SELECT path, version, verification FROM task_files "
                                "WHERE session_id=? AND task_id=?", (sid, task_id)).fetchall()

    def set_preview(self, sid, owner, expected, enabled, prefix=None):
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if self._owned_control(conn, sid, owner) == "cancelled":
                raise ValueError("会话已取消。")
            current = self._task(conn, sid)
            if not current or self.task_ref(current) != expected:
                raise ValueError("请先用 /task 查看当前任务或设定目标。")
            table, tid = "foreground_tasks", current["id"]
            if prefix and not (len(prefix) >= 8 and tid.startswith(prefix)):
                table, tid = "suspended_tasks", self._suspended_id(conn, sid, prefix)
            conn.execute(f"UPDATE {table} SET preview=?,revision=revision+1 "
                         "WHERE session_id=? AND id=? AND preview!=?", (enabled, sid, tid, enabled))
            return tid

    def suspended_tasks(self, sid):
        with self._connect() as conn:
            return conn.execute("SELECT id,revision,goal,preview FROM suspended_tasks "
                                "WHERE session_id=? AND status='suspended' "
                                "ORDER BY return_depth DESC,rowid DESC", (sid,)).fetchall()

    def task_history(self, sid):
        with self._connect() as conn:
            return conn.execute("SELECT id,goal,status FROM suspended_tasks WHERE session_id=? "
                                "AND status IN ('completed','cancelled') ORDER BY rowid DESC",
                                (sid,)).fetchall()

    def return_path(self, sid):
        with self._connect() as conn:
            return [r[0] for r in conn.execute(
                "SELECT id FROM suspended_tasks WHERE session_id=? AND status='suspended' "
                "AND return_depth>0 ORDER BY return_depth DESC", (sid,))]

    @staticmethod
    def _suspended_id(conn, sid, prefix):
        rows = conn.execute("SELECT id FROM suspended_tasks WHERE session_id=? "
                            "AND status='suspended' AND substr(id,1,?)=?", (sid, len(prefix), prefix)).fetchall()
        if len(prefix) < 8 or len(rows) != 1:
            raise ValueError("请用 /task list 查看挂起任务，使用至少 8 位且唯一的编号。")
        return rows[0][0]

    def amend_suspended(self, sid, owner, prefix, goal):
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if self._owned_control(conn, sid, owner) == "cancelled" or not goal.strip():
                raise ValueError("会话已取消或目标为空。")
            target = self._suspended_id(conn, sid, prefix)
            conn.execute("UPDATE suspended_tasks SET goal=?,revision=revision+1,notes='[]' "
                         "WHERE session_id=? AND id=?", (goal.strip(), sid, target))
            return target

    def _switch_task(self, conn, sid, owner, expected, new_goal, prefix, cwd, preview=False,
                     closing=None):
        """Swap the persisted foreground transcript under the history writer lock."""
        current = self._task(conn, sid)
        if self.task_ref(current) != expected or (not current and (new_goal or closing)):
            raise ValueError("请先用 /task set 设定当前目标，或用 /task 查看最新版本。")
        if self._owned_control(conn, sid, owner) != "ready":
            raise ValueError("会话暂停或已取消，未切换任务。")
        if conn.execute("SELECT 1 FROM runtime_attempts WHERE session_id=? AND status='pending'",
                        (sid,)).fetchone():
            raise ValueError("会话有未决操作，未切换。请先用 /recovery 核实。")
        if closing not in (None, "completed", "cancelled"):
            raise ValueError("无效的任务状态。")
        depth = conn.execute("SELECT COALESCE(MAX(return_depth),0) FROM suspended_tasks "
                             "WHERE session_id=? AND status='suspended'", (sid,)).fetchone()[0]
        push = depth + 1 if new_goal or prefix else 0
        if new_goal:
            target = (uuid.uuid4().hex, 1, new_goal, "[]", None, 0, "[]")
        else:
            if prefix is None:
                rows = conn.execute("SELECT id,return_depth FROM suspended_tasks WHERE session_id=? "
                                    "AND status='suspended' ORDER BY return_depth DESC LIMIT 2",
                                    (sid,)).fetchall()
                # NULL is a legacy row with no recorded insertion order. Zero is parked.
                tid = rows[0][0] if depth or (len(rows) == 1 and rows[0][1] is None) else None
                if not tid and not closing:
                    raise ValueError("没有可逐级返回的任务。请用 /task list 查看，再按编号切换。")
            else:
                tid = self._suspended_id(conn, sid, prefix)
            target = conn.execute("SELECT id,revision,goal,notes,cwd,preview,history,return_depth FROM suspended_tasks "
                                  "WHERE session_id=? AND id=?", (sid, tid)).fetchone()
            if target and target[7]:
                # Explicit jump to an ancestor parks the skipped tasks; never form a cycle.
                push = 0
                conn.execute("UPDATE suspended_tasks SET return_depth=0 WHERE session_id=? "
                             "AND return_depth>?", (sid, target[7]))
            conn.execute("DELETE FROM suspended_tasks WHERE id=?", (tid,))
        # Stored payloads already omit image bytes. Never restore an old system prompt.
        payloads = conn.execute("SELECT payload FROM messages WHERE session_id=? "
                                "AND role!='system' ORDER BY sequence", (sid,))
        transcript = "[" + ",".join(row[0] for row in payloads) + "]"
        if current:
            conn.execute("INSERT INTO suspended_tasks(session_id,id,revision,goal,notes,cwd,preview,history,return_depth,status) "
                         "SELECT session_id,id,revision,goal,notes,?,preview,?,?,? FROM foreground_tasks WHERE session_id=?",
                         (cwd, transcript, push, closing or "suspended", sid))
        elif transcript != "[]":
            # Preserve unassigned conversation after /task clear without mixing it into the target.
            conn.execute("INSERT INTO suspended_tasks(session_id,id,revision,goal,notes,history,status) "
                         "VALUES(?,?,0,'','[]',?,'unassigned')", (sid, uuid.uuid4().hex, transcript))
        conn.execute("DELETE FROM foreground_tasks WHERE session_id=?", (sid,))
        if not target:
            return []
        conn.execute("INSERT INTO foreground_tasks(id,revision,goal,notes,cwd,preview,session_id) "
                     "VALUES(?,?,?,?,?,?,?)", (*target[:6], sid))
        if preview:
            conn.execute("UPDATE foreground_tasks SET preview=1, revision=revision+1 "
                         "WHERE session_id=? AND preview=0", (sid,))
        return json.loads(target[6])

    @staticmethod
    def task_ref(task):
        return (task["id"], task["revision"]) if task else (None, None)

    def update_task(self, sid, owner, action, text, expected):
        """Explicit local control. Changing a goal never dispatches or settles an attempt."""
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if self._owned_control(conn, sid, owner) == "cancelled":
                raise ValueError("会话已取消，请用 /reset 开始新会话。")
            current = self._task(conn, sid)
            if self.task_ref(current) != expected:
                raise ValueError("任务已变化，请用 /task 重新查看。")
            if action == "set" and current:
                raise ValueError("已有任务，请用 /task revise 重写当前目标。")
            if action != "set" and not current:
                raise ValueError("尚未设定任务，请用 /task set 设定目标。")
            if action == "clear":
                conn.execute("DELETE FROM task_files WHERE task_id=?", (current["id"],))
                conn.execute("DELETE FROM foreground_tasks WHERE session_id=?", (sid,))
            elif action in ("set", "revise") and text.strip():
                conn.execute("""INSERT INTO foreground_tasks(session_id,id,revision,goal,notes)
                                VALUES(?,?,1,?,'[]') ON CONFLICT(session_id) DO UPDATE SET
                                revision=revision+1,goal=excluded.goal,notes='[]'""",
                             (sid, uuid.uuid4().hex, text.strip()))
            else:
                raise ValueError("任务目标不能为空。")
            conn.execute("UPDATE sessions SET updated_at=?,locked_at=? WHERE id=?",
                         (self._now_iso(), self._now_iso(), sid))
            return self._task(conn, sid)

    def runtime_snapshot(self, sid):
        with self._connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT control_state,custom_prompt,locked_by,control_generation FROM sessions WHERE id=?", (sid,)
            ).fetchone()
            if not row:
                raise RuntimeError("会话不存在")
            pending = conn.execute(
                "SELECT id,tool,started_at,receipt FROM runtime_attempts "
                "WHERE session_id=? AND status='pending' ORDER BY started_at,id", (sid,)
            ).fetchall()
            self._validate_generation(row[3])
            return dict(state=row[0], custom_prompt=row[1], owner=row[2],
                        control_generation=row[3], pending=pending,
                        task=self._task(conn, sid))

    @staticmethod
    def _validate_generation(value):
        if type(value) is not int or not 0 <= value <= 9223372036854775807:
            raise RuntimeError("Invalid control generation")
        return value

    def _bump_generation(self, conn, sid):
        row = conn.execute("SELECT control_generation FROM sessions WHERE id=?", (sid,)).fetchone()
        if not row or self._validate_generation(row[0]) == 9223372036854775807:
            raise RuntimeError("Control generation exhausted or session missing")
        conn.execute("UPDATE sessions SET control_generation=control_generation+1 WHERE id=?", (sid,))

    def set_control(self, sid, owner, command):
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            state = self._owned_control(conn, sid, owner)
            previous = state
            if command == "pause" and state != "cancelled":
                state = "paused"
            elif command == "cancel":
                state = "cancelled"
            elif command == "continue" and state == "paused":
                state = "ready"
            elif command not in ("pause", "continue"):
                raise ValueError(command)
            if state != previous:
                self._bump_generation(conn, sid)
            conn.execute("UPDATE sessions SET control_state=?,updated_at=? WHERE id=?",
                         (state, self._now_iso(), sid))
            return state

    def prepare_attempt(self, sid, owner, tool, call_id, *, resource_key=None, plan_action=None,
                        task_ref=(None, None), expected_generation=None):
        """执行前先留恢复依据。单前台串行执行，不覆盖未决尝试。"""
        read_only = ("lookup_context", "plan.read", "read_file", "read_image", "web_search", "web_extract")
        if tool in ("plan.read", "plan.write"):
            return None  # internal attempt labels cannot be requested as tool names
        if tool == "plan" and plan_action not in ("read", "write"):
            return None
        if tool not in ("write_file", "edit_file") and not (tool == "plan" and plan_action == "write"):
            resource_key = None
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if self._owned_control(conn, sid, owner) != "ready":
                return None
            generation = conn.execute("SELECT control_generation FROM sessions WHERE id=?", (sid,)).fetchone()[0]
            self._validate_generation(generation)
            # Direct local reservations have no prior model request. Model dispatch
            # must supply its captured generation, never a freshly read substitute.
            if expected_generation is not None and generation != expected_generation:
                return None
            task = self._task(conn, sid)
            if self.task_ref(task) != task_ref:
                return None
            if task and task["preview"] and not preview_allowed(tool, plan_action):
                return None
            if conn.execute("SELECT 1 FROM runtime_attempts WHERE session_id=? "
                            "AND status='pending'", (sid,)).fetchone():
                return None
            # Compare and reserve under the same SQLite writer lock. Unknown
            # tools (including terminal) may affect any resource in this store.
            if tool == "plan":
                tool = "plan." + plan_action
            if tool not in read_only:
                for other, other_tool, key in conn.execute(
                    "SELECT session_id,tool,resource_key FROM runtime_attempts WHERE status='pending'"
                ):
                    if other_tool not in read_only and (not key or not resource_key or key == resource_key):
                        raise PendingAttemptError(other)
            attempt = uuid.uuid4().hex
            conn.execute("INSERT INTO runtime_attempts "
                         "(id,session_id,owner,tool,call_id,started_at,status,resource_key,task_id,task_revision) "
                         "VALUES(?,?,?,?,?,?,'pending',?,?,?)",
                         (attempt, sid, owner, tool, call_id, self._now_iso(), resource_key, *task_ref))
            return attempt

    def record_late_receipt(self, sid, owner, attempt, receipt):
        """旧运行段只能补自己的回执。不能解除限制或改写新历史。"""
        with self._connect() as conn, conn:
            return conn.execute("UPDATE runtime_attempts SET receipt=? WHERE id=? "
                                "AND session_id=? AND owner=? AND receipt IS NULL",
                                (receipt[:500], attempt, sid, owner)).rowcount == 1

    def acknowledge_attempt(self, sid, owner, attempt):
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._owned_control(conn, sid, owner)
            return conn.execute("UPDATE runtime_attempts SET status='acknowledged',resolved_at=? "
                                "WHERE id=? AND session_id=? AND status='pending'",
                                (self._now_iso(), attempt, sid)).rowcount == 1

    def _check_write_binding(self, conn, sid, owner, expected):
        if (self._owned_control(conn, sid, owner) != "ready"
                or conn.execute("SELECT control_generation FROM sessions WHERE id=?", (sid,)).fetchone()[0]
                != expected["control_generation"]
                or self.task_ref(self._task(conn, sid)) != self.task_ref(expected.get("task"))
                or any(row[0] != expected.get("owned_attempt") for row in conn.execute(
                    "SELECT id FROM runtime_attempts WHERE session_id=? AND status='pending'", (sid,)))):
            raise RuntimeError("Write binding invalidated")

    def save_history(self, session_id: str, history: list[dict[str, Any]], *,
                     owner=None, settled=(), custom_prompt=None, task_note=None,
                     switch=None, task_cwd=None, file_observation=None, expected_binding=None, archived_results=()):
        """保存完整 history 到指定 session。

        逐条 upsert（以 `(session_id, sequence)` 为稳定键）：
        - 已有的行只更新 role/content/tool_call_id/payload，
          不覆盖 created_at —— 保留每条消息首次写入的时间；
        - 超出新历史长度的旧行删除 —— 这样既能处理历史增长，
          也能处理未来 context compression 导致的历史缩水。

        整个写入在单个 `BEGIN IMMEDIATE` 事务内完成，配合
        `busy_timeout`，避免多进程并行写入时抛 "database is locked"
        或出现交叉覆盖。

        ============ FTS 改为增量维护(2026-11-27) ============
        旧做法:search() 前 ensure_search_index() 比较行数快照,变了就全量重建。
        但**每轮对话都写 messages** → 快照每轮都变 → 每轮全量重建一次。
        库长到 7672 条消息后单次重建 45~54 秒,用户体感"输入完等很久"。

        现在:本方法写入时**顺带把这一批消息同步进 FTS**,再把整库标脏为"已同步"。
        search() 不再触发重建,只在启动时做一次一致性校验(见 ensure_search_index)。
        FTS 是同一事务内的 DELETE+INSERT,与 messages 保持强一致。
        """
        with self._connect() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if expected_binding is not None:
                    self._check_write_binding(conn, session_id, owner, expected_binding)
                if switch is not None:
                    history = [history[0], *self._switch_task(conn, session_id, owner, **switch)]
                if task_cwd is not None:
                    task_id, cwd = task_cwd
                    conn.execute("UPDATE foreground_tasks SET cwd=? WHERE session_id=? AND id=?",
                                 (cwd, session_id, task_id))
                if file_observation:
                    obs = file_observation
                    if not owner or obs["attempt"] not in settled:
                        raise ValueError("文件版本必须与本次工具回执一起提交。")
                    conn.execute("INSERT OR REPLACE INTO task_files "
                                 "(session_id,task_id,path,version,verification) VALUES(?,?,?,?,?)",
                                 (session_id, obs["task_id"], os.path.normcase(os.path.abspath(obs["target"])),
                                  obs["file_version"], obs.get("verification")))
                if task_note is not None:
                    expected, note = task_note
                    self._owned_control(conn, session_id, owner)
                    task = self._task(conn, session_id)
                    if not task or self.task_ref(task) != expected:
                        raise RuntimeError("任务已变化，补充未写入其他目标。")
                    conn.execute("UPDATE foreground_tasks SET revision=revision+1,notes=? WHERE session_id=?",
                                 (json.dumps([*task["notes"], note], ensure_ascii=False), session_id))
                if owner is not None:
                    self._owned_control(conn, session_id, owner)
                    conn.execute("UPDATE sessions SET locked_at=?,custom_prompt=? WHERE id=?",
                                 (self._now_iso(), custom_prompt, session_id))
                    for attempt in settled:
                        conn.execute("DELETE FROM runtime_attempts WHERE session_id=? AND id=? "
                                     "AND owner=? AND status='pending'", (session_id, attempt, owner))
                now = self._now_iso()
                for idx, msg in enumerate(history, start=1):
                    # 落库前把图片换成路径说明(内存版不动,模型当轮还要看)
                    light = dict(msg)
                    light["content"] = self._lighten_content(msg.get("content"))
                    payload = json.dumps(light, ensure_ascii=False, default=str)
                    role = str(msg.get("role", "unknown"))
                    content = light["content"]
                    tool_call_id = msg.get("tool_call_id")
                    conn.execute(
                        """
                        INSERT INTO messages (
                            session_id,
                            sequence,
                            role,
                            content,
                            tool_call_id,
                            payload,
                            created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(session_id, sequence) DO UPDATE SET
                            role = excluded.role,
                            content = excluded.content,
                            tool_call_id = excluded.tool_call_id,
                            payload = excluded.payload
                        """,
                        (
                            session_id,
                            idx,
                            role,
                            content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str),
                            tool_call_id,
                            payload,
                            now,
                        ),
                    )
                conn.execute(
                    "DELETE FROM messages WHERE session_id = ? AND sequence > ?",
                    (session_id, len(history)),
                )
                conn.execute(
                    "UPDATE sessions SET updated_at = ? WHERE id = ?",
                    (now, session_id),
                )
                # 同步 FTS:只动本 session 这一段,幂等(先删后插)
                # 注意:先删的粒度是"整个 session",所以历史变短(压缩)时
                # 多出来的尾部自然被清掉,不需要再单独按 seq 区间清尾巴。
                self._sync_fts_for_session(conn, session_id, history)
                self._archive_tool_results(conn, session_id, archived_results)
                self._mark_index_synced(conn)
                if switch is not None:
                    result = self._task(conn, session_id), history
                conn.commit()
                if switch is not None:
                    return result
            except Exception:
                conn.rollback()
                raise

    # ---------------------------------------------------------------
    # FTS 增量维护
    # ---------------------------------------------------------------
    def _sync_fts_for_session(self, conn, session_id: str,
                              history: list[dict[str, Any]]) -> None:
        """把某 session 的消息同步进两张 FTS 表(先删该 session 再插,幂等)。

        只索引 role != system 且有内容的(与全量重建的范围一致 —— 否则
        增量与全量的索引内容会分叉,search 结果随重建时机变化)。
        """
        for table in ("fts_en", "fts_zh"):
            conn.execute(f"DELETE FROM {table} WHERE source = 'message' AND session_id = ?",
                         (session_id,))
        rows = []
        for idx, msg in enumerate(history, start=1):
            if str(msg.get("role")) == "system":
                continue
            c = self._lighten_content(msg.get("content"))   # 图片不索引
            if not isinstance(c, str):
                c = json.dumps(c, ensure_ascii=False, default=str) if c else ""
            if not c:
                continue
            rows.append((session_id, idx, c))
        if not rows:
            return
        # 复用全量重建的写入逻辑 —— 两处必须一致,否则 fts_zh 里
        # 一边是分词结果、一边是原文,search 结果就随重建时机漂移。
        self._fill_index(conn, rows, "message")

    def _delete_fts_entry(self, conn, source: str, seq: int) -> None:
        """按主键 seq 从两张 FTS 表删除单条增量记录（2026-12-08）。

        只用于 memory / lesson / archive：这三张表以全局自增主键 id 作 seq；
        message 的 seq 是会话内从 1 计数的 sequence，跨会话会重复，必须按
        session_id 删除（见 _sync_fts_for_session）。
        """
        for table in ("fts_en", "fts_zh"):
            conn.execute(
                f"DELETE FROM {table} WHERE source = ? AND seq = ?",
                (source, seq),
            )

    def _mark_index_synced(self, conn) -> None:
        """把"索引已与源表同步"记进 meta(同事务内,与数据原子)。"""
        try:
            snap = self._source_snapshot(conn)
            conn.execute(
                "INSERT OR REPLACE INTO meta (k, v) VALUES ('fts_snapshot', ?)", (snap,))
            conn.execute(
                "INSERT OR REPLACE INTO meta (k, v) VALUES ('fts_dirty', '0')")
            # 增量写入也是按当前 TOKENIZE_VERSION 切的 —— 记上它,否则
            # 新库第一次 search 会因为「版本号缺失」白做一次全量重建
            conn.execute(
                "INSERT OR REPLACE INTO meta (k, v) VALUES ('fts_tokenize_version', ?)",
                (str(TOKENIZE_VERSION),))
        except sqlite3.Error:
            pass          # meta 表缺失时退化为"下次启动全量重建"

    def has_session_history(self, session_id: str) -> bool:
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM messages WHERE session_id=? LIMIT 1",
                                (session_id,)).fetchone() is not None

    def load_history(self, session_id: str) -> list[dict[str, Any]]:
        """从 SQLite 读取历史消息并恢复为 OpenAI 风格消息列表。

        注意:本方法是**忠实读取**——原样返回落库的内容,不做任何改写。
        持久层只负责存取,不负责校验业务约束;tool 配对的自愈由 Agent
        在 resume 时显式调用 repair_tool_pairing 完成(见 core.resume_session)。
        这样职责清晰,也保证 `save_history → load_history` 可无损往返。
        """
        with self._connect(row_factory=sqlite3.Row) as conn:
            rows = conn.execute(
                """
                SELECT payload
                FROM messages
                WHERE session_id = ?
                ORDER BY sequence ASC, id ASC
                """,
                (session_id,),
            ).fetchall()

        history: list[dict[str, Any]] = []
        for row in rows:
            history.append(json.loads(row["payload"]))
        return history

    def archive_tool_results(self, session_id: str, items: list[dict[str, Any]]) -> None:
        """归档被 L1 折叠的 tool 结果原文(决策 C)。

        键 = (session_id, tool_call_id):同一键重复写入覆盖旧值(幂等,
        多次压缩不会产生重复归档)。单事务 + busy_timeout,与 save_history 一致。
        """
        if not items:
            return
        with self._connect() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                self._archive_tool_results(conn, session_id, items)
                self._mark_index_synced(conn)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _archive_tool_results(self, conn, session_id, items):
        """Write archive and its FTS entries in the caller transaction."""
        now = self._now_iso()
        for item in items:
            tool_call_id = item.get("tool_call_id")
            content = item.get("content") or ""
            conn.execute(
                """
                INSERT INTO tool_result_archive (
                    session_id, tool_call_id, folded_at, original_len, content
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id, tool_call_id) DO UPDATE SET
                    folded_at = excluded.folded_at,
                    original_len = excluded.original_len,
                    content = excluded.content
                """,
                (session_id, tool_call_id, now, len(content), content),
            )
            row = conn.execute(
                "SELECT id FROM tool_result_archive "
                "WHERE session_id = ? AND tool_call_id = ?",
                (session_id, tool_call_id),
            ).fetchone()
            if row:
                # ensure_search_index() 同进程只校验一次，写归档必须同步 FTS 与快照，否则同进程搜不到。
                self._delete_fts_entry(conn, "archive", row[0])
                self._fill_index(conn, [(session_id, row[0], content)], "archive")

    def get_archived_tool_result(self, session_id: str, tool_call_id: str) -> str | None:
        """取回被折叠前的完整原文;不存在返回 None。"""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT content FROM tool_result_archive
                WHERE session_id = ? AND tool_call_id = ?
                """,
                (session_id, tool_call_id),
            ).fetchone()
        return row[0] if row else None

    # ---------------------------------------------------------------
    # Phase 2.3b: 全文搜索(FTS5 双表)
    # ---------------------------------------------------------------
    def rebuild_search_index(self) -> None:
        """全量重建 FTS 索引。

        索引范围(见 docs/fts-search.md §2):
        - messages.content(折叠后的 tool 结果;排除 system 模板)
        - tool_result_archive.content(L1 折叠掉的完整原文,决策 C 兑现)
        - memories.fact / lessons.lesson

        ============ 为什么要"脏标记"门控(2026-11-23) ============
        原实现里 search() 每次都无条件重建。数据库长到 4800+ 条消息后,
        单次重建 ~23 秒(executemany 前是 45 秒),而 core 每轮要注入
        记忆 + 教训 = 调 2 次 search → 每轮白烧 ~46 秒。

        现在用 meta 表的脏标记门控:
          - 任何写 messages/archive/memories/lessons 的地方调 mark_index_dirty()
          - rebuild 完成后清标记 + 记下源表行数
          - search() 只在脏时重建
        行数快照是兜底:标记漏设时,行数变化仍会触发重建(索引不会静默过期)。
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM fts_en")
                conn.execute("DELETE FROM fts_zh")

                # ============ 为什么用 executemany(2026-11-23) ============
                # 原来逐条 conn.execute(...) 插入:4 个来源 × 2 张表,实测
                # 22049 次 execute → 单次 rebuild 45.7s,而 search() 每次调用前
                # 都会 rebuild 一次(core 每轮注入记忆 + 教训 = 2 次/轮),
                # 等于每轮对话白烧 ~45 秒。
                #
                # 改成 executemany:每个 (来源 × 分词器) 一次提交。SQL 与语义不变,
                # 只是不再逐条往返。FTS 的 trigram 分词仍在插入时完成,索引内容一致。
                # 四个来源的 SELECT 列顺序一致(session_id, id_or_seq, text),
                # 所以可以直接把 fetchall() 的行喂给 executemany。
                rows = conn.execute(
                    """
                    SELECT session_id, sequence, content FROM messages
                    WHERE role != 'system' AND content IS NOT NULL AND content != ''
                    """
                ).fetchall()
                self._fill_index(conn, rows, "message")

                arows = conn.execute(
                    "SELECT session_id, id, content FROM tool_result_archive"
                ).fetchall()
                self._fill_index(conn, arows, "archive")

                # memories(Phase 2.4):事实条目作为第三索引源,
                # 注入时用 source='memory' 过滤检索。
                mrows = conn.execute(
                    "SELECT session_id, id, fact FROM memories"
                ).fetchall()
                self._fill_index(conn, mrows, "memory")

                # lessons(Phase 3 Step 3):教训规则作为第四索引源,
                # 注入时用 source='lesson' 过滤检索。
                lrows = conn.execute(
                    "SELECT session_id, id, lesson FROM lessons"
                ).fetchall()
                self._fill_index(conn, lrows, "lesson")
                # 记下本次重建时的行数快照 —— search() 靠它判断是否需要重建
                conn.execute(
                    "INSERT OR REPLACE INTO meta (k, v) VALUES ('fts_snapshot', ?)",
                    (",".join(str(len(x)) for x in (rows, arows, mrows, lrows)),),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta (k, v) VALUES ('fts_dirty', '0')"
                )
                # 记下「这份索引是按哪一版分词规则建的」——ensure_search_index()
                # 靠它检测 tokenize() 规则变化(2026-12-14 加)
                conn.execute(
                    "INSERT OR REPLACE INTO meta (k, v) VALUES ('fts_tokenize_version', ?)",
                    (str(TOKENIZE_VERSION),),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _source_snapshot(self, conn=None) -> str:
        """四个索引源的行数快照,格式 "messages,archive,memories,lessons"。

        传 conn 时复用调用方的事务(增量写入路径要在同一事务里记快照,
        否则会出现"数据已提交但快照没更新"的窗口)。
        """
        ctx = self._connect() if conn is None else nullcontext(conn)
        with ctx as c:
            return ",".join(str(n) for n in (
                c.execute("SELECT COUNT(*) FROM messages WHERE role != 'system' "
                          "AND content IS NOT NULL AND content != ''").fetchone()[0],
                c.execute("SELECT COUNT(*) FROM tool_result_archive").fetchone()[0],
                c.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
                c.execute("SELECT COUNT(*) FROM lessons").fetchone()[0],
            ))

    @staticmethod
    def _fill_index(conn, rows, source: str) -> None:
        """把一批 (session_id, seq, content) 同时写进 fts_en 和 fts_zh。

        ============ 两表内容不同(2026-12-07) ============
        fts_en 存**原文**:英文走 porter 词干,原词 + 前缀查询都正常。

        fts_zh 存**jieba 分词结果**:分词器也从 trigram 换成了 porter。
        原因是 trigram 最小 3 字符,中文 2 字词(晋升/唤醒/教案)全部搜不到,
        实测 16 个真实主题查询命中率 0%。

        为什么不在 fts_zh 里存原文:porter 分词器按空格切词,中文原文没有空格,
        整段会被当成一个 token,查询时切成词反而匹配不上。所以必须先分词。

        jieba 不可用时 tokenize() 返回原文 —— 此时 fts_zh 内容和旧 trigram 行为
        接近,功能降级但不报错。
        """
        if not rows:
            return
        conn.executemany(
            "INSERT INTO fts_en (source, session_id, seq, content) VALUES (?, ?, ?, ?)",
            [(source, sid, seq, txt) for sid, seq, txt in rows],
        )
        conn.executemany(
            "INSERT INTO fts_zh (source, session_id, seq, content) VALUES (?, ?, ?, ?)",
            [(source, sid, seq, tokenize(txt))
             for sid, seq, txt in rows],
        )

    def memory_refs_current(self, refs):
        """只核对选中记录的当前版本、可用性和证据条数，不重复拉取全部正文。"""
        with self._connect() as conn:
            conn.execute("BEGIN")
            for mid, (version, count) in refs.items():
                row = conn.execute(
                    "SELECT lifecycle, (SELECT MAX(id) FROM memory_versions WHERE memory_id=?), "
                    "(SELECT COUNT(*) FROM evidence WHERE memory_id=? AND version_id=?) "
                    "FROM memories WHERE id=?", (mid, mid, version, mid)
                ).fetchone()
                if row != ("active", version, count):
                    return False
        return True

    def dialogue_stamp(self, session_id: str, sequence: int) -> str | None:
        """内容变化或消息不再可用时，禁止复用上一次取出的片段。"""
        import hashlib
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload FROM messages WHERE session_id=? AND sequence=? "
                "AND NOT EXISTS (SELECT 1 FROM foreground_tasks WHERE session_id=messages.session_id)",
                (session_id, sequence),
            ).fetchone()
        if not row:
            return None
        msg = json.loads(row[0])
        if (msg.get("role") not in ("user", "assistant")
                or (msg.get("_meta") or {}).get("synthetic")):
            return None
        return hashlib.sha256(row[0].encode()).hexdigest()

    def is_dialogue_message(self, session_id: str, sequence: int) -> bool:
        return self.dialogue_stamp(session_id, sequence) is not None

    def has_messages(self) -> bool:
        """库里有没有任何 message 行（用于决定要不要花一次 LLM 调用做历史兜底）。

        MIG-5.4（2026-12-18）：空库也要走历史兜底；但若连 message 都没有，
        再花 LLM（expand_query）纯属浪费 —— 这个便宜查询让调用方先看一眼。
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM messages WHERE role != 'system' " 
                "AND content IS NOT NULL AND content != '' LIMIT 1"
            ).fetchone()
        return row is not None

    def ensure_search_index(self) -> bool:
        """索引一致性校验 —— **只在进程内第一次调用时做一次**。返回是否重建。

        ============ 为什么改成"一次性校验"(2026-11-27) ============
        旧实现在**每次 search() 前**都比较行数快照。但每轮对话都写 messages
        (用户输入/模型回答/每条工具结果),快照必然变化 → 每轮都全量重建。
        7672 条消息时单次重建 45~54 秒,用户体感"输入完等很久"。

        现在:
          · 写路径(save_history / add_* )自己增量维护 FTS,并同步记快照;
          · search() 只在**本进程第一次**调这里时校验一次 ——
            目的是兜住"上次进程被强杀,增量只写了一半"的残局;
          · 校验通过(快照一致且不脏)就永不重建。

        判据(任一成立就重建):
          1. meta 里没有快照 —— 首次或老库
          2. 当前行数快照 != 上次同步时的快照 —— 有漏写的增删
          3. fts_dirty = '1' —— 显式标脏
          4. **分词规则版本 != TOKENIZE_VERSION** —— tokenize() 的切分规则变了
             (2026-12-14 加)。前三条都检测不到这种变化:源文本的行数没变、
             内容也没变,只是索引里存的 token 不再是新规则下的产物。
             (实例:英文段 dual 输出上线后,老索引里 HiberbootEnabled 仍是
             一个 token,查 Hiberboot 永远 0 条 —— 实测复现过。)
        """
        if self._index_checked:
            return False
        self._index_checked = True
        with self._connect() as conn:
            try:
                stored = dict(conn.execute(
                    "SELECT k, v FROM meta WHERE k IN ('fts_snapshot', 'fts_dirty', "
                    "'fts_tokenize_version')"
                ).fetchall())
            except sqlite3.OperationalError:
                stored = {}                       # meta 表还没建(极老库)
        if (stored.get("fts_dirty") != "1"
                and stored.get("fts_snapshot") == self._source_snapshot()
                and stored.get("fts_tokenize_version") == str(TOKENIZE_VERSION)):
            return False
        self.rebuild_search_index()
        return True

    def mark_index_dirty(self) -> None:
        """显式标脏。行数快照已能兜底,这个入口留给"内容改了但行数没变"的场景
        (如 UPDATE memories SET fact=...)。"""
        # 仅写 meta 表不足以触发同进程重建，必须同时清内存短路标记 _index_checked。
        self._index_checked = False
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('fts_dirty', '1')")
            conn.commit()

    def search(
        self, query: str, source: str | None = None, limit: int = 20, *, diagnostics=None
    ) -> list[dict[str, Any]]:
        """全文搜索(Phase 2.3b)。

        路由规则(实测修正 2026-08-10,见 docs/fts-search.md §3):
        - 按**连续同语言片段**拆分查询(混合查询如 "L1 压缩" 拆成
          "L1" + "压缩" 分别查):
          * 英文/数字片段 → fts_en(porter,词级 + 前缀 'compre*')
          * 中文 >=3 字符片段 → fts_zh(trigram)
          * 中文 2 字符片段 → LIKE 退化(trigram 无法匹配 2 字 token)
        - 为什么不能整体查:trigram 对 "L1 压缩" 切成 "L1 " / "1 压" /
          " 压缩"(含空格的窗口),与文本 token 集不一致,必然不命中;
          porter 表又要求中英片段连续出现。按片段拆分是正确解。
        查询转义:默认包成短语;用户显式以 * 结尾的片段保留前缀语法。
        """
        if not query or not query.strip():
            return []
        self.ensure_search_index()

        zh_parts = [p for p in re.findall(r"[\u4e00-\u9fff]{2,}", query)]
        en_parts = [p for p in re.findall(r"[A-Za-z0-9_]{2,}", query)]
        if not zh_parts and not en_parts:
            en_parts = [query]  # 兜底:无常规片段时整体当英文查
        # 前缀符号 * 不属于 [A-Za-z0-9_],会被正则吃掉;
        # 原始查询以 * 结尾时把它还给最后一个英文片段(前缀查询语义)
        if query.rstrip().endswith("*") and en_parts:
            en_parts[-1] = en_parts[-1] + "*"

        with self._connect() as conn:
            hits: list[dict[str, Any]] = []
            for part in en_parts:
                hits += self._fts_query(conn, "fts_en", part, source, limit, diagnostics)
                # ============ 英文也查 fts_zh(2026-12-14) ============
                # fts_en 存的是**原文** —— 驼峰切不开(HiberbootEnabled
                # 整体一个 token),查子词 "Hiberboot" 是 0 条。
                # fts_zh 存的是 tokenize() 的 dual 输出(原文 + 驼峰拆开),
                # 所以同一个英文词在这里能命中子词。
                #
                # 两张都查,并集去重(下面已有)。fts_en 保住精确短语,
                # fts_zh 补子词 —— 这就是实测里 R@5 0.373 → 0.700 的来源。
                hits += self._fts_query(conn, "fts_zh", part, source, limit, diagnostics)
            # ============ 中文片段:先分词再查(2026-12-07) ============
            # fts_zh 现在存的是分词后的词序列(空格分隔),分词器是 porter。
            # 所以查询也必须分词,否则整句会被当成一个 token,匹配不上。
            #
            # 用 OR 连接各词:任一词命中即算相关,由 bm25 决定排名。
            # 这与旧实现"整段短语匹配"的语义不同 —— 旧实现要求整句连续出现,
            # 中文长句几乎必然 0 命中(实测 R@5 = 0.050)。
            for part in zh_parts:
                words = [w for w in tokenize(part).split() if w.strip()]
                if not words:
                    continue
                expr = " OR ".join(
                    '"' + w.replace('"', '""') + '"' for w in words)
                hits += self._fts_match(conn, "fts_zh", expr, source, limit, diagnostics)

            # 并集去重(同源同序只留一条),按 bm25 升序(越小越相关)
            seen: set[tuple[str, str, int]] = set()
            uniq: list[dict[str, Any]] = []
            for h in sorted(hits, key=lambda h: h["score"]):
                key = (h["source"], h["session_id"], h["seq"])
                if key not in seen:
                    seen.add(key)
                    uniq.append(h)
            uniq = uniq[:limit]
            self._restore_snippets(conn, uniq)
            for h in uniq:
                h.pop("_table", None)      # 内部标记不外泄
            return uniq

    # 每个 source 用哪张表、哪一列取原文 —— 还原 snippet 用
    _SRC_TEXT = {
        "message": ("messages", "sequence", "content"),
        "archive": ("tool_result_archive", "id", "content"),
        "memory":  ("memories", "id", "fact"),
        "lesson":  ("lessons", "id", "lesson"),
    }

    def _restore_snippets(self, conn, hits: list[dict[str, Any]]) -> None:
        """把 snippet 从"分词后的文本"还原成原文(2026-12-07)。

        ============ 为什么需要这一步 ============
        fts_zh 现在存的是 jieba 分词结果(空格分隔),snippet() 从索引里取,
        拿到的是 `"我们 讨论 过 上下文 [压缩] 模块 的 设计"`。

        这个字符串直接进 system prompt 的话:
          · 中文被空格撑开,同样的信息多占 ~2 倍 token
          · 读起来别扭

        所以用 snippet 只做**定位**(知道命中了哪条、命中位置),显示时
        回原表取原文,把命中词附近的一段截出来。

        匹配位置取自 snippet 里的 [ ] 标记:数一下命中词前面有多少个字符,
        按比例映射到原文 —— 分词不改变字序,所以按"非空格字符数"对齐即可。
        """
        for h in hits:
            # 只有 fts_zh 的 snippet 是分词后的文本,需要还原。
            # fts_en 存的就是原文,snippet 直接可用 —— 动它反而会让
            # 英文摘要丢掉命中上下文(实测 test_english_word_level_precision 挂掉)。
            if h.get("_table") != "fts_zh":
                continue
            meta = self._SRC_TEXT.get(h["source"])
            if not meta:
                continue
            table, key_col, text_col = meta
            try:
                # message 的 key_col 是会话内从 1 计数的 sequence，必须限定 session_id，
                # 否则中文检索命中历史消息时会取到其他会话同 sequence 的正文（2026-12-08）；
                # 其余三源（archive / memory / lesson）使用全局自增主键 id，不会碰撞。
                if h["source"] == "message":
                    row = conn.execute(
                        f"SELECT {text_col} FROM {table} "
                        f"WHERE session_id = ? AND {key_col} = ?",
                        (h["session_id"], h["seq"]),
                    ).fetchone()
                else:
                    row = conn.execute(
                        f"SELECT {text_col} FROM {table} WHERE {key_col} = ?",
                        (h["seq"],),
                    ).fetchone()
            except sqlite3.OperationalError:
                continue
            if not row or not isinstance(row[0], str):
                continue
            h["snippet"] = self._cut_around(row[0], h.get("snippet") or "")

    @staticmethod
    def _cut_around(text: str, snip: str, width: int = 80) -> str:
        """从原文里截出命中词附近的一段。

        snip 形如 `"我们 讨论 过 上下文 [压缩] 模块"`,取 [ ] 前的非空格字符数
        作为命中偏移,在原文里定位(分词不改字序,所以这个偏移在原文同样有效)。
        """
        hit = snip.find("[")
        if hit < 0:
            return text[:width]
        offset = len(snip[:hit].replace(" ", ""))
        if offset >= len(text):
            return text[:width]
        start = max(0, offset - width // 3)
        end = min(len(text), start + width)
        seg = text[start:end]
        return ("…" if start > 0 else "") + seg + ("…" if end < len(text) else "")

    def _fts_match(
        self, conn: sqlite3.Connection, table: str,
        expr: str, source: str | None, limit: int, diagnostics=None,
    ) -> list[dict[str, Any]]:
        """执行已拼好的 FTS5 表达式(不做短语化)。

        与 _fts_query 的区别:_fts_query 把单个片段包成短语,
        这里接受调用方已经拼好的完整 MATCH 表达式(如 `"晋升" OR "等级"`)。
        中文分词后需要后者 —— 多个词之间是 OR 关系,不能整个包成短语。
        """
        source_filter = " AND source = ?" if source else ""
        args: list = [expr]
        if source:
            args.append(source)
        args.append(limit)
        try:
            rows = conn.execute(
                f"""
                SELECT source, session_id, seq,
                       snippet({table}, 3, '[', ']', '…', 20) AS snip,
                       bm25({table}) AS score
                FROM {table} WHERE {table} MATCH ?{source_filter}
                ORDER BY score LIMIT ?
                """,
                args,
            ).fetchall()
        except sqlite3.OperationalError:
            if diagnostics is not None:
                diagnostics["fts_errors"] = diagnostics.get("fts_errors", 0) + 1
            return []
        return [
            {"source": s_, "session_id": sid, "seq": seq,
             "snippet": snip or "", "score": score, "_table": table}
            for s_, sid, seq, snip, score in rows
        ]

    def _fts_query(
        self, conn: sqlite3.Connection, table: str,
        part: str, source: str | None, limit: int, diagnostics=None,
    ) -> list[dict[str, Any]]:
        """单片段 FTS5 查询（2026-12-08 改复用 _fts_match 兜底）。

        纯符号或非法语法输入（如 "*"、"?"、"***"）会落入兜底分支进入 FTS5
        MATCH，此前裸调 conn.execute 直接抛 sqlite3.OperationalError 崩溃；
        复用 _fts_match 可统一捕获语法异常并返回空列表。
        """
        if part.rstrip().endswith("*"):
            match_query = part.rstrip()
        else:
            match_query = '"' + part.replace('"', '""') + '"'
        return self._fts_match(conn, table, match_query, source, limit, diagnostics)

    def _like_query(
        self, conn: sqlite3.Connection, part: str,
        source: str | None, limit: int,
    ) -> list[dict[str, Any]]:
        r"""中文 2 字片段:LIKE 退化(转义 % _ \)。"""
        esc = part.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{esc}%"
        rows = conn.execute(
            """
            SELECT source, session_id, seq, content, 0 AS score FROM (
                SELECT 'message' AS source, session_id, sequence AS seq, content
                FROM messages WHERE role != 'system' AND content IS NOT NULL
                UNION ALL
                SELECT 'archive' AS source, session_id, id AS seq, content
                FROM tool_result_archive
                UNION ALL
                SELECT 'memory' AS source, session_id, id AS seq, fact AS content
                FROM memories
                UNION ALL
                SELECT 'lesson' AS source, session_id, id AS seq, lesson AS content
                FROM lessons
            ) WHERE content LIKE ? ESCAPE '\\'
              AND (? IS NULL OR source = ?)
            ORDER BY length(content) LIMIT ?
            """,
            (pattern, source, source, limit),
        ).fetchall()
        return [
            self._make_hit(s_, sid, seq, content, part, 0.0)
            for s_, sid, seq, content, score in rows
        ]

    @staticmethod
    def _make_hit(
        source_: str, session_id: str, seq: int,
        content: str, query: str, score: float,
    ) -> dict[str, Any]:
        """LIKE 退化的结果构造:手动截取命中词附近的上下文作 snippet。"""
        idx = content.find(query)
        start = max(0, idx - 40)
        end = min(len(content), idx + len(query) + 40)
        snippet = content[start:end]
        if start > 0:
            snippet = "…" + snippet
        if end < len(content):
            snippet = snippet + "…"
        return {"source": source_, "session_id": session_id, "seq": seq,
                "snippet": snippet, "score": score}

    # ---------------------------------------------------------------
    # Phase 2.4: 跨 Session 记忆(memories 表 CRUD)
    # ---------------------------------------------------------------
    @contextmanager
    def memory_transaction(self):
        """串行判定和写入，异常时回滚事件、版本、证据与全文索引。"""
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def add_event(self, session_id: str, content: str, kind: str = "message",
                  source: str = "", occurred_at: str = "", conn=None) -> int:
        """记录一个 Event（A1.3 OBJ-1）——「发生过的一件真实事情」。

        occurred_at 发生时间（可空 → 默认=记录时间）与 recorded_at 分开保留
        （OBJ1-2）。返回 event id。
        SDD: A1.3-OBJ1-1, A1.3-OBJ1-2
        """
        now = self._now_iso()
        own = conn is None
        with (self._connect() if own else nullcontext(conn)) as conn:
            cur = conn.execute(
                """
                INSERT INTO events (session_id, kind, content, occurred_at,
                                    recorded_at, source)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, kind, content, occurred_at or now, now, source),
            )
            if own:
                conn.commit()
            return cur.lastrowid

    def add_evidence(self, memory_id: int, event_id: int, snippet: str = "",
                     kind: str = "direct", strength: str = "weak",
                     version_id: int | None = None, conn=None) -> int:
        """记录一条 Evidence（A1.3 OBJ-2）——「凭什么」，指向一个 Event。

        kind: direct（用户明说）/ indirect（行为、工具结果）/ inferred（推断依据）

        MIG-5.3（2026-12-18）：version_id —— 这条证据支持的是**哪个版本**
          （NULL = 未绑版本；新的写入都该绑）。
        conn: 传入连接则在**该事务**里写（与 add_memory 同事务，保证一致）。
        SDD: A1.3-OBJ2-1, A1.3-OBJ2-3, A1.3-OBJ4-2
        """
        now = self._now_iso()
        own = conn is None
        ctx = self._connect() if own else nullcontext(conn)
        with ctx as c:
            if version_id is None:
                version_id = c.execute(
                    "SELECT MAX(id) FROM memory_versions WHERE memory_id=?", (memory_id,)
                ).fetchone()[0]
            if not c.execute(
                "SELECT 1 FROM memory_versions WHERE id=? AND memory_id=?",
                (version_id, memory_id)
            ).fetchone():
                raise ValueError("证据必须属于该记忆的一个版本")
            cur = c.execute(
                """
                INSERT INTO evidence (memory_id, event_id, snippet, kind,
                                      strength, created_at, version_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (memory_id, event_id, snippet, kind, strength, now, version_id),
            )
            if own:
                c.commit()
            return cur.lastrowid

    def list_evidence(self, memory_id: int,
                      version_id: int | None = None) -> list[dict[str, Any]]:
        """列一条记忆的 Evidence（按 id 升序）。

        MIG-5.3（2026-12-18）：可传 version_id 只看**该版本**的证据
        （默认 None = 该 memory 的全部证据）。
        SDD: A1.3-OBJ2-1, A1.3-OBJ4-2
        """
        with self._connect() as conn:
            if version_id is None:
                rows = conn.execute(
                    """
                    SELECT id, memory_id, event_id, snippet, kind, strength,
                           created_at, version_id
                    FROM evidence WHERE memory_id = ? ORDER BY id
                    """,
                    (memory_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, memory_id, event_id, snippet, kind, strength,
                           created_at, version_id
                    FROM evidence WHERE memory_id = ? AND version_id = ?
                    ORDER BY id
                    """,
                    (memory_id, version_id),
                ).fetchall()
        return [
            {"id": r[0], "memory_id": r[1], "event_id": r[2], "snippet": r[3],
             "kind": r[4], "strength": r[5], "created_at": r[6],
             "version_id": r[7]}
            for r in rows
        ]

    # ---------------- MIG-5.2：版本（A1.3 OBJ-4） ----------------
    def _create_version(self, conn, memory_id: int, fact: str,
                        category: str, confidence: float, source: str,
                        state: str, lifecycle: str, created_at: str,
                        semantic_type: str = "fact",
                        constraints: str = "") -> int:
        """在给定连接里建一条版本记录（供 add_memory 在**同事务**里调）。"""
        cur = conn.execute(
            """
            INSERT INTO memory_versions (memory_id, fact, category, confidence,
                                         source, state, lifecycle, created_at,
                                         semantic_type, constraints)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (memory_id, fact, category, confidence, source, state, lifecycle,
             created_at, semantic_type, constraints),
        )
        return cur.lastrowid

    def _supersede_version(self, conn, version_id: int, by_version_id: int) -> None:
        """把旧版本标成「历史」并记下被谁取代（A1.3 OBJ-4）。"""
        conn.execute(
            "UPDATE memory_versions SET lifecycle = 'historical',"
            " superseded_by = ? WHERE id = ?",
            (by_version_id, version_id),
        )

    def list_versions(self, memory_id: int) -> list[dict[str, Any]]:
        """列一条记忆的全部版本（按 id 升序 → v1, v2…）。SDD: A1.3-OBJ4-2"""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, memory_id, fact, category, confidence, source,
                       state, lifecycle, created_at, superseded_by,
                       semantic_type, constraints
                FROM memory_versions WHERE memory_id = ? ORDER BY id
                """,
                (memory_id,),
            ).fetchall()
        return [
            {"id": r[0], "memory_id": r[1], "fact": r[2], "category": r[3],
             "confidence": r[4], "source": r[5], "state": r[6],
             "lifecycle": r[7], "created_at": r[8], "superseded_by": r[9],
             "semantic_type": r[10], "constraints": r[11]}
            for r in rows
        ]

    def current_version_id(self, memory_id: int) -> int | None:
        """该记忆的**当前版本** id（version id 最大的一条；没有版本 → None）。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(id) FROM memory_versions WHERE memory_id = ?",
                (memory_id,),
            ).fetchone()
        return row[0] if row and row[0] else None

    def add_memory(self, *args, **kwargs) -> int | None:
        """兼容原有按 ID 调用的代码。拒绝时返回 None。"""
        return self.write_memory(*args, **kwargs).memory_id

    def write_memory(
        self, session_id: str, fact: str, category: str = "general",
        confidence: float = 0.8, replace_id: int | None = None,
        source: str = "unknown", semantic_type: str = "fact",
        constraints: str = "", state: str | None = None,
        lifecycle: str = "active", conn=None, priority: str = "P2",
    ) -> MemoryWriteResult:
        """写入一条记忆。

        source 只记录声明。显式 state 由可信调用方判定，普通更新保留治理属性。
        SDD: A1.3-OBJ3-2, A1.3-OBJ3-4, A1.3-OBJ5-1, A1.3-OBJ5-3
        """
        state = state or "inferred"
        if state not in ("confirmed", "inferred"):
            raise ValueError("invalid memory state")
        now = self._now_iso()
        # MIG-5.3：conn 可由调用方传入（与 add_evidence 同事务 → 事务一致）
        own = conn is None
        ctx = self._connect() if own else nullcontext(conn)
        with ctx as conn:
            try:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                if replace_id is not None:
                    old = conn.execute(
                        "SELECT state, lifecycle FROM memories WHERE id = ?", (replace_id,)
                    ).fetchone()
                    if old is None:
                        return MemoryWriteResult("rejected", reason="missing")
                    if old[0] == "confirmed" and state != "confirmed":
                        return MemoryWriteResult("rejected", reason="protected_confirmation")
                    lifecycle = old[1]
                    cur = conn.execute(
                        """
                        UPDATE memories SET fact = ?, category = ?, confidence = ?,
                            session_id = ?, updated_at = ?, source = ?,
                            semantic_type = ?, constraints = ?,
                            state = ?
                        WHERE id = ?
                        """,
                        (fact, category, confidence, session_id, now, source,
                         semantic_type, constraints, state, replace_id),
                    )
                    if cur.rowcount != 1:
                        raise RuntimeError("记忆更新失败")
                    # 同事务增量同步 FTS 并更新快照：ensure_search_index() 同进程只校验一次，
                    # 旧版只调 mark_index_dirty() 未清 _index_checked，导致同进程内搜不到更新。
                    self._delete_fts_entry(conn, "memory", replace_id)
                    self._fill_index(conn, [(session_id, replace_id, fact)], "memory")
                    self._mark_index_synced(conn)
                    # ============ MIG-5.2：覆盖 = 新版本（旧版本不丢）============
                    # 旧版本 → historical + superseded_by=新版本 id（A1.3-OBJ4-1/2）
                    cur_v = conn.execute(
                        "SELECT MAX(id) FROM memory_versions WHERE memory_id = ?",
                        (replace_id,),
                    ).fetchone()
                    old_vid = cur_v[0] if cur_v and cur_v[0] else None
                    new_vid = self._create_version(
                        conn, replace_id, fact, category, confidence, source,
                        state, lifecycle, now, semantic_type, constraints)
                    if old_vid is not None:
                        self._supersede_version(conn, old_vid, new_vid)
                    if own:
                        conn.commit()  # UPDATE 分支也要提交(否则连接关闭回滚)
                    return MemoryWriteResult("updated", replace_id, new_vid)
                cur = conn.execute(
                    """
                    INSERT INTO memories (session_id, fact, category, confidence,
                                          created_at, updated_at, source,
                                          semantic_type, constraints,
                                          state, lifecycle, priority)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (session_id, fact, category, confidence, now, now, source,
                     semantic_type, constraints, state, lifecycle, priority),
                )
                mem_id = cur.lastrowid
                self._fill_index(conn, [(session_id, mem_id, fact)], "memory")
                self._mark_index_synced(conn)
                # MIG-5.2：首次新增就建 v1 版本（A1.3-OBJ4-1，同事务）
                new_vid = self._create_version(
                    conn, mem_id, fact, category, confidence, source,
                    state, lifecycle, now, semantic_type, constraints)
                if own:
                    conn.commit()
                return MemoryWriteResult("created", mem_id, new_vid)
            except Exception:
                if own:
                    conn.rollback()
                raise

    def list_memories(self, *, conn=None) -> list[dict[str, Any]]:
        """列出全部记忆；可复用调用方事务以绑定读取与写入。"""
        from contextlib import nullcontext
        with (self._connect() if conn is None else nullcontext(conn)) as conn:
            rows = conn.execute(
                """
                SELECT id, session_id, fact, category, confidence,
                       created_at, updated_at, hits, source,
                       semantic_type, constraints, state, lifecycle,
                       priority, (SELECT MAX(v.id) FROM memory_versions v
                                  WHERE v.memory_id = memories.id)
                FROM memories ORDER BY id DESC
                """
            ).fetchall()
        return [
            {"id": r[0], "session_id": r[1], "fact": r[2], "category": r[3],
             "confidence": r[4], "created_at": r[5], "updated_at": r[6],
             "hits": r[7], "source": r[8], "semantic_type": r[9],
             "constraints": r[10], "state": r[11], "lifecycle": r[12],
             "priority": r[13], "version_id": r[14]}
            for r in rows
        ]

    # ---------------- MIG-6：生命周期治理（OBJ-9 / FLOW-6） ----------------
    def _record_governance(self, conn, memory_id: int, action: str,
                           actor: str = "", reason: str = "",
                           priority: str = "") -> None:
        """记一条 GovernanceAction（同事务）—— 可审计（A1.3-OBJ9-3）。"""
        conn.execute(
            """
            INSERT INTO governance_actions (memory_id, action, actor, reason,
                                            priority, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (memory_id, action, actor, reason, priority, self._now_iso()),
        )

    def govern_evict(self, memory_id: int, actor: str = "",
                      reason: str = "") -> bool:
        """降级（Eviction）：移出活跃层 —— **不是删除，可恢复**（OBJ-9）。
        设 lifecycle='evicted'。SDD: A1.3-OBJ9-1, A1.4-FLOW6-1
        """
        return self._govern_set_lifecycle(memory_id, "evicted", "evict",
                                          actor, reason)

    def govern_archive(self, memory_id: int, actor: str = "",
                        reason: str = "") -> bool:
        """归档（Archiving）：保留、**默认不检索** —— 可访问（OBJ-9）。
        设 lifecycle='archived'。SDD: A1.3-OBJ9-1, A1.4-FLOW6-3
        """
        return self._govern_set_lifecycle(memory_id, "archived", "archive",
                                          actor, reason)

    def _govern_set_lifecycle(self, memory_id: int, lifecycle: str,
                              action: str, actor: str, reason: str) -> bool:
        """治理：改 lifecycle + 记 GovernanceAction（同事务）。"""
        with self._connect() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT priority, lifecycle FROM memories WHERE id = ?", (memory_id,)
                ).fetchone()
                allowed = {"restore": {"evicted", "archived"}, "evict": {"active"},
                           "archive": {"active", "evicted"}}
                if row is None or row[1] not in allowed[action]:
                    return False
                cur = conn.execute(
                    "UPDATE memories SET lifecycle = ?, updated_at = ? WHERE id = ?",
                    (lifecycle, self._now_iso(), memory_id),
                )
                if cur.rowcount > 0:
                    self._record_governance(conn, memory_id, action, actor,
                                            reason, row[0] or "")
                conn.commit()
                return cur.rowcount > 0
            except Exception:
                conn.rollback()
                raise

    def restore_memory(self, memory_id: int, actor: str = "",
                       reason: str = "") -> bool:
        """恢复：evicted / archived → active（降级/归档**可恢复**，OBJ-9）。"""
        return self._govern_set_lifecycle(memory_id, "active", "restore",
                                          actor, reason)

    def govern_forget(self, memory_id: int, actor: str = "",
                      reason: str = "", force: bool = False) -> bool:
        """遗忘（Forgetting）：**真删** —— 连**关联**（evidence）一起清（OBJ-9-2）。
        P0 不许被「手滑删」：除非显式 force=True（A1.6-TC-G3）。
        SDD: A1.3-OBJ9-1, A1.3-OBJ9-2, A1.4-FLOW6-4, A1.6-TC-G3
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            deleted = self._forget(conn, memory_id, actor, reason, force)
            if deleted:
                self._mark_index_synced(conn)
            conn.commit()
            return deleted

    def _forget(self, conn, memory_id, actor, reason, force=False):
        """调用者持有写事务，负责同步索引快照。"""
        row = conn.execute("SELECT priority FROM memories WHERE id=?", (memory_id,)).fetchone()
        if not row or (row[0] == "P0" and not force):
            return False
        self._record_governance(conn, memory_id, "forget", actor, reason, row[0])
        conn.execute("DELETE FROM evidence WHERE memory_id=?", (memory_id,))
        conn.execute("DELETE FROM memory_versions WHERE memory_id=?", (memory_id,))
        conn.execute("DELETE FROM memories WHERE id=?", (memory_id,))
        self._delete_fts_entry(conn, "memory", memory_id)
        return True

    def list_governance_actions(self, memory_id: int | None = None) -> list[dict[str, Any]]:
        """列治理动作记录（可审计，OBJ-9-3）。可按 memory_id 过滤。"""
        with self._connect() as conn:
            if memory_id is None:
                rows = conn.execute(
                    "SELECT id, memory_id, action, actor, reason, priority,"
                    " created_at FROM governance_actions ORDER BY id"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, memory_id, action, actor, reason, priority,"
                    " created_at FROM governance_actions WHERE memory_id = ?"
                    " ORDER BY id",
                    (memory_id,),
                ).fetchall()
        return [
            {"id": r[0], "memory_id": r[1], "action": r[2], "actor": r[3],
             "reason": r[4], "priority": r[5], "created_at": r[6]}
            for r in rows
        ]

    def delete_memory(self, memory_id: int) -> bool:
        """保留原接口，所有删除都经过治理。"""
        return self.govern_forget(memory_id, actor="legacy", reason="delete_memory")

    def delete_session(self, session_id: str) -> bool:
        """删除一个会话(连带消息、归档、该会话产生的记忆)。

        事务内删除四张表,并重建全文索引(数据量小,全量重建简单可靠)。
        返回 False 表示会话不存在。
        """
        with self._connect() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                if conn.execute("SELECT 1 FROM runtime_attempts WHERE session_id=? "
                                "AND status='pending'", (session_id,)).fetchone():
                    raise PendingAttemptError(session_id)
                cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
                conn.execute("DELETE FROM foreground_tasks WHERE session_id=?", (session_id,))
                conn.execute("DELETE FROM suspended_tasks WHERE session_id=?", (session_id,))
                conn.execute("DELETE FROM task_files WHERE session_id=?", (session_id,))
                conn.execute("DELETE FROM runtime_attempts WHERE session_id=?", (session_id,))
                conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
                conn.execute(
                    "DELETE FROM tool_result_archive WHERE session_id = ?",
                    (session_id,),
                )
                if not cur.rowcount:
                    conn.rollback()
                    return False
                ids = conn.execute("SELECT id FROM memories WHERE session_id=?", (session_id,))
                for (mid,) in ids.fetchall():
                    if not self._forget(conn, mid, "user", "delete_session"):
                        raise ProtectedMemoryError(mid)
                conn.execute("DELETE FROM lessons WHERE session_id = ?", (session_id,))
                conn.commit()
                if cur.rowcount:
                    # 同步全文索引(被删内容不再可搜索)
                    self.rebuild_search_index()
                return cur.rowcount > 0
            except Exception:
                conn.rollback()
                raise

    def increment_memory_hits(self, memory_ids: list[int]) -> None:
        """注入命中计数(使用统计,供 /memories 展示)。"""
        if not memory_ids:
            return
        with self._connect() as conn:
            conn.executemany(
                "UPDATE memories SET hits = hits + 1 WHERE id = ?",
                [(i,) for i in memory_ids],
            )
            conn.commit()

    # ---------------------------------------------------------------
    # Phase 3 Step 3:教训(lessons)——错误学习
    # ---------------------------------------------------------------
    def add_lesson(self, session_id: str, lesson: str,
                   category: str = "general",
                   applies_when: str = "", *, expected_binding=None) -> int:
        """新增教训条目(状态 pending);返回 id。

        applies_when: 这条规则在什么条件下成立(自由文本)。可选 ——
        老调用方不传就是空串(向后兼容)。
        """
        now = self._now_iso()
        with self._connect() as conn:
            try:
                if expected_binding is not None:
                    conn.execute("BEGIN IMMEDIATE")
                    self._check_write_binding(conn, session_id, expected_binding["owner"], expected_binding)
                cur = conn.execute(
                    """INSERT INTO lessons (session_id, lesson, category, status,
                       created_at, updated_at, hits, applies_when)
                       VALUES (?, ?, ?, 'pending', ?, ?, 0, ?)""",
                    (session_id, lesson, category, now, now, applies_when),
                )
                lesson_id = cur.lastrowid
                self._fill_index(conn, [(session_id, lesson_id, lesson)], "lesson")
                self._mark_index_synced(conn)
                conn.commit()
                return lesson_id
            except Exception:
                conn.rollback()
                raise

    def list_lessons(self, status: str | None = None,
                     include_retired: bool = False) -> list[dict[str, Any]]:
        """列出教训(status 过滤可选);按 id 倒序(新教训在前)。

        **默认排除 retired**(已退役的教训不再参与注入 —— Phase 3 Step 5)。
        要看全部(含退役)显式传 include_retired=True。
        """
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM lessons WHERE status = ? ORDER BY id DESC",
                    (status,),
                ).fetchall()
            elif include_retired:
                rows = conn.execute(
                    "SELECT * FROM lessons ORDER BY id DESC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM lessons WHERE status != 'retired' "
                    "ORDER BY id DESC"
                ).fetchall()
            cols = [d[0] for d in conn.execute("SELECT * FROM lessons").description]
            return [dict(zip(cols, r)) for r in rows]

    def delete_lesson(self, lesson_id: int) -> bool:
        """删除教训条目;不存在返回 False。"""
        with self._connect() as conn:
            try:
                cur = conn.execute("DELETE FROM lessons WHERE id = ?", (lesson_id,))
                if cur.rowcount > 0:
                    self._delete_fts_entry(conn, "lesson", lesson_id)
                    self._mark_index_synced(conn)
                conn.commit()
                return cur.rowcount > 0
            except Exception:
                conn.rollback()
                raise

    def confirm_lesson(self, lesson_id: int) -> bool:
        """用户确认教训(pending → verified);不存在返回 False。"""
        now = self._now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE lessons SET status = 'verified', updated_at = ? WHERE id = ?",
                (now, lesson_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def retire_lesson(self, lesson_id: int) -> bool:
        """退役教训(→ retired,不再注入);不存在返回 False。

        ============ 为什么需要退役(Phase 3 Step 5) ============
        教训是【长期资产】,会随环境变化过时 ——
        实测例:第 4 条教训写的是"在受 30 秒总超时限制的终端中...",
        而 terminal 默认超时早已改成 120 秒 → 该教训已不适用,
        却仍被每轮注入(每轮都付 token,且可能误导模型)。

        退役而非删除:**保留记录便于回看**(为什么当时学到这条),
        只是不再参与注入。可 restore 恢复(可回退 > 防错)。
        """
        return self._set_lesson_status(lesson_id, "retired")

    def restore_lesson(self, lesson_id: int) -> bool:
        """恢复已退役的教训(→ pending,回到正常流程);不存在返回 False。"""
        return self._set_lesson_status(lesson_id, "pending")

    def _set_lesson_status(self, lesson_id: int, status: str) -> bool:
        now = self._now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE lessons SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, lesson_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def increment_lesson_hits(self, lesson_ids: list[int]) -> None:
        """累计教训的**检索命中**次数;命中 >=2 的 pending 自动转 verified。

        ============ 判据变了(Phase 3 Step 5,2026-10-16) ============
        原来:调用方传"所有被注入的" → hits 含义是【被注入次数】。
              → 但注入含"保底填充"(检索没命中、纯粹为了不空转而补的),
                那些与当前输入无关,也照样 +1 → **hits 被污染**。

        现在:调用方只传【FTS 检索真正命中的】。
              → hits 含义变成"这条教训被当前输入匹配到了多少次",
                比"碰巧被注入"有意义得多。

        注意:这**仍不等于"被用到了"**(那只模型自己知道)。
        hits 现在的正确读法是【相对比较】(A 比 B 更常被匹配到),
        而不是绝对意义。长期 hits 为 0 → 是退役的候选信号。
        """
        if not lesson_ids:
            return
        with self._connect() as conn:
            conn.executemany(
                "UPDATE lessons SET hits = hits + 1 WHERE id = ?",
                [(i,) for i in lesson_ids],
            )
            conn.execute(
                "UPDATE lessons SET status = 'verified' "
                "WHERE hits >= 2 AND status = 'pending'"
            )
            conn.commit()

    # ---------------------------------------------------------------
    # 会话占用锁(2026-08-21):多进程防"同 session 双开"导致历史交错
    # ---------------------------------------------------------------
    # 锁 TTL:超过视为残留(进程崩溃/强关),自动接管
    LOCK_TTL_SECONDS = 24 * 3600

    @staticmethod
    def _now_iso_utc() -> str:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    def acquire_session_lock(self, session_id: str, owner: str,
                             force: bool = False, previous_owner=None) -> tuple[bool, str]:
        """获取会话占用锁。

        返回 (成功, 消息):成功 = 拿到锁(或已是自己持有);
        失败 = 被其他进程持有(TTL 内),消息含持有者信息。
        force=True:无视他人持有直接覆盖(用户强制接管,resume 用)。
        锁语义:同 session 双开防呆——不是强制排他,警告由调用方处理。
        """
        now = self._now_iso_utc()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT locked_by, locked_at FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if row is None:
                return False, "会话不存在"
            locked_by, locked_at = row
            if locked_by == owner:
                return True, "已是本进程持有"
            if locked_by and locked_at and not force and locked_by != previous_owner:
                from datetime import datetime, timezone
                try:
                    ts = datetime.fromisoformat(locked_at)
                    if (datetime.now(timezone.utc) - ts).total_seconds() < self.LOCK_TTL_SECONDS:
                        return False, f"被 {locked_by} 持有(自 {locked_at})"
                except ValueError:
                    pass  # 时间戳解析失败视为残留,接管
            self._bump_generation(conn, session_id)
            conn.execute(
                "UPDATE sessions SET locked_by = ?, locked_at = ? WHERE id = ?",
                (owner, now, session_id),
            )
            conn.commit()
            return True, "已锁定"

    def release_session_lock(self, session_id: str, owner: str) -> bool:
        """Release only the matching owner, atomically invalidating old requests."""
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT locked_by FROM sessions WHERE id=?", (session_id,)).fetchone()
            if not row or row[0] != owner or owner is None:
                return False
            self._bump_generation(conn, session_id)
            conn.execute("UPDATE sessions SET locked_by=NULL,locked_at=NULL WHERE id=?", (session_id,))
            return True

    def get_session_lock(self, session_id: str) -> dict | None:
        """查询会话锁信息(供展示/调试)。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT locked_by, locked_at FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if row is None:
                return None
            return {"locked_by": row[0], "locked_at": row[1]}

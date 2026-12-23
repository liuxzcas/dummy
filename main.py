"""
============================================================
main.py — CLI 入口
============================================================

本模块是整个应用的入口点。用户运行 python main.py 从这里启动。

=== 职责 ===
1. 引导用户输入 API Key 和 Base URL（首次运行）
2. 初始化所有组件（LLM Client、Tool Registry、Agent）
3. 提供交互式 CLI 界面

=== 为什么交互式 CLI 而不是一行命令？===
对于 Phase 0 的学习目的，交互式界面可以让用户实时看到
每次 tool calling 的过程。Hermes 的 CLI 模式也是交互式的。

=== 为什么不用 argparse 处理命令行参数？===
Phase 0 保持简单，手动提示输入。
后续 Phase 可以添加：
- 支持 --api-key 和 --base-url 参数
- 支持从 .env 文件读取配置
- 支持推理模式（hermes chat -q "..."）
============================================================
"""

import sys
import os
from datetime import datetime
from dotenv import load_dotenv

# ===========================================================
# 启用行编辑(必须在任何 input() 之前)
# ===========================================================
# 为什么需要(2026-09-30 实测,Ubuntu):
#   Python 的 input() 分两种行为 ——
#     · 已 import readline → 走 GNU readline,有完整行编辑
#       (光标移动、按词跳转、↑ 翻历史、宽字符按 2 列处理)
#     · 未 import readline → 退回 tty canonical 模式(最原始的输入)
#
#   canonical 模式按"字节/列"处理,不懂 UTF-8、不懂宽字符:
#     · 汉字占 2 列,退格只擦 1 列 → 每字残留一半(实测回显 \x08\x08)
#     · 方向键转义序列 \x1b[D 被当普通字节塞进缓冲区(回显字面量 ^[[D)
#     · 上述字节混进 UTF-8 序列 → input() 抛 UnicodeDecodeError
#   bash 自带 readline,所以终端里正常、而本程序的提示符不正常。
#
# 平台差异(重要):
#   · Linux/macOS:CPython **内置** readline(链接系统 GNU readline)
#   · Windows:CPython **不提供**(GNU readline 是 POSIX 库)。
#     装了 pyreadline3 的话,它会在 site-packages 放一个 readline.py
#     壳,使 import 能成功 —— 但那是**仿真实现**,功能不如 GNU 版
#     (例如它不处理 CJK 字符宽度,中文光标对齐可能仍有偏差)。
#     没装则 ImportError,静默跳过(下面的 try/except)。
try:
    import readline          # noqa: F401  (副作用式导入:导入即注册行编辑钩子)
    _HAS_READLINE = True
except ImportError:
    _HAS_READLINE = False

# ===========================================================
# 先加载 .env,再 import 项目模块(顺序不能颠倒)
# ===========================================================
# 为什么必须在这里(2026-09-17 实测发现的问题):
#   ui.py 在 **import 时**就读 DUMMY_UI 环境变量决定用哪个渲染器
#   (见 ui.py 的 _make_ui())。如果 load_dotenv() 放在 main() 里
#   (原来的位置在第 191 行),那么 import ui 时 .env 还没加载 ——
#   .env 里的 DUMMY_UI / DUMMY_COLOR 等**全部失效**。
#   实测复现:import ui 后是 SilentRenderer,load_dotenv 再 reload
#   才变成 LineRenderer。
load_dotenv()

# -------------------------------------------------------
# 导入项目模块
# 注意：这些模块和 main.py 在同一目录下，
# Python 会自动搜索当前目录下的模块。
# 如果从其他目录运行，需要设置 PYTHONPATH。
# -------------------------------------------------------
from llm import LLMClient
from tools import create_default_registry
from colors import paint, GREEN, GRAY_DIM, WHITE, YELLOW, RED, NEUTRAL, CYAN, PURPLE
from ui import ui, KIND_SPINNER, KIND_AGENT, KIND_DIVIDER
from input_layer import (
    read_input_with_drop, format_drop_message, set_model_name, read_plain,
)
import workspace
from core import DummyAgent
from session_store import PendingAttemptError, ProtectedMemoryError


def format_local_time(iso_str: str) -> str:
    """把 UTC ISO 时间字符串转成本地时区显示格式。

    session_store 统一以 UTC 存储（canonical 时间），
    展示层（CLI）负责转本地时区，存储层不与时区耦合。
    """
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is not None:
            dt = dt.astimezone()  # 无参数 = 转系统本地时区
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso_str  # 解析失败原样返回，不打断会话列表


def print_banner():
    """打印启动横幅。"""
    ui.raw("""
    ╔══════════════════════════════════════════╗
    ║         Dummy Agent — Phase 0            ║
    ║    从零开始的 Tool-Calling Agent         ║
    ╚══════════════════════════════════════════╝
    """)


def handle_skills_command(user_input: str) -> list[str]:
    """/skills 命令处理(纯函数,可测试,Phase 3 Step 1)。

    支持:/skills(列出)、/skills show <name>(显示全文)、
    /skills del <name>(删除技能目录,git 可回退)。
    返回要打印的行列表。
    """
    from skills_manager import list_skills, load_skill, delete_skill
    parts = user_input.split()
    if len(parts) >= 2 and parts[1].lower() == "show":
        name = parts[2] if len(parts) > 2 else ""
        content = load_skill(name) if name else None
        if content is None:
            return [f"技能 {name} 不存在", ""]
        return [content, ""]
    if len(parts) >= 2 and parts[1].lower() == "del":
        name = parts[2] if len(parts) > 2 else ""
        if not name:
            return ["用法: /skills del <name>", ""]
        ok = delete_skill(name)
        return [f"已删除技能 {name}" if ok else f"技能 {name} 不存在", ""]
    skills = list_skills()
    if not skills:
        return ["📦 (暂无技能)", ""]
    lines = [f"📦 技能 ({len(skills)} 个):"]
    for s in skills:
        wf = "[工作流] " if s["type"] == "workflow" else ""
        lines.append(f"  - {wf}{s['name']}: {s['description'][:80]}")
    lines.append("")
    return lines


def tool_block_indices(history: list[dict], idx: int) -> set[int]:
    """给出删除第 idx 条时**必须一起删**的全部序号。

    ============ 为什么必须整组删(2026-12-14 从 main 里抽出) ============
    OpenAI API 的配对约束:assistant 里声明了 N 个 tool_calls,
    后面就必须有 N 条对应 tool 消息。只删其中一半 → 剩下一半成为孤儿,
    发请求时 400:
        Messages with role 'tool' must be a response to a preceding message
        with 'tool_calls'

    所以删一条 tool 消息,必须连带它的父 assistant(tool_calls)
    **和同组的兄弟响应** —— 整组增删。

    ============ 为什么提出来 ============
    这段逻辑原来内联在 main() 的 /history del 分支里(嵌套函数 _mark_tool_block
    + 两个分支的判断)。它是 main.py 里**唯一碰协议不变量**的地方,
    但没有任何测试 —— 因为它在 REPL 循环里,测不到。

    提成纯函数后:输入 (history, idx),输出应删的序号集合。
    不碰 ui、不碰 agent —— 可以直接测。

    三种情况的返回:
      · idx 是 assistant(带 tool_calls) → 它自己 + 名下全部 tool 响应
      · idx 是 tool 响应               → 父 assistant + 整组兄弟响应 + 自己
      · 其它(普通 user / 纯文本 assistant)→ 只返回 {idx}
    """
    if idx < 0 or idx >= len(history):
        return set()

    to_delete = {idx}
    role = history[idx].get("role")

    def _mark(ai: int) -> None:
        """把 assistant(tool_calls) 与它名下的 tool 响应标记为整组。"""
        to_delete.add(ai)
        ids = {tc["id"] for tc in (history[ai].get("tool_calls") or [])}
        for k in range(ai + 1, len(history)):
            mk = history[k]
            if mk.get("role") != "tool":
                break
            if mk.get("tool_call_id") in ids:
                to_delete.add(k)

    if role == "assistant" and history[idx].get("tool_calls"):
        # assistant(tool_calls):连带删紧随其后的全部 tool 响应
        _mark(idx)
    elif role == "tool":
        # tool 响应:向前找它的父 assistant(tool_calls),
        # 然后整组标记(父 + 所有兄弟)
        tc_id = history[idx].get("tool_call_id")
        for j in range(idx - 1, -1, -1):
            m = history[j]
            if m.get("role") == "assistant" and m.get("tool_calls"):
                if any(t["id"] == tc_id for t in m["tool_calls"]):
                    _mark(j)
                    break
            if m.get("role") == "user":
                break
    return to_delete


def delete_session_command(agent, session_id: str) -> list[str]:
    """删除一个会话;若删的是当前会话,自动重置(2026-12-14 抽出)。

    ============ 为什么提出来 ============
    删当前会话有个**顺序陷阱**:

        agent.session_store.delete_session(sid)   # 先把库里的删了
        agent.reset()                             # 再重置内存里的

    反过来(先 reset 再 delete)会拿不到 current_session_id,删错对象。
    而且只有 sid == 当前会话时才需要 reset —— 这个判断和两步顺序
    原来内联在 REPL 里,没有任何测试。

    现在输入 (agent, sid),返回要打印的行 —— 可测。
    """
    is_current = (session_id == agent.current_session_id)
    try:
        ok = agent.session_store.delete_session(session_id)
    except PendingAttemptError:
        return [f"会话有未决操作，未删除。请先 /resume {session_id}，用 /recovery 查看并核实。", ""]
    except ProtectedMemoryError as exc:
        return [f"会话含受保护的 P0 记忆 #{exc}，未删除会话。", ""]
    if is_current and ok:
        agent.reset()
        return [f"{paint('🗑️ 已删除当前会话', NEUTRAL)} {session_id},"
                "并已开启新会话。", ""]
    if ok:
        return [f"{paint('🗑️ 已删除会话', NEUTRAL)} {session_id}"
                "(消息/归档/记忆已级联清除)。", ""]
    return [f"{paint('⚠️ 会话不存在', YELLOW)}: {session_id}", ""]


def handle_archive_command(user_input: str, session_store,
                           apply: bool = False,
                           plan: dict | None = None,
                           preview_note: bool = True) -> list[str]:
    """/archive 命令处理(纯函数,可测试)。

    ============ 为什么需要它(2026-12-13) ============
    `retention.py`(211 行)和 `legacy_images.py`(184 行)早就写完了,
    都带 `apply=False` 的 dry-run 设计,但**没有任何生产调用入口** ——
    写了不接,等于白写。SRS FR-3.3 一直挂着"CLI 接入待排期"。

    ============ 为什么先 plan 再 apply ============
    "删历史不该是黑盒" —— `retention.plan()` 的注释原话。
    这个命令默认只出计划,要显式 `apply` 才动数据。

    ============ 这里**不解析 user_input**(2026-12-14 修) ============
    原实现有一行:
        want_apply = apply or (len(stem) > 1 and stem[1].lower() == "apply")

    它让纯函数自己从文本里"猜"意图 —— 于是主循环第一次调用
    (本意是出计划)就已经执行了归档,**之后才问 y/N**。
    用户选 N 时那句"已取消,什么都没改"是假话。

    教训:**纯函数不该猜意图。** 要不要执行由调用方明确传入
    `apply=True`,不许从字符串反推。user_input 现在只用于判断子命令外观
    (实际上已不需要,保留参数是为了和其他 handle_*_command 签名一致)。

    ============ 注意:它不清理 garage/ 里的旧备份 ============
    本条只管**数据库里的会话**(retention 的职责)。
    `garage/` 下那几个 1.3 GB 的 `session.db.bak_*` 是历史遗留文件,
    不归 retention 管,需要人工确认后手工删。
    """
    import retention

    if plan is not None:
        # 调用方已算过 plan(见 run_archive_command) —— 不再重复全表扫描。
        # retention.plan() 里有两次全表扫描(sessions 的 COUNT + SUM),
        # 库变大后这一下拉可感知(2026-12-14 修)。
        p = plan
    else:
        try:
            p = retention.plan(session_store)
        except Exception as e:      # noqa: BLE001 —— 出计划失败不该让 REPL 崩
            return [f"⚠️ 无法生成归档计划: {e}", ""]

    lines: list[str] = []
    sessions = p["sessions"]
    if not sessions and p["archive_rows"] == 0:
        return ["🧰 没有需要归档的会话,也没有可清理的冷归档。", ""]

    # apply 时**不再重打计划块** —— run_archive_command 已经在确认前打过一遍了。
    # (原来 print_plan=True 会第二次打印同一份计划,用户看到两遍)
    if not apply:
        lines.append(f"📦 归档计划(保留最近 {retention.RETENTION_DAYS} 天 / "
                     f"{retention.MAX_SESSIONS} 个会话):")
        if sessions:
            lines.append(f"  待归档会话 {len(sessions)} 个:")
            for s in sessions[:10]:
                lines.append(f"    - {s['id'][:12]}  {s['n_messages']} 条消息  "
                             f"最后活动 {s['updated_at'][:10]}")
            if len(sessions) > 10:
                lines.append(f"    … 还有 {len(sessions) - 10} 个")
        if p["archive_rows"]:
            lines.append(f"  清理冷归档 {p['archive_rows']} 行")
        lines.append(f"  预计释放约 {p['freed_estimate_mb']} MB")
        if preview_note:
            lines.extend([
                "",
                "  这是预览,什么都没改。确认无误后执行: /archive apply",
            ])
        lines.append("")
        return lines

    # 真正执行
    try:
        r = retention.run(session_store, apply=True)
    except Exception as e:      # noqa: BLE001
        return [*lines, f"⚠️ 归档执行失败: {e}", ""]

    lines.extend([
        "",
        f"✅ 已归档 {r['archived']} 个会话,清理冷归档 {r['purged']} 行",
    ])
    if r.get("archive_file"):
        lines.append(f"   原文备份: {r['archive_file']}")
    lines.append("")
    return lines


def run_archive_command(agent, user_input: str, confirm) -> list[str]:
    """`/archive` 的完整流程:出计划 → (可选)确认 → 执行。

    ============ 为什么单独提出来(2026-12-14) ============
    原来这段直接内联在 main() 的 REPL 循环里,于是"谁先谁后"这件事
    **没有任何测试能覆盖** —— 纯函数的测试锁不住调用顺序。

    实测的 bug:主循环第一句就调了会执行的版本(因为 handle_archive_command
    自己从文本认出了 "apply"),**然后才问 y/N**;用户选 N,
    提示却说"什么都没改"—— 而数据已经改了。

    把它搬出 REPL、把 `confirm` 作为参数注入(和 tools 的 _confirm 同一套做法),
    "顺序"本身就成了被测对象:
        confirm 返回 "n" → 数据必须不变,且输出里不能有 ✅
        confirm 返回 "y" → 数据必须变

    confirm 是零参可调用对象,返回字符串;"y" 表示同意。
    本函数不 import input,不碰终端 —— 测试可以传假的。
    """
    parts = user_input.strip().split()
    wants_apply = len(parts) > 1 and parts[1].lower() == "apply"

    # 第一步:永远先出计划(apply=False 写死在这里,不靠 user_input 猜)
    # plan 只算一次,传给后面两步复用 —— retention.plan() 有两次全表扫描,
    # 原来这条链会跑 3 次(出计划 1 + 执行步 1 + retention.run 内部 1)。
    # 现在 2 次(本步 1 + run 内部 1,后者在 retention 里改不动)。
    import retention
    try:
        p = retention.plan(agent.session_store)
    except Exception as e:      # noqa: BLE001 —— 出计划失败不该让 REPL 崩
        return [f"⚠️ 无法生成归档计划: {e}", ""]

    # 传 preview_note=not wants_apply:
    #   用户敲 /archive        → 是预览,该提示"确认无误后执行: /archive apply"
    #   用户敲 /archive apply  → 不是预览,不该再说"确认无误后执行"(他就是要执行)
    lines = handle_archive_command(user_input, agent.session_store,
                                   apply=False, plan=p,
                                   preview_note=not wants_apply)

    if not wants_apply:
        return lines

    # 计划为空就不必问 —— 免得让人确认一件无事可做的事
    if any("没有需要归档" in l for l in lines):
        return lines

    # 第二步:确认(这一步必须在执行之前)
    choice = str(confirm()).strip().lower()
    if choice != "y":
        lines.extend(["  已取消,什么都没改。", ""])
        return lines

    # 第三步:确认之后才执行(复用同一个 p,不重打计划)
    lines.extend(handle_archive_command(user_input, agent.session_store,
                                        apply=True, plan=p))
    return lines


def handle_lessons_command(user_input: str, session_store) -> list[str]:
    """/lessons 命令处理(纯函数,可测试,Phase 3 Step 3)。

    支持:/lessons(列出)/ /lessons confirm <id>(验证)/
    /lessons del <id>(删除)/
    /lessons retire <id>(退役,不再注入 —— Phase 3 Step 5)/
    /lessons restore <id>(恢复退役的教训)。返回要打印的行列表。
    """
    parts = user_input.split()
    if len(parts) >= 2 and parts[1].lower() == "confirm":
        try:
            lid = int(parts[2])
        except (IndexError, ValueError):
            return ["用法: /lessons confirm <id>", ""]
        ok = session_store.confirm_lesson(lid)
        return [f"已确认教训 #{lid}(verified)" if ok else f"教训 #{lid} 不存在", ""]
    if len(parts) >= 2 and parts[1].lower() == "del":
        try:
            lid = int(parts[2])
        except (IndexError, ValueError):
            return ["用法: /lessons del <id>", ""]
        ok = session_store.delete_lesson(lid)
        return [f"已删除教训 #{lid}" if ok else f"教训 #{lid} 不存在", ""]
    if len(parts) >= 2 and parts[1].lower() == "retire":
        try:
            lid = int(parts[2])
        except (IndexError, ValueError):
            return ["用法: /lessons retire <id>", ""]
        ok = session_store.retire_lesson(lid)
        return [f"已退役教训 #{lid}(不再注入;可用 /lessons restore {lid} 恢复)"
                if ok else f"教训 #{lid} 不存在", ""]
    if len(parts) >= 2 and parts[1].lower() == "restore":
        try:
            lid = int(parts[2])
        except (IndexError, ValueError):
            return ["用法: /lessons restore <id>", ""]
        ok = session_store.restore_lesson(lid)
        return [f"已恢复教训 #{lid}(回到 pending,可重新参与注入)"
                if ok else f"教训 #{lid} 不存在", ""]
    # 列表:默认不含退役的;加 -a / --all 看全部
    show_all = any(a in ("-a", "--all") for a in parts[1:])
    lessons = session_store.list_lessons(include_retired=show_all)
    if not lessons:
        return ["🧠 (暂无教训)", ""]
    lines = [f"🧠 教训 ({len(lessons)} 条{'，含已退役' if show_all else ''}):"]
    for l in lessons:
        mark = {"verified": "✅", "retired": "🚫"}.get(l["status"], "⏳")
        lines.append(
            f"  {mark} #{l['id']} [{l['category']}] {l['lesson'][:70]}"
            f" (命中 {l['hits']})"
        )
        aw = (l.get("applies_when") or "").strip()
        if aw:
            lines.append(f"      ↳ 适用条件: {aw[:70]}")
    lines.append("")
    return lines


def _release_current_session_lock(agent):
    """退出时释放当前会话锁(正常退出不留残留,下次 resume 零询问)。"""
    sid = getattr(agent, "current_session_id", None)
    if sid:
        agent.session_store.release_session_lock(
            sid, getattr(agent, "_session_owner", ""))


def _handle_mode_command(raw: str):
    """/mode [a|b|status] —— 推断型前提的处理方式。

    ============ 为什么允许对话中改(2026-12-01 作者要求) ============
    用户原话:"保留对话中(更清楚点,模型上一轮结束、等待用户回答的状态下)
    修改的能力。"

    这个时机是刻意的:模型一轮跑完、回到输入提示符时,用户手上才有
    "刚才那一轮它到底在干什么"的完整印象,这时改模式才有的放矢。
    工具循环进行中改也能生效(下一个检查点读到的就是新值),但用户
    通常不会在刷屏时敲命令。
    """
    import interaction_mode

    arg = raw[len("/mode"):].strip().lower()
    if not arg or arg == "status":
        ui.raw(f"  当前模式: {interaction_mode.describe()}")
        for m in interaction_mode.MODES:
            ui.raw(f"    {interaction_mode.label(m)}")
        return
    # 先判合法性再谈"变没变" —— set() 在值相同时返回 False(那是"没变化",
    # 不是"无效"),两者混淆会导致 /mode a 在已是 a 时报"无效模式"。
    if interaction_mode.normalise(arg) is None:
        ui.raw(f"  {paint('⚠️ 无效模式', YELLOW)}: {arg} —— 可用 a / b / status")
        return
    changed = interaction_mode.set(arg, source="slash")
    if changed:
        ui.raw(f"  {paint('✅ 模式已切换', GREEN)}: {interaction_mode.describe()}")
    else:
        ui.raw(f"  已经是 {interaction_mode.describe()},未变化")


def handle_inbox_command(agent, command):
    """只在显式 send 时将暂存正文作为一个新请求交给模型。"""
    notes = agent.pending_input()
    if not notes:
        ui.raw("本会话没有暂存补充。")
        return None
    if command == "/inbox send":
        if not agent.can_send_pending():
            ui.raw(agent.recovery_status())
            return None
        return "\n".join(agent.pending_input(remove=True))
    if command == "/inbox clear":
        agent.pending_input(remove=True)
        ui.raw("已清空本会话暂存补充。")
        return None
    for i, line in enumerate(notes, 1):
        ui.raw(f"  {i}. {line}")
    ui.raw("输入 /inbox send 合并发送，或 /inbox clear 丢弃。退出程序后不保留。")
    return None


def print_help():
    """打印帮助信息。"""
    ui.raw("""
    可用命令:
      /help     显示此帮助
      /pause    持久暂停会话，/continue 解除暂停，不自动执行
      /cancel   取消会话后续执行，/reset 开新会话，不撤销已有影响
      /recovery 查看未决操作，/resolve <编号> 表示已核实，不自动重试
      /activity 查看当前会话保留的工具回执和验证范围
      /task     查看会话目标与补充。set <目标> 设定，revise <完整新目标> 替换，clear 移除当前任务编号与目标（保留对话，原编号不可切回）
      /task new <目标> 插入任务。list 列出任务，switch <编号> 切换，amend <编号> <完整目标> 修订挂起任务
      /task preview on|off [编号] 开关仅预览。省略编号时作用于前台任务，开启后只允许读取文件与查看回执
      /task back [preview] 保留当前任务，逐级返回，可同时开启仅预览
      /task done 标记完成并返回。/task cancel 取消当前任务并返回。/task history 查看结束记录
      /task independent <输出路径> 声明下一轮首次写入指定文件与当前变化无关
      /status   忙时查询当前阶段。/p 停止后续派发，已启动的操作可能继续
      /inbox    查看本会话未发送的补充。/inbox send 合并发送，/inbox clear 清空
      忙时普通正文会交给模型调整后续工作。暂存内容仅保留在当前进程内。
      /reset    重置对话历史
      /resume   恢复上一个持久化会话（默认恢复最新）
      /resume <session_id>  恢复指定会话
      /sessions 列出所有持久化会话
      /sessions del <id>  删除指定会话（消息/归档/记忆级联清除）
      /tools    列出可用工具
      /workspace        查看 garage 工作区（临时产物都在这）
      /workspace clean  清空 garage
      /history  显示对话历史（调试用）
      /history del <序号>  删除当前会话中指定记录（含关联消息）
      /search <关键词>  全文搜索历史对话与折叠原文（Phase 2.3b）
      /memories         查看跨会话记忆
      /memories del <id> 删除指定记忆（不可恢复）
      /mode [a|b]       推断型前提的处理方式：a=标注不阻塞，b=标注并等待
      /skills           列出可用技能
      /skills show <name>  显示技能全文
      /skills del <name>   删除技能（git 可回退）
      /lessons          列出学到的教训（错误学习）
      /lessons confirm <id>  确认教训为已验证
      /lessons del <id>     删除教训
      /lessons retire <id>  退役教训（不再注入，可 restore 恢复）
      /lessons restore <id> 恢复已退役的教训
      /lessons -a           列出全部（含已退役）
      /improve <工具名>   自我改进：分析该工具错误并提案修复
      /archive          查看归档计划（过期会话，dry-run 不改任何东西）
      /archive apply    确认后归档过期会话（原文备份到 garage/archive/）
      /quit     退出 (/exit /q 也可)

    用法: 直接输入你的问题或指令，Agent 会自动决定是否调用工具。
    """)


def main():
    """
    主入口函数。

    流程：
    1. 打印横幅
    2. 获取 API Key 和 Base URL（从输入或环境变量）
    3. 初始化 LLM 客户端
    4. 创建工具注册表
    5. 创建 Agent 实例
    6. 进入交互循环

    命令行参数：
        --autopilot   全托管：工具确认自动批准，不等人敲 y/回车。
                      /p 打断仍然有效；危险命令黑名单仍然硬拦截。
    """
    if "--help" in sys.argv or "-h" in sys.argv:
        print_help()
        return
    autopilot = "--autopilot" in sys.argv
    # ============ --mode=A|B:推断型前提的处理方式(2026-12-01) ============
    # 作者要求:先做成启动参数,但**必须**同时留两个口子 ——
    #   1. GUI 将来能随时改(见 interaction_mode.subscribe / set)
    #   2. 对话中能改(/mode 命令,模型上一轮结束后、等输入的空档)
    # 所以模式状态放在 interaction_mode 模块里,而不是在 main 里存个局部变量。
    import interaction_mode
    for _arg in sys.argv[1:]:
        if _arg.startswith("--mode="):
            # 同样先判合法性:set() 返回 False 只表示"值没变",不是"无效"
            if interaction_mode.normalise(_arg) is None:
                ui.raw(f"  {paint('⚠️ 未知模式', YELLOW)}: {_arg}"
                       " —— 可用 --mode=A(标注不阻塞) / --mode=B(标注并等待)")
            else:
                interaction_mode.set(_arg, source="startup")
            break
    # ============ --trace:输出诊断开关(2026-11-12) ============
    # 用户要复现"清屏"给我看日志,但设环境变量容易漏
    # (第一次给的日志里只有我自己测试那一行,变量根本没传进去)。
    # 所以给个命令行开关:
    #     python main.py --trace
    # 等价于 DUMMY_OUTPUT_TRACE=1,但要简单得多。
    # 必须在 import ui 之后尽早设置 —— ui 模块在 import 时就读了环境变量。
    if "--trace" in sys.argv:
        os.environ["DUMMY_OUTPUT_TRACE"] = "1"
        import ui as _ui_mod
        _ui_mod._TRACE = True
        # 同时装 stdout 探针:抓"谁在写清屏序列"(2026-11-16)
        _ui_mod._hook_stdout()
        print(f"[trace] 输出诊断已开启 → {_ui_mod._TRACE_PATH}")
        print("[trace] stdout 探针已装 —— 一旦有人写清屏序列,会记录调用栈")

    print_banner()

    # ===========================================================
    # Step 0: .env 加载已在模块顶部完成(必须在 import ui 之前,
    #         否则 DUMMY_UI 等变量读不到 —— 见文件头注释)
    # ===========================================================

    # ===========================================================
    # Step 1: 获取凭证
    # 本工具兼容任何 OpenAI 格式的 LLM API——DeepSeek / OpenAI /
    # Ollama 本地 / vLLM / 其他兼容服务均可,只需配置
    # base_url + api_key + model 三个参数
    # ===========================================================
    # 优先级：环境变量 > 用户输入
    # 环境变量方式更安全（不小心分享代码时不会泄露 API Key）
    # 也是生产环境的推荐做法
    # ===========================================================

    # 尝试从环境变量读取 API Key（支持两个变量名，兼容不同习惯）
    api_key = os.environ.get("DUMMY_API", "").strip()
    if not api_key:
        api_key = os.environ.get("DUMMY_AGENT_API_KEY", "").strip()
    if not api_key:
        api_key = input("请输入你的 API Key (DeepSeek / OpenAI / 其他兼容服务): ").strip()
        if not api_key:
            ui.raw("错误: API Key 不能为空。")
            ui.raw("你可以设置环境变量 DUMMY_API 或 DUMMY_AGENT_API_KEY 避免每次都输入。")
            sys.exit(1)

    # 尝试从环境变量读取 Base URL
    base_url = os.environ.get("DUMMY_AGENT_BASE_URL", "").strip()
    if not base_url:
        base_url = input("请输入 API Base URL (直接回车使用默认 DeepSeek 地址): ").strip()
        if not base_url:
            base_url = "https://api.deepseek.com"

    # 模型名:优先环境变量 DUMMY_AGENT_MODEL,默认 deepseek-v4-flash。
    # 任何 OpenAI 兼容服务的模型名都可以(如 gpt-4o / qwen2.5 / llama3 等)。
    model = os.environ.get("DUMMY_AGENT_MODEL", "deepseek-v4-flash").strip()

    ui.raw(f"\n  模型: {model}")
    ui.raw(f"  地址: {base_url}")
    ui.raw()

    # ===========================================================
    # Step 2: 初始化组件（依赖注入）
    # ===========================================================
    # 创建顺序：首先 LLM 客户端（无依赖）
    #         然后工具注册表（无依赖）
    #         最后 Agent（依赖前两者）
    # ===========================================================
    llm = LLMClient(api_key=api_key, base_url=base_url, model=model)
    # 告诉输入层当前模型 —— 它用"窗口 × 15%"决定粘贴走内联还是存文件
    set_model_name(model)
    registry = create_default_registry()
    agent = DummyAgent(llm_client=llm, tool_registry=registry)
    # 全托管模式:自动批准工具确认,不等人敲 y / 回车。
    # /p 打断仍然有效(监听线程一直在跑),危险黑名单仍然硬拦截。
    agent.autopilot = autopilot
    # ============ 启动时清理遗留会话锁(2026-12-01) ============
    # 关窗口/崩溃/强杀时 release_session_lock() 执行不到,锁留在库里;
    # 而 LOCK_TTL_SECONDS = 24 小时,那会话一整天都恢复不了。
    # 实测:用户恢复会话时被 pid:27312 拦住,而那个进程早就没了。
    #
    # 只清"持有进程确实不存在"的,活着的锁一个都不碰(见 stale_locks 的判据)。
    # 放在启动时做一次:要调系统命令查进程,几百毫秒,没必要每轮跑。
    try:
        import stale_locks
        stale_locks.clean_stale_locks(agent.session_store, verbose=True)
    except Exception as e:
        ui.raw(f"  (清理遗留锁时出错,已忽略: {type(e).__name__})")
    if autopilot:
        ui.raw(f"{paint('🤖 autopilot 模式', YELLOW)}:"
               "工具确认自动批准(危险命令仍会被拒绝)")
        ui.raw("   支持忙时监听的入口可使用 /p 打断\n")
    # 启动即显示当前模式 —— 用户要知道"模型推断"会被怎么对待,
    # 否则模式生效与否只能靠猜。对话中可用 /mode 改。
    ui.raw(f"{paint('🧭 交互模式', CYAN)}: {interaction_mode.describe()}"
           f"  (随时可 /mode a|b 切换)")

    # ===========================================================
    # Step 3: 交互循环
    # ===========================================================
    # 这是一个典型的 REPL（Read-Eval-Print Loop）模式：
    # 读取用户输入 → 交给 Agent 处理 → 打印结果 → 继续
    # ===========================================================
    ui.raw("输入 /help 查看命令列表，输入 /quit 退出。\n")

    if not agent.busy_input_available:
        ui.raw("当前入口不支持忙时监听。等待操作返回后再输入，确认提示中仍可使用 /p。")
    else:
        ui.raw("忙时 /status 查看阶段，/p 停止。其他正文回车后交给模型调整后续工作。")

    while True:
        try:
            # 读取(提示符由 UI 层给,样式可插拔)
            # 走输入层统一入口:它负责拖拽路径识别 + 长文本转文件,
            # 将来换输入库也只改 input_layer.py(见该模块头部的说明)。
            # 传 agent 是为了读输入期间暂停 /p 打断监听 ——
            # 否则它和 prompt_toolkit 抢同一个控制台,会丢字符(2026-10-19 修)。
            raw, drop = read_input_with_drop(ui.prompt(), agent)
            if drop:
                # 拖拽文件 → 给模型**路径**(不自动读内容,由模型自己决定)
                user_input = format_drop_message(drop)
                # 整行灰色 —— 这是【系统提示】不是对话内容,
                # 用颜色和用户/模型的文字区分开(2026-10-19 作者要求)
                ui.raw(paint(f"  📎 已拖入 {drop['path']}", GRAY_DIM))
            else:
                # 长文本转存、内联合并、灰字提示**都已在输入层做完** ——
                # read_input 的返回值就是最终要发的文本(可能含内联的粘贴内容)。
                # 这里只去掉两侧空白;不能用 strip() 把内联内容也切掉,
                # 所以只 rstip 行尾(用户误敲的空格)。
                user_input = raw.rstrip()

            # ---------------------------------------------------
            # 处理内置命令（不经过 Agent 处理）
            # ---------------------------------------------------
            if not user_input:
                continue

            if user_input.lower() in ("/quit", "/exit", "/q"):
                ui.raw("再见！")
                _release_current_session_lock(agent)
                break

            if user_input.lower() == "/help":
                print_help()
                continue

            if user_input.lower() == "/mode" or user_input.lower().startswith("/mode "):
                _handle_mode_command(user_input)
                continue

            if user_input.lower() == "/reset":
                agent.reset()
                ui.raw(f"{paint('✅ 对话历史已重置', GREEN)}\n")
                continue

            if user_input.lower() == "/resume":
                ok = agent.resume_last_session()
                if ok:
                    restored_session_id = agent.current_session_id
                    restored_count = len(agent.get_history())
                    ui.raw(f"{paint('✅ 已恢复上一个会话', GREEN)}: {restored_session_id}")
                    ui.raw(f"📝 当前会话历史 ({restored_count} 条消息)\n")
                else:
                    ui.raw(f"{paint('⚠️ 没有可恢复的历史会话', YELLOW)}。\n")
                continue

            if user_input.lower().startswith("/resume "):
                session_id = user_input.split(maxsplit=1)[1].strip()
                ok = agent.resume_session(session_id)
                if ok:
                    restored_count = len(agent.get_history())
                    ui.raw(f"{paint('✅ 已恢复会话', GREEN)}: {agent.current_session_id}")
                    ui.raw(f"📝 当前会话历史 ({restored_count} 条消息)\n")
                else:
                    ui.raw(f"{paint('⚠️ 无法恢复会话', YELLOW)}: {session_id}\n")
                continue

            if user_input.lower().startswith("/sessions"):
                # /sessions del <id>:删除会话(连带消息/归档/记忆)
                parts = user_input.split()
                if len(parts) >= 3 and parts[1].lower() == "del":
                    # 逻辑已提成 delete_session_command(可测)——这里只打印
                    for line in delete_session_command(agent, parts[2]):
                        ui.raw(line)
                    continue
                sessions = agent.session_store.list_sessions()
                if not sessions:
                    ui.raw(f"{paint('🗂️ 当前没有任何持久化会话', NEUTRAL)}。\n")
                else:
                    ui.raw(f"{paint('🗂️ 持久化会话列表', NEUTRAL)}:")
                    for idx, session in enumerate(sessions, start=1):
                        message_count = int(session.get("message_count", 0))
                        created_at = format_local_time(session.get("created_at", ""))
                        updated_at = format_local_time(session.get("updated_at", ""))
                        ui.raw(
                            f"  [{idx}] {session['id']} "
                            f"| messages={message_count} "
                            f"| created={created_at} "
                            f"| updated={updated_at}"
                        )
                ui.raw()
                continue

            if user_input.lower().startswith("/workspace"):
                # garage 工作区管理(用户 2026-11-02 定:清理手动触发)
                parts = user_input.split()
                sub = parts[1].lower() if len(parts) > 1 else ""
                if sub == "clean":
                    n, size = workspace.clean()
                    ui.raw(f"🧹 已清空 garage: {n} 个文件, "
                           f"{size / 1024:.1f} KB\n")
                else:
                    items = workspace.listing()
                    if not items:
                        ui.raw(f"🧰 garage 是空的: {workspace.active_dir()}\n")
                    else:
                        ui.raw(f"🧰 garage ({len(items)} 项): {workspace.active_dir()}")
                        for name, size in items:
                            ui.raw(f"   {name}  {size / 1024:.1f} KB")
                        ui.raw("   (清空: /workspace clean)\n")
                continue

            if user_input.lower() == "/tools":
                tool_list = registry.list_tools()
                ui.raw(f"{paint('📦 可用工具', NEUTRAL)} ({len(tool_list)}):")
                for name in tool_list:
                    ui.raw(f"   - {name}")
                ui.raw()
                continue

            if user_input.lower().startswith("/history"):
                parts = user_input.split()
                # /history del <N>:删除当前会话第 N 条记录(含关联消息)
                if len(parts) >= 3 and parts[1].lower() == "del":
                    try:
                        idx = int(parts[2])
                    except ValueError:
                        ui.raw("用法: /history del <序号>(序号见 /history 列表)")
                        ui.raw()
                        continue
                    if idx < 0 or idx >= len(agent.history):
                        ui.raw(
                            f"序号越界: 历史共 {len(agent.history)} 条"
                            f" (0-{len(agent.history) - 1})"
                        )
                        ui.raw()
                        continue
                    if idx == 0:
                        ui.raw("不能删除 system prompt(第 0 条)。")
                        ui.raw()
                        continue
                    # 整组增删的判据提成了纯函数 tool_block_indices(可测)。
                    # 这里只负责:算出集合 → 从大到小弹出 → 落盘 → 打印。
                    to_delete = tool_block_indices(agent.history, idx)
                    for i in sorted(to_delete, reverse=True):
                        agent.history.pop(i)
                    agent._persist_history()
                    ui.raw(f"{paint('🗑️ 已删除', NEUTRAL)} {len(to_delete)} 条记录(序号 {idx} 及其关联)。\n")
                    ui.raw()
                    continue
                history = agent.get_history()
                ui.raw(f"{paint('📝 对话历史', NEUTRAL)} ({len(history)} 条消息):")
                for i, msg in enumerate(history):
                    role = msg["role"]
                    content_preview = (str(msg.get("content", ""))[:100]
                                       if msg.get("content") else "(tool_calls)")
                    ui.raw(f"  [{i}] {role}: {content_preview}")
                ui.raw()
                continue

            if user_input.lower().startswith("/search"):
                for line in handle_search_command(user_input, agent.session_store):
                    ui.raw(line)
                continue

            if user_input.lower().startswith("/archive"):
                # 归档治理:计划 → 确认 → 执行,顺序在 run_archive_command 里,
                # 这里只负责把 confirm 接到真实终端上。
                for line in run_archive_command(
                        agent, user_input,
                        lambda: read_plain("  确认执行归档?不可撤销 (y/N): ")):
                    ui.raw(line)
                continue

            if user_input.lower().startswith("/memories"):
                for line in handle_memories_command(user_input, agent.session_store):
                    ui.raw(line)
                continue

            if user_input.lower().startswith("/skills"):
                for line in handle_skills_command(user_input):
                    ui.raw(line)
                continue

            if user_input.lower().startswith("/lessons"):
                for line in handle_lessons_command(user_input, agent.session_store):
                    ui.raw(line)
                continue

            if user_input.lower().startswith("/improve"):
                parts = user_input.split()
                tool = parts[1] if len(parts) > 1 else ""
                if not tool:
                    ui.raw("用法: /improve <工具名>（如 terminal / read_file）")
                    continue
                agent.run_improvement(tool)
                continue

            # ---------------------------------------------------
            if user_input.lower().split()[:1] == ["/task"]:
                ui.raw(agent.task_command(user_input))
                continue
            if user_input.lower() == "/activity":
                ui.raw(agent.activity_report())
                continue
            if user_input.lower().split()[:1] in (["/status"], ["/pause"], ["/cancel"],
                                                  ["/continue"], ["/recovery"], ["/resolve"]):
                ui.raw(agent.control_session(user_input[1:].lower()))
                continue
            if user_input.lower().split()[:1] == ["/inbox"]:
                user_input = handle_inbox_command(agent, user_input.lower())
                if not user_input:
                    continue

            # 交给 Agent 处理
            # ---------------------------------------------------
            ui.show(KIND_SPINNER, "Agent 思考中...")
            response = agent.chat(user_input)
            # ============ 区分"中止"与"正常回答"(2026-11-25) ============
            # 打断后 chat() 返回 INTERRUPTED_TEXT —— 那不是模型说的话,
            # 用 KIND_AGENT 显示会让人误以为模型回答了这一句。
            # 中止时已经打印过"⏹ 本轮已中止",这里不再重复输出正文。
            from session_store import INTERRUPTED_TEXT
            if response != INTERRUPTED_TEXT:
                ui.show(KIND_AGENT, response)
            # 用量统计(当前会话累计 + 本次请求 + 成本 + 窗口占用)
            ui.raw(f"{agent.format_usage_line()}\n")
            # 一轮结束:画分隔线把轮次切开(line 样式下才有;plain 下是空行)
            ui.show(KIND_DIVIDER)

        except KeyboardInterrupt:
            # Ctrl+C 处理 —— 优雅退出
            # 历史收口由 chat() 的 finally 负责(路线 3 单点收口),
            # 这里只需释放会话锁。
            ui.raw("\n\n再见！")
            _release_current_session_lock(agent)
            break

        except EOFError:
            # Ctrl+D 处理（Unix 终端下）
            ui.raw("\n\n再见！")
            _release_current_session_lock(agent)
            break

        except Exception as e:
            # 捕获并显示未预期的错误。
            #
            # ★ 必须真的打印 traceback(2026-10-09 修):
            #   原代码注释写着"显示完整 traceback 更有教育意义",但
            #   **没有 import traceback、也没有调用它** —— 实际只打了
            #   一行 "详细信息请看上方 traceback",而上方什么都没有。
            #   用户报的 "TypeError: process() takes no keyword arguments"
            #   就是被这个吞掉行号的(只能看到异常类型,看不到位置)。
            import traceback
            traceback.print_exc()
            ui.raw(f"\n{paint('❌ 发生错误', RED)}: {type(e).__name__}: {e}")
            ui.raw("   详细信息见上方 traceback。\n")
            # 不退出，让用户可以继续


def handle_search_command(user_input: str, store) -> list[str]:
    """/search 命令处理(纯函数,可测试)。

    返回要打印的行列表;调用方逐行 print。
    """
    query = user_input[len("/search"):].strip()
    if not query:
        return ["用法: /search <关键词>  (例如 /search 压缩)", ""]
    hits = store.search(query)
    if not hits:
        return [f"未找到与 '{query}' 相关的结果", ""]
    lines = [f"🔍 搜索 '{query}' ({len(hits)} 条):"]
    for h in hits:
        src_tag = "归档原文" if h["source"] == "archive" else "消息"
        lines.append(f"  [{src_tag}] session={h['session_id'][:8]} "
                     f"seq={h['seq']} score={h['score']:.2f}")
        lines.append(f"      {h['snippet']}")
    lines.append("")
    return lines


def handle_memories_command(user_input: str, store) -> list[str]:
    """/memories 命令处理(纯函数,可测试)。

    支持:/memories(列出)、/memories del <id>(删除)。
    返回要打印的行列表。
    """
    parts = user_input.split()
    if len(parts) >= 3 and parts[1].lower() == "del":
        try:
            mid = int(parts[2])
        except ValueError:
            return ["用法: /memories del <id>", ""]
        ok = store.govern_forget(mid, actor="user", reason="/memories del")
        if not ok and any(m["id"] == mid and m["priority"] == "P0"
                          for m in store.list_memories()):
            return [f"记忆 #{mid} 受 P0 保护，未删除。", ""]
        return [f"已删除记忆 #{mid}" if ok else f"记忆 #{mid} 不存在", ""]
    mems = store.list_memories()
    if not mems:
        return [f"{paint('🧠 (暂无记忆)', PURPLE)}", ""]
    lines = [f"{paint('🧠 记忆', PURPLE)} ({len(mems)} 条):"]
    for m in mems:
        lines.append(
            f"  [{m['id']}] [{m['category']}] {m['fact']} "
            f"(conf={m['confidence']:.1f}, hits={m['hits']}, "
            f"来自 {m['session_id'][:8]})"
        )
    lines.append("")
    return lines


if __name__ == "__main__":
    main()

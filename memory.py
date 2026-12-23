"""跨 Session 记忆抽取(Phase 2.4)。

对话结束 → LLM 抽取事实(fact/category/confidence/replace_id)
→ 冲突覆盖或新增 → memories 表;事件日志 logs/memory.jsonl。

设计要点(见 docs/cross-session-memory.md):
- 抽取是旁路调用:不污染对话历史,失败绝不影响主流程
- LLM 提议 replace_id，写入前校验状态与证据
- 事件日志可审计:extract / extract_failed 全部落盘
"""

import json
import os
import re
from datetime import datetime, timezone
from typing import Any

EXPAND_PROMPT = """你是查询扩展器。把用户的提问转成 2-4 个用于检索记忆库的检索词
(名词性概念,1-8 字)。要求:提取主题名词,去掉问句语气词
(什么/是/分别/用/吗/呢/怎么样/请),不要疑问句,不要解释。
只输出 JSON 数组,例如:["前端框架", "后端框架", "技术选型"]。
用户提问:{question}"""


def parse_terms(text: str) -> list[str]:
    """解析检索词 JSON 数组(容错:标准 JSON → 围栏 → 双引号正则兜底)。

    非法输入返回空列表,调用方回退到原始问句。
    """
    t = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    try:
        data = json.loads(t)
        if isinstance(data, list):
            return [str(x).strip()[:20] for x in data if str(x).strip()]
    except json.JSONDecodeError:
        items = re.findall(r'"([^"]{1,20})"', t)
        return items
    return []

EXTRACT_PROMPT = """你是记忆蒸馏器(Hermes 方式)。把对话中值得长期记住的信息
蒸馏成精炼的事实条目,输出 JSON 数组,不要输出任何其他内容。

已有记忆列表(用于合并与容量管理):
{existing}

输出格式,每条一个对象:
{{"fact": "精炼事实", "category": "偏好|项目|技术|其他", "source": "user_said|model_inferred", "scope": "turn|durable|uncertain", "user_quote": "对应的完整原话或空串", "confidence": 0.0~1.0, "replace_id": 数字或 null, "semantic_type": "fact|intent|plan|preference|commitment|opinion|guess", "constraints": "上下文约束(原文照录,没有就空串)"}}

============ semantic_type / constraints (2026-12-16, A1.3 OBJ-3) ============
semantic_type 是**语义类型**,和上面的 category(主题)是**两回事**:
  - fact 事实(已发生) / intent 意图 / plan 计划(还没做) /
    preference 偏好 / commitment 承诺 / opinion 观点 / guess 推测
  - 例:用户说"我打算下个月做 X" → semantic_type=plan(不是 fact)
constraints 是**上下文约束**(否定/条件/适用范围/时间/主体/模态/限定语),
  原文照录一小段;没有就空串 ""。
  - 例:用户说"周末不加班" → constraints 里必须有"不"(否定);
    "如果内存够用就上 Redis" → constraints 里有"如果…就"(条件)
  - **拆条时不能把否定/条件丢掉**(A1.3 OBJ3-2)

规则(写入时蒸馏,重要):
- fact 要精炼、信息密集;同类信息合并成一条
  (如"预算先定 5000 后来改成 8000" → "最终预算是 8000 元")
- **精确值必须原样保留**:涉及数量、专名、名称、端口、路径、清单时,
  具体值不得省略、不得概括成"若干/多个"——如"团队在北京、上海、深圳
  三个城市都有分部"要保留完整清单与数量,不能写成"团队分部在多个城市"
- 只有同一对象的同一属性发生变化时才填 replace_id。主题相关但属性不同要分开。
  更正时检查每一条受影响的旧记录，不能只改第一条。无变化的旧事实不重复输出。
- 单次指令、交付物行数、临时分支状态、进度和澄清提问不进入长期记忆。
  只有明确表达的持续偏好才能写 preference。不要把一次追问概括为长期习惯。
- 可选 tool_quote 字段仅填本轮回答中引用的完整工具输出行，无法定位时省略。
- 对每条候选单独判定 scope。一次性要求、临时例外和运行快照为 turn，长期有效为 durable，不清楚为 uncertain。
- 同一句里的追问、当次限制和长期要求必须拆开。不能由其中一项推断其他项的期限。
- user_said 的 durable 候选在 user_quote 逐字引用支持它的完整分句，保留否定和条件。禁止引用模型回答。

============ 长度纪律:一条事实一件事(2026-12-07) ============
**每条 fact 不超过 {max_chars} 字。** 记忆是"检索单元",不是"摘要段落" ——
注入时只放得下 400 字符,一条 350 字就顶掉了所有其它记忆。

超过 {max_chars} 字怎么办:**拆成多条**,每条只讲一件事。
不同维度的事实必须分开,因为它们会被不同的提问单独召回:

  反例(一条 355 字,六个事实压在一起):
    "第四届大赛一句话结论:前5名拿技师、优胜奖拿高级工、前50%之外
     只发证书;三条硬前提——须有国家标准、不能重复晋升、证书经审核;
     2026年4月在70个赛项…"
  正例(拆成五条,各自可独立检索、独立更新):
    "第四届大赛 2026-04-20~24 在新乡举办,70 个赛项、1306 名选手"
    "赛项前 5 名(双人前 3 名)晋升技师(二级)"
    "优胜奖(第 4 名以后且前 50% 以内)晋升高级工(三级)"
    "无国家职业技能标准的赛项不晋升,只发奖牌荣誉"
    "已具相应等级的不重复晋升,以报名时持有等级为准"

判断标准:如果一个问句只该召回其中一句,那它们就该是两条。
时间、地点、名次规则、限制条件是**不同的事**,不要合并成"某大赛政策"。
- 只输出值得长期记住的事实,忽略临时信息(问候、单次任务细节)

============ source:必须分清"谁说的"(2026-12-01) ============
对话里有两种声音,`用户:` 开头的是用户说的,`模型:` 开头的是你
(模型)说的。**这两者的可信度完全不同**,必须如实标注:

- source = "user_said":这条信息的依据是**用户在对话里明确说过的话**。
  用户的要求、偏好、纠正、给的事实,都属于这一类。
- source = "model_inferred":这条信息是**模型自己推断、主张、或设计出来
  的东西** —— 你自己提出的方案、你认为"应该这样"的规格、你做的取舍。
  哪怕它最后被做进了交付物,**只要用户没亲口确认过**,就是 model_inferred。

硬性要求:
- 标成 user_said 的条目,**必须能在 `用户:` 开头的句子里找到依据**。
  找不到就标 model_inferred —— 宁可标错成模型推断,也不能谎称用户说过。
- 凡是描述"规格/标准/应该长什么样"的条目,尤其要核对:
  这是用户要求的,还是你自己定下来的?
- category=偏好 只用于 user_said。模型自己主张的偏好不是偏好。

为什么这条这么重要:实测出现过模型把自己脑补的排版规格("独立表格 +
20 行空白 + 强制另起一页")存成 [偏好] conf=0.95,下次会话注入后模型
把它当成用户偏好照做,同一个错误被固化了一整天。

- confidence 表示**证据强度**,不是"你觉得有多对":
  用户明确说过 → 0.9~0.95;用户含糊提过 → 0.7~0.85;
  你从行为/上下文推断 → 0.5~0.7。不要给推断出来的东西打 0.95。"""


# ============ 记忆条目长度上限(2026-12-07) ============
# 实测:34 条记忆里 5 条超过 280 字,最长 355 字。那些早已不是"事实条目",
# 而是把整段对话的结论塞进了一条(#27 一条里压了六个事实)。
#
# 危害不在存储,在**注入**:每轮记忆预算只有 400 字符,一条 355 字就顶掉了
# 其它所有记忆 —— 34 条记忆里每轮只能看到 6%。
#
# 所以两条措施:
#   ① 提示词要求一条只讲一件事,超过就拆(见 EXTRACT_PROMPT)
#   ② 解析层兜底截断:模型不听话时,宁可截断也不能让它撑爆注入预算
#
# 120 字是权衡:400 字符预算能装 3 条,同时容得下一句话说完的事实 +
# 必要的精确值(路径、端口、清单)。
MAX_FACT_CHARS = 120


def _clip_fact(text: str) -> str:
    """把超长事实截到 MAX_FACT_CHARS,并在末尾留痕。

    ============ 为什么截而不丢(2026-12-07) ============
    整条丢掉太浪费:超长条目里往往前半是核心事实。截断 + 标记至少保住了
    开头,而且标记本身提示"这条被截过",便于事后人工检查。

    为什么不在截断处切断句子:按字符截最可预测。模型若按提示词拆条,
    根本走不到这里;走到这里说明它没听话,此时保住前缀比保语义更重要。
    """
    t = (text or "").strip()
    if len(t) <= MAX_FACT_CHARS:
        return t
    return t[:MAX_FACT_CHARS - 1].rstrip() + "…"


def parse_facts_response(text: str) -> list[dict[str, Any]]:
    """解析 LLM 返回的 JSON 事实列表。

    容错三级:标准 JSON → 去掉 ```json 围栏 → 正则逐对象兜底。
    非法项直接丢弃(抽取失败面最小化)。
    """
    t = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    data: Any = None
    try:
        data = json.loads(t)
    except json.JSONDecodeError:
        objs = re.findall(r"\{[^{}]*\"fact\"[^{}]*\}", t)
        data = [json.loads(o) for o in objs] if objs else []
    if not isinstance(data, list):
        return []
    facts: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict) or not item.get("fact"):
            continue
        facts.append(
            {
                "fact": _clip_fact(str(item["fact"])),
                "category": str(item.get("category") or "其他")[:20],
                "source": _norm_source(item.get("source")),
                "confidence": float(item.get("confidence") or 0.8),
                "replace_id": item.get("replace_id"),
                "tool_quote": str(item.get("tool_quote") or "").strip(),
                "scope": item.get("scope"),
                "user_quote": str(item.get("user_quote") or "").strip(),
                "semantic_type": _norm_semantic_type(item.get("semantic_type")),
                "constraints": str(item.get("constraints") or "").strip()[:200],
            }
        )
    return facts


# ============ semantic_type 兜底(2026-12-16, A1.3 OBJ-3) ============
# 模型可能不给 / 给不认识的值 → 兜底成 fact(最保守的「已发生的事实」)。
# 语义类型 ≠ category(主题):category 是「关于什么」,这是「是什么类型的主张」。
_SEMANTIC_TYPES = ("fact", "intent", "plan", "preference", "commitment",
                  "opinion", "guess")


def _norm_semantic_type(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    return s if s in _SEMANTIC_TYPES else "fact"


# ============ source 的兜底（2026-12-01；2026-12-18 修）============
# 提示词已经要求模型如实标注,但模型不一定照做(可能漏字段、可能全标
# user_said)。代码这边只做**形状上的兜底**,不判断内容对错:
#   · 没给 source 或给了不认识的值 → 一律按 model_inferred(保守:
#     宁可把用户的话降级成推断,也不能把推断升级成用户要求)
#
# ============ 为什么删掉「category=偏好 → 强制 user_said」（2026-12-18）============
# 旧规则是：category=偏好 → 强制 source=user_said。
# 后果：模型推断（source=model_inferred）标成 category=偏好 →
#   被强改成 user_said → state 又按 source 推成 confirmed →
#   evidence 又按 source 判 direct。
#   **一次模型推断获得了「用户确认 + 直接证据」两个标记** —— 冒充用户。
# 根因：**category 是「主题」，不该参与「谁说的」的判定**。
#   「是不是用户偏好」是 semantic_type（preference）的事；「谁说的」是 source 的事。
# 现在：source 只看模型给的 source 字段本身，category 不参与。
_VALID_SOURCES = ("user_said", "model_inferred", "unknown")


def _current_dialogue(history: list[dict]) -> list[dict]:
    """隔离系统合成消息和旧轮次。保留本轮工具消息供本地核验引用。"""
    current = []
    turn = None
    for msg in history:
        meta = msg.get("_meta") or {}
        if meta.get("synthetic"):
            if meta["synthetic"] != "plan_gate" or not meta.get("user_text"):
                continue
            msg = {"role": "user", "content": meta["user_text"], "_meta": meta}
        if (msg.get("role") == "assistant" and
                msg.get("content") == "(这一版还没交出去,继续按下面的要求作答)"):
            continue
        if msg.get("role") == "user":
            if not meta.get("turn") or meta["turn"] != turn:
                current = []
            turn = meta.get("turn")
            current.append(msg)
        elif current and msg.get("role") in ("assistant", "tool"):
            current.append(msg)
    return current


def _text_content(message):
    """只持久化文本。多模态消息中的图片数据不写入对话事件。"""
    value = message.get("content")
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(str(part.get("text", "")) for part in value
                         if isinstance(part, dict) and part.get("type") == "text")
    return ""


def _last_user_text(history):
    return next((_text_content(m).strip() for m in reversed(history)
                 if m.get("role") == "user"), "")


def _excerpt(text, budget=3000):
    if len(text) <= budget:
        return text
    return text[:budget // 2] + "\n[中间已省略，不能据此确认缺失的限定]\n" + text[-budget // 2:]


def _question(text: str) -> bool:
    return text.rstrip().endswith(("?", "？", "吗", "么", "呢"))


def _admission(f, user_text, synthetic_texts):
    """单条写入判断不读取检索策略。pending 只报告，不作为有效记忆。"""
    if f["fact"] in synthetic_texts and f["fact"] != user_text:
        return "rejected", "synthetic"
    if f["scope"] == "turn":
        return "rejected", "turn_only"
    if f["scope"] not in (None, "durable"):
        return "pending", "scope_uncertain"
    if f["semantic_type"] == "intent" and f["scope"] != "durable":
        return "rejected", "unscoped_intent"
    quote = f["user_quote"]
    if quote and (f["source"] != "user_said" or quote not in user_text):
        return "pending", "unverified_quote"
    if f["source"] == "user_said" and f["scope"] == "durable":
        if not quote and f["fact"] != user_text:
            return "pending", "missing_quote"
        if _question(quote or user_text):
            return "pending", "question_only"
    if f["semantic_type"] == "preference" or f["category"] == "偏好":
        if _question(quote or user_text):
            return "rejected", "question"
    return None


def _assess_candidate(fact: str, source: str, history: list[dict]) -> tuple[str, str]:
    """只用本轮用户原文确认。单个关键词不能证明一条主张。"""
    text = _last_user_text(history)
    if source != "user_said" or not text or _question(text):
        return "inferred", ""
    if fact.strip() == text and not any(mark in fact for mark in ("?", "？", "…")):
        return "confirmed", text
    # 对拆分和改写仅记录相关原文，保持 inferred。排除 URL 中碰巧匹配的词。
    clean = re.sub(r"https?://[^\s一-鿿]+", "", text)
    if fact.strip() in clean:
        return "inferred", fact.strip()
    for word in re.findall(r"[A-Za-z0-9_+-]{4,}|[一-鿿]{3,}", fact):
        if word in clean and word.lower() not in {"main", "branch", "version", "compare"}:
            pos = text.rfind(word)
            return "inferred", text[max(0, pos - 80):pos + len(word) + 80]
    return "inferred", ""


def _tool_reference(f: dict, dialogue: list[dict]):
    """只关联回答、候选、原始工具行三方共有的片段。多个来源时不猜。"""
    fact, quote = f["fact"], f["tool_quote"]
    answers = [_text_content(m) for m in dialogue if m["role"] == "assistant"]
    matches = set()
    for msg in dialogue:
        if msg.get("role") != "tool" or not msg.get("tool_call_id"):
            continue
        value = msg.get("content")
        if (not isinstance(value, str) or "ToolResult 已截断" in value
                or value.startswith(("[未执行]", "[结果未知]", "[错误]"))):
            continue
        obs = (msg.get("_meta") or {}).get("observation", {})
        if obs.get("effect") in ("结果未知", "工具报告失败或未执行"):
            continue
        for line in value.splitlines():
            if quote and line != quote:
                continue
            if not 4 <= len(line) <= 300 or line not in fact:
                continue
            if not quote and (len(line) < 8 or not obs.get("attempt") or line.startswith("[")):
                continue
            if any(line in answer for answer in answers):
                matches.add((obs.get("attempt") or msg["tool_call_id"], line))
    if len(matches) == 1:
        return matches.pop()
    return None


def _norm_source(raw: Any) -> str:
    """source 归一：只认模型自己声明的 source 字段（category 不参与）。"""
    s = str(raw or "").strip()
    return s if s in _VALID_SOURCES else "model_inferred"


class MemoryExtractor:
    """LLM 事实抽取器:对话 → 事实列表 → memories 表(冲突覆盖)。"""

    def __init__(self, llm, store, log_path: str | None = None):
        self.llm = llm
        self.store = store
        self.last_decisions = []
        if log_path is None:
            base = os.path.dirname(os.path.abspath(__file__))
            log_path = os.path.join(base, "logs", "memory.jsonl")
        self.log_path = log_path

    def expand_query(self, question: str) -> list[str]:
        """LLM 把问句扩展成检索词(PlugMem 意图路由,方案 A 2026-08-11)。

        T5 回归实测:完整问句做 FTS 短语查询与记忆事实无共享关键词,
        检索不命中(8/30)。改为先提炼名词性概念("技术栈?" →
        ["前端框架","后端框架","技术选型"]),命中率大增。
        任何失败(调用异常/解析失败/空)回退 [question],不中断。
        """
        try:
            resp = self.llm.chat(
                messages=[
                    {"role": "system",
                     "content": EXPAND_PROMPT.format(question=question)},
                    {"role": "user", "content": question},
                ],
                temperature=0.0,
            )
            terms = parse_terms(getattr(resp, "content", ""))
        except Exception:
            return [question]
        return terms or [question]

    def extract_from_history(
        self, history: list[dict], session_id: str, store=None, *, adoption_guard=None
    ) -> tuple[int, int]:
        """从对话历史抽取并落库。返回 (新增+覆盖数, 覆盖数)。

        任何失败(调用异常/解析失败/空结果)都记事件日志并安全降级,
        返回 (0, 0),绝不影响对话主流程。

        store: MIG-5.4（2026-12-18）—— 可由调用方传入（默认 self.store）。
          门面 ingest(store=...) 用它，避免「收下 store 参数却写 extractor 自己那个库」。
        """
        # adoption_guard is a read-only runtime callback, checked before the call
        # and again under the memory writer lock. Standalone callers may omit it.
        self.last_decisions = []
        store = store if store is not None else self.store
        if adoption_guard is not None and not adoption_guard():
            return 0, 0
        synthetic_texts = {m["content"].strip() for m in history
                           if (m.get("_meta") or {}).get("synthetic")
                           and isinstance(m.get("content"), str)}
        history = _current_dialogue(history)
        if not history:
            return 0, 0
        user_text = _last_user_text(history)
        user_lines = [_text_content(m).strip() for m in history if m["role"] == "user"]
        # The complete catalogue validates replacement IDs and preserves governance.
        # Only active facts may be supplied as model context.
        existing = store.list_memories()
        def source_snapshot(rows):
            # Hits and timestamps are bookkeeping, not the supplied facts or versions.
            return [{k: v for k, v in row.items()
                     if k not in ("hits", "created_at", "updated_at")} for row in rows]
        existing_snapshot = source_snapshot(existing)
        existing_text = "\n".join(
            f"{m['id']}. [{m['category']}] {m['fact']}" for m in existing
            if m.get("lifecycle") == "active"
        ) or "(无)"
        conv = "\n".join(
            f"{'用户' if m['role'] == 'user' else '模型'}: {_text_content(m)}"
            for m in history
            if m["role"] in ("user", "assistant") and _text_content(m)
        )
        try:
            if adoption_guard is not None and not adoption_guard():
                return 0, 0
            if source_snapshot(store.list_memories()) != existing_snapshot:
                return 0, 0
            resp = self.llm.chat(
                messages=[
                    {"role": "system",
                     "content": EXTRACT_PROMPT.format(
                         existing=existing_text, max_chars=MAX_FACT_CHARS)},
                    {"role": "user", "content": _excerpt(conv)},
                ],
                temperature=0.1,
            )
            facts = parse_facts_response(getattr(resp, "content", ""))
        except Exception as e:
            self._log_event(
                {"event": "extract_failed", "session": session_id,
                 "error_type": type(e).__name__}
            )
            return 0, 0
        if not facts:
            self._log_event(
                {"event": "extract_failed", "session": session_id,
                 "error_type": "empty_or_invalid"}
            )
            return 0, 0

        existing_by_id = {m["id"]: m for m in existing}
        accepted = updated = 0
        # SDD: A1.3-OBJ1-3, A1.3-OBJ3-3
        # 一次抽取共用一个事件。整批原子提交，拒绝的候选不写证据、不计成功。
        try:
            with store.memory_transaction() as conn:
                # The writer lock excludes persistent control changes until commit.
                if adoption_guard is not None and not adoption_guard():
                    self.last_decisions = [dict(index=i, outcome="rejected", reason="binding_invalidated")
                                           for i in range(len(facts))]
                    return 0, 0
                if source_snapshot(store.list_memories(conn=conn)) != existing_snapshot:
                    self.last_decisions = [dict(index=i, outcome="rejected", reason="sources_invalidated")
                                           for i in range(len(facts))]
                    return 0, 0
                event_id = None
                for index, f in enumerate(facts):
                    decision = {"index": index}
                    self.last_decisions.append(decision)
                    # 同轮可有多条补充。引用必须来自其中某条真实用户消息。
                    quoted = f["user_quote"]
                    origin = next((line for line in reversed(user_lines)
                                   if quoted and quoted in line), user_text)
                    reason = _admission(f, origin, synthetic_texts)
                    if reason:
                        decision.update(outcome=reason[0], reason=reason[1])
                        continue
                    rid = f["replace_id"]
                    if rid is not None:
                        if type(rid) is not int or rid not in existing_by_id:
                            decision.update(outcome="rejected", reason="invalid_target")
                            continue
                        old = existing_by_id[rid]
                        # 同主题的计划、事实和偏好并非一个属性，不能相互覆盖。
                        if old["semantic_type"] != f["semantic_type"]:
                            if old["lifecycle"] != "active":
                                decision.update(outcome="rejected", reason="inactive_target")
                                continue
                            rid = None
                        elif (old["fact"] == f["fact"] and old["constraints"] == f["constraints"]
                              and old["state"] == "confirmed"):
                            decision.update(outcome="rejected", reason="unchanged")
                            continue
                    if (rid is not None and f["semantic_type"] == "preference"
                            and (f["scope"] != "durable" or f["source"] != "user_said"
                                 or f["fact"] != (quoted or origin))):
                        decision.update(outcome="pending", reason="preference_scope")
                        continue
                    state, snippet = _assess_candidate(f["fact"], f["source"], history)
                    if f["user_quote"] and f["user_quote"] not in user_text:
                        state = "inferred"
                    if f["user_quote"] and state != "confirmed":
                        snippet = f["user_quote"]
                    reference = _tool_reference(f, history) if state != "confirmed" else None
                    tool_id = None
                    if reference:
                        tool_id, snippet = reference
                        state = "inferred"
                    result = store.write_memory(
                        session_id, f["fact"], f["category"], f["confidence"], rid,
                        source="model_inferred" if tool_id else f["source"],
                        state=state, semantic_type=f["semantic_type"],
                        constraints=f["constraints"], conn=conn,
                    )
                    decision.update(outcome=result.outcome, reason=result.reason)
                    if result.outcome == "rejected":
                        continue
                    if tool_id:
                        evidence_event = store.add_event(
                            session_id, snippet, kind="tool", source=tool_id, conn=conn)
                        kind = "indirect"
                    else:
                        if event_id is None:
                            event_id = store.add_event(session_id, conv, kind="message",
                                                       source="conversation", conn=conn)
                        evidence_event = event_id
                        kind = "direct" if state == "confirmed" else "inferred"
                    store.add_evidence(
                        result.memory_id, evidence_event, snippet=snippet, kind=kind,
                        version_id=result.version_id, conn=conn,
                    )
                    accepted += 1
                    updated += int(result.outcome == "updated")
        except Exception as exc:
            self.last_decisions = [dict(index=i, outcome="failed", reason="batch_rollback")
                                   for i in range(len(facts))]
            self._log_event({"event": "extract_failed", "session": session_id,
                             "decisions": self.last_decisions, "error_type": type(exc).__name__})
            return 0, 0
        self._log_event({"event": "extract", "session": session_id, "facts": accepted,
                         "conflicts": updated, "decisions": self.last_decisions,
                         "rejected": sum(d["outcome"] == "rejected" for d in self.last_decisions),
                         "pending": sum(d["outcome"] == "pending" for d in self.last_decisions)})
        return accepted, updated

    def _log_event(self, event: dict) -> None:
        """追加事件日志;日志失败静默(不影响主流程)。"""
        event["time"] = (
            datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        )
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass

"""turn_context.py — 本轮情况说明(替代 verify_stop 的判决角色)

============ 为什么要改 ============
`verify_stop.py` 原本是**判决者**:346 行硬规则(全量/收尾/晚于编辑/
豁免名单/上限 2 次),对"任务完成了吗""什么算证据"下判决,然后把结论
当驳回塞回模型。

三个实测 bug 证明这条路走不通——它们其实是**同一个病的三种症状**:
规则枚举不完现实。
  - `.bat` 不在豁免名单 → 让 pytest 去证明一个启动器能不能跑(荒谬)
  - "证据只能是全量 pytest" → 模型做的相关验证(drill/换行检查)全不被认
  - "上限 2 次"按轮清零 → 用户插一句话,安全阀重置

**根因**:这些判断被硬编码成规则,而现实总有枚举不到的情况。

============ 新方向 ============
把判断**还给 LLM**,agent 只做它擅长的:提供运行过程中产生的信息。

  ❌ 旧:门判决"你没证据,驳回"     → 模型无法反驳,只能去满足规则
  ✅ 新:门陈述"本轮改了什么、跑了什么"→ 模型自己判断够不够

这与项目既有原则一致:**可见性优先**(把事实摆出来,由人/模型判断),
而不是代替判断。

============ 边界(重要) ============
本模块**只陈述事实,不下判决**:
  - 不判"完成了没有"
  - 不判"证据够不够"
  - 不驳回、不计次、不设上限

模型拿到情况说明后可以:
  - 认为不够 → 继续验证
  - 认为够了 → 解释为什么,然后收尾
  - 认为任务本身不该这么验 → 说出来

**例外**:那些"不是语义判断"的事仍由代码硬保证,不归本模块管:
  - 历史协议合法性(tool_calls↔tool 配对)——API 协议,LLM 不能违反
  - 安全确认(要不要执行 rm)——人的判断
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

import workspace

# 观测记录的最大条数(防止上下文被撑爆;超出只保留最近的)
MAX_RUNS = 12
# 单条观测摘要的最大字符数
MAX_DIGEST = 160

# ---------------------- 计划与判据(Phase 4 Step 1) ----------------------
# 模型开工时写的计划文件,落在 garage(模型产物区,不进仓库)。
# 计划文件名前缀。实际路径见 plan_path():带会话后缀。
# ============ 为什么要按会话分文件(2026-12-01 实测) ============
# 原来固定 garage/_plan.md —— 全局单文件,跨会话共享。
# 实测后果(logs/conversation_20261201_172608.json #40/#70/#86/#288/#291/#344):
# 11-26 的会话写了一份"做 17 份 html 讲稿网页"的计划,12-01 的会话
# 一个字没写,回显却把那份旧计划当成本轮计划摆给模型看,
# 内容与当期任务(教案第二页 skill)毫无关系。
#
# 计划是"这一轮开工时写的",天然属于某个会话。文件名带上 session 后缀,
# 新会话读不到旧计划;resume 同一会话仍是同一个文件。
PLAN_FILE_PREFIX = "_plan_"
PLAN_FILE_LEGACY = "_plan.md"      # 旧版共享文件名,只读兼容

# 判据的三种合法前缀。**只认前缀,不看内容** ——
# 前缀是"协议"(代码保证),内容真伪是"语义"(模型判断)。这条界线来自
# docs/91-experiences/verification-gate-rollback-star.md:框架替模型做语义
# 判断的 verify_stop 就是因此被推翻的。
CRITERION_PREFIXES = (("cmd", "命令:"), ("num", "量:"), ("count", "计数:"))

# 回显时给模型看的标签。none = 未声明,如实报告,不是错误。
CRITERION_LABEL = {
    "cmd": "命令(可执行命令 + 通过条件)",
    "num": "量(可计算的量 + 阈值)",
    "count": "计数(可枚举的计数归零)",
    "none": "未声明",
}


def criterion_kind(step_line: str) -> str:
    """返回该步骤声明的判据形态:cmd / num / count / none。

    **不得**解析数字、执行命令、比对阈值 —— 只看前缀在不在。
    """
    for kind, prefix in CRITERION_PREFIXES:
        if prefix in step_line:
            return kind
    return "none"


# ============ 读到的 / 推断 分家(2026-12-02) ============
# 原来只有一个「## 前提」,模型把"亲眼读到的"和"自己推出来的"混在一起写。
# 实测事故:它把"模板里没有教学反思栏"(只看了前几段就下的结论)当既定事实,
# 基于这个错前提做了 45 轮改造,用户发火才发现那一栏就在模板里。
# 拆成两段后,回显能把「推断」单独摆出来 —— 用户一眼看到哪条没核实。
READ_HEADINGS = ("## 读到的",)
INFER_HEADINGS = ("## 推断", "## 假设", "## 待确认")
# 旧格式(「## 前提」「## 输入事实」)—— 分不清是读到的还是推断的,
# 一律按「推断」处理:宁可多提示一次没核实,也不能让错前提冒充事实。
LEGACY_PREMISE_HEADINGS = ("## 前提", "## 输入事实")

# 所有前提类段落的合集 —— 解析步骤时要整体切掉(那里的编号不是待办)
PREMISE_HEADINGS = READ_HEADINGS + INFER_HEADINGS + LEGACY_PREMISE_HEADINGS


def plan_filename(session_id: str | None) -> str:
    """该会话的计划文件名。没有 session_id 时退回旧共享名(兼容)。"""
    if not session_id:
        return PLAN_FILE_LEGACY
    return f"{PLAN_FILE_PREFIX}{str(session_id)[:8]}.md"


def plan_path(session_id: str | None) -> str:
    """计划文件的绝对路径。

    走上 workspace.resolve 而不是自己拼盘 —— 那里是"模型写的 _plan.md
    落到哪个文件"的唯一裁决点,两边用同一套规则才不会分叉。
    会话 id 由 resolve 内部记录(workspace.set_plan_session),这里传参只为
    兼容无 session 的场景。

    ============ 找不到时要全局搜(2026-12-02) ============
    模型可能把计划放在子目录(实测写了 `cw/_plan.md`)。重定向后它落在
    `garage/cw/_plan_<sid8>.md`,根目录下没有。所以这里必须能找回来,
    否则检查点和收尾回显都会以为"没写计划"。
    """
    if session_id:
        primary = os.path.join(workspace.active_dir(), plan_filename(session_id))
        if os.path.exists(primary):
            return primary
        found = find_plan_file(session_id)
        return found or primary
    return workspace.resolve(PLAN_FILE_LEGACY)


def find_plan_file(session_id: str | None) -> str | None:
    """在 garage 下递归找该会话的计划文件,返回路径或 None。

    只认文件名恰好是 _plan_<sid8>.md 的 —— 不做模糊匹配,
    免得把别的会话或别的文件当成计划。
    """
    if not session_id:
        return None
    name = plan_filename(session_id)
    root = workspace.active_dir()
    for dirpath, _dirnames, filenames in os.walk(root):
        if name in filenames:
            return os.path.join(dirpath, name)
    return None


def _without_section(text: str, headings: tuple[str, ...]) -> str:
    """返回删掉指定小节后的正文。小节 = 标题行到下一个 "## " 之前。"""
    out, skipping = [], False
    for line in text.splitlines():
        if line.strip().startswith("## "):
            skipping = line.strip().startswith(headings)
        if not skipping:
            out.append(line)
    return "\n".join(out)


def _section(text: str, headings: tuple[str, ...]) -> str:
    """返回指定小节的正文(不含标题行);没有该小节返回空串。"""
    out, inside = [], False
    for line in text.splitlines():
        if line.strip().startswith("## "):
            inside = line.strip().startswith(headings)
            continue
        if inside:
            out.append(line)
    return "\n".join(out)


def parse_plan_steps(text: str) -> list[dict]:
    """从 _plan.md 正文里解析出步骤列表。

    认的是编号行（`1.` / `1、` / `1)` 开头）:
        1. [判据: 命令: pytest -q 退出码 0] 动作描述
        1. 命令: pytest -q 退出码 0 —— 动作描述
    两种写法都接受(判据前缀在行内任意位置即可)。

    ============ 为什么不再要求 "## 步骤" 段(2026-11-25) ============
    实测(logs/conversation_20261125_083723.json #58):模型写的计划是
        ## 目标 … ## 输入事实 - xxx
    只有事实、没有"## 步骤"标题 —— 旧实现直接返回空,整份计划被当成"没写"。
    计划是模型写的,段标题千奇百怪,不该由格式杀掉内容。

    做法:切掉「前提/输入事实」与「完成情况」段(那里的编号不是待办步骤),
    再全文扫编号行。比"优先 ## 步骤 段 + 兜底拼接"少一层分支 ——
    那种写法我哨兵值踩过两次坑。
    """
    return _steps_from(_without_section(text, PREMISE_HEADINGS + DONE_HEADINGS))


# 完成标记:模型做完一步后会把它改写成勾选状态。
# ============ 为什么必须区分(2026-11-26 实测) ============
# logs/conversation_20261126_110508.json #887/#890 —— 模型在计划文件末尾追加了
# 一个独立的「## 完成情况」段:
#     1. ✅ 生成器 gen_web2.py（复用 web/style.css.html + app.js.html）
#     2. ✅ 样板第15次课：38 卡片 = 正文 33 + 开场 1 + 收尾 4
# 旧的全文扫描把这段当成了待办步骤 → 5 步变 11 步,6 条被报"未声明判据" —— **误报**。
# 那 6 条不是漏写判据的步骤,是完成记录。
DONE_MARKERS = ("✅", "☑", "[x]", "[X]", "~~", "✔")

# 「完成情况」这类段整体是完成记录,不参与步骤解析。与 PREMISE_HEADINGS 同理。
DONE_HEADINGS = ("## 完成情况", "## 完成", "## 已完成", "## 进度")


def _is_done(line: str) -> bool:
    """该行是完成标记(做完的步骤),不是待办步骤。"""
    body = re.sub(r"^\d+[.、)]\s*", "", line.strip())
    return body.startswith(DONE_MARKERS)


def _steps_from(body: str) -> list[dict]:
    out = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line or not re.match(r"^\d+[.、)]", line):
            continue
        if _is_done(line):
            continue        # 完成记录不算步骤(否则回显把"已完成"报成"缺判据")
        shown = re.sub(r"^\[\s*判据\s*[:：]\s*(.*?)\s*\]\s*", r"\1 —— ",
                       re.sub(r"^\d+[.、)]\s*", "", line))
        out.append({"text": shown.strip(), "kind": criterion_kind(line)})
    return out


def parse_plan_done(text: str) -> list[str]:
    """解析计划里被标记完成的条目(✅ / [x] / ✔ …),含独立「## 完成情况」段。

    单独拿出来只为回显里如实报一句"已完成 N 项" —— 不参与判据统计。
    """
    seen, out = set(), []
    for src in (_section(text, DONE_HEADINGS),
                _without_section(text, PREMISE_HEADINGS + DONE_HEADINGS)):
        for raw in src.splitlines():
            line = raw.strip()
            if not line or not re.match(r"^\d+[.、)]", line) or not _is_done(line):
                continue
            task = re.sub(r"^\d+[.、)]\s*", "", line)
            task = task.lstrip("".join(DONE_MARKERS) + " ").strip()
            if task and task not in seen:      # 两处来源可能重复,去重
                seen.add(task)
                out.append(task)
    return out


def parse_plan_premises(text: str) -> list[str]:
    """解析前提段列出的事实条目(旧「## 前提」+ 新「## 读到的 / ## 推断」)。

    ============ 为什么要有这一段(2026-11-25 实测) ============
    同一批日志里三次返工都不是"不会做",而是**前提错了**:
      - 把 15–32 全按 2 课时写,实际奇数节次是 4 课时 → 返工 7 份
      - check_pages.py 只查空白页,却用它判定"18 份全部通过" → 误判
      - 没核对上游授课计划就开始批量生成
    模型自己写过一段「## 输入事实」,把课时数、跳过的周次列了出来 ——
    这恰恰是最该前置的东西。判据管"做得对不对",前提管"做的前提对不对"。

    ============ 读到的 / 推断 分开返回(2026-12-02) ============
    2026-12-02 把「## 前提」拆成「## 读到的」和「## 推断」两段:
    实测事故里模型把"模板里没有教学反思栏"(只看了前几段)当成事实,
    基于它做了 45 轮改造。分开之后,回显能把**推断**单独摆出来,
    让用户一眼看到"这条没核实"。

    旧的「## 前提」段仍兼容 —— 那里的条目一律算推断(分不清就当没核实)。
    """
    out = []
    for ln in _section(text, READ_HEADINGS).splitlines():
        s = re.sub(r"^[-*]\s*", "", ln.strip())
        if s:
            out.append(f"[读到] {s}")
    for ln in _section(text, INFER_HEADINGS).splitlines():
        s = re.sub(r"^[-*]\s*", "", ln.strip())
        if s:
            out.append(f"[推断] {s}")
    for ln in _section(text, LEGACY_PREMISE_HEADINGS).splitlines():
        s = re.sub(r"^[-*]\s*", "", ln.strip())
        if s:
            out.append(f"[推断] {s}")
    return out


def parse_plan_inferences(text: str) -> list[str]:
    """只取「推断」类条目 —— mode B 停下来时要摆给用户看的就是这些。"""
    return [p[len("[推断] "):] for p in parse_plan_premises(text)
            if p.startswith("[推断] ")]


def plan_gate_pending(session_id: str | None) -> list[str] | None:
    """开工前检查:该不该把「推断」摆给用户看。

    返回待确认的推断条目;没有推断(或没有计划)返回 None。

    ============ 为什么在这里判,不在收尾判(2026-12-02) ============
    时机很重要。学术数据(arXiv 2605.07937)显示:goal 类信息的有效窗口是
    执行进度 10% 以内,过半程再给反而低于"完全不给"(pass@3 0.39 vs 基线 0.40)。
    实测事故里模型在第 21 次调用就开始改代码了 —— 那时候再问已经晚了。

    所以检查点放在**模型刚写完计划的第一个工具间隙**,不是收尾。
    """
    path = plan_path(session_id)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    inf = parse_plan_inferences(text)
    return inf or None


def _digest(text) -> str:
    """把一段输出压成一行摘要。

    ============ 兼容 _multimodal 返回值(2026-11-10) ============
    工具可能返回 dict(带图片)。这里如果直接 .split() 会抛
    AttributeError —— 实测就是这样撞上的。

    图片只记一句"图片 N 块",不把 base64 灌进本轮观察记录
    (否则每轮 5KB 的 base64 会把上下文撑爆)。
    """
    if isinstance(text, dict):
        if text.get("_multimodal"):
            n = len(text.get("content") or [])
            return f"[图片 {n} 块]"
        text = text.get("text_summary") or str(text)
    if not isinstance(text, str):
        text = str(text or "")
    flat = " ".join(text.split())
    return flat[:MAX_DIGEST] + ("…" if len(flat) > MAX_DIGEST else "")


@dataclass
class RunRecord:
    """一次工具执行留下的记录(只记事实,不判成败)。

    ============ 批次字段(2026-12-13) ============
    阶段二:模型一次可能声明多个 tool_call,情况说明里要能看出"这一批共几个、
    这是第几个",否则它只知道"跑了哪些",不知道还有几个没跑。

        [1/3] 已执行
        [2/3] 被打断
        [3/3] 未开始

    batch_index / batch_total 为 None 时(老调用方没传)渲染不带 N/M,
    行为与加字段之前完全一致。
    """

    tool: str
    summary: str          # 命令 / 路径等"做了什么"
    outcome: str          # 结果摘要(原始输出的一行)
    report: str | None = None   # 结构化回报(如终端的退出码行、写入成功标记)
    batch_index: int | None = None   # 本批次里的序号(1-based)
    batch_total: int | None = None   # 本批次总数

    def _batch_tag(self) -> str:
        """渲染 [i/N] 前缀;任一字段缺失就返回空串(兼容老路径)。"""
        if not self.batch_index or not self.batch_total:
            return ""
        return f"[{self.batch_index}/{self.batch_total}] "

    def render(self) -> str:
        line = f"- {self._batch_tag()}{self.tool}: {self.summary}"
        if self.outcome:
            line += f"\n    → {self.outcome}"
        if self.report:
            line += f"\n    ({self.report})"
        return line


@dataclass
class TurnContext:
    """本轮运行情况的观察记录器。

    只累积事实,不做任何判定。**没有 max_attempts,没有驳回,没有豁免名单。**
    """

    changed: list[str] = field(default_factory=list)   # 本轮改动的文件
    runs: list[RunRecord] = field(default_factory=list)
    enabled: bool = True
    # 计划文件按会话隔离(见 plan_path)。由 DummyAgent 在会话建好后绑定。
    session_id: str | None = None
    _branch_check: str = field(default="", init=False, repr=False)
    _previous_plan: tuple | None = field(default=None, init=False, repr=False)

    def _plan_stamp(self):
        try:
            stat = os.stat(plan_path(self.session_id))
            return stat.st_mtime_ns, stat.st_size, stat.st_ino
        except OSError:
            return None

    @classmethod
    def from_env(cls) -> "TurnContext":
        """DUMMY_TURN_CONTEXT=0 可关掉(默认开)。"""
        import os
        enabled = os.environ.get("DUMMY_TURN_CONTEXT", "1").strip().lower() \
            not in {"0", "false", "no", "off", ""}
        return cls(enabled=enabled)

    def reset_for_turn(self) -> None:
        """每轮开头清零(本轮的观察只属于本轮)。"""
        self._previous_plan = self._plan_stamp()
        self._branch_check = ""
        self.changed = []
        self.runs = []

    # ---------------------- 记录事实 ----------------------
    def note_tool_result(self, tool_name: str,
                         args: dict[str, Any] | None,
                         result: str | None,
                         batch_index: int | None = None,
                         batch_total: int | None = None) -> None:
        """记一次工具执行:做了什么 + 结果长什么样。

        **刻意不做"成功/失败"判定**——把原始结果摘要摆出来,
        由模型自己读。退出码、错误文本都在 outcome 里,模型看得见。

        batch_index / batch_total:本次调用在**这一批 tool_calls** 里的
        序号与总数(阶段二)。调用方不传时渲染不带 N/M,行为不变。
        """
        args = args or {}
        if tool_name == "plan":
            self._add(tool_name, str(args.get("action", "")), _digest(result), batch_index, batch_total)
            return
        if tool_name in ("write_file", "edit_file"):
            path = args.get("path")
            # 失败和拒绝仍进执行记录，但不能列为成功变更。
            if path and str(result).startswith(("写入成功", "修改成功", "追加成功",
                                               "修改行成功", "已写入计划")):
                self.changed.append(str(path))
            verb = "修改" if tool_name == "edit_file" or args.get("mode") == "replace" else "写入"
            what = f"{verb} {path}" if path else verb
            self._add(tool_name, what, _digest(result),
                      batch_index, batch_total)
            return

        if tool_name == "terminal":
            command = str(args.get("command", ""))
            # 分支查询常发生在开工时，收尾的最近 12 次执行已看不到它。
            # 只回显本轮实际查询的短结果，不自行执行命令或推测基线。
            if (re.search(r"\bgit\s+branch\s+--show-current\b", command)
                    and isinstance(result, str)):
                self._branch_check = f"{command[:400]}\n{result[:480]}"
            self._add(tool_name, command[:120],
                      _digest(result), batch_index, batch_total)
            return

        if tool_name == "read_file":
            self._add(tool_name, str(args.get("path", ""))[:120],
                      _digest(result), batch_index, batch_total)
            return

        self._add(tool_name, str(args)[:80], _digest(result),
                  batch_index, batch_total)

    def note_interrupted(self, tool_name: str, summary: str, result: str,
                         batch_index: int, batch_total: int) -> None:
        """已启动或阶段未知。不能记作未执行或推定文件已修改。"""
        self._add(tool_name, summary, _digest(result), batch_index, batch_total)

    def note_unexecuted(self, tool_name: str, summary: str,
                        batch_index: int | None = None,
                        batch_total: int | None = None,
                        interrupted: bool = False) -> None:
        """记一次**没有执行**的调用(用户打断时还没轮到它)。

        ============ 为什么单独一个方法(2026-12-13 阶段二) ============
        方案 §8 要的情况说明是三种状态并列:

            [1/3] terminal: ls -la     → 已执行
            [2/3] terminal: find ...   → 被打断(可能已部分执行)
            [3/3] read_file: main.py   → 未开始

        而 note_tool_result() 只在工具**真的跑完**之后调用 ——
        被打断和未开始的调用根本不进 runs,渲染出来就只有 [1/3]，
        模型还是不知道另外两个去哪了。

        interrupted 区分两种"没执行":
            False —— 排在后面,压根没轮到(未开始)
            True  —— 轮到了,在派发检查或执行前确认时被打断
        两者的共同点:**都没有产生副作用**(确认阶段还没有执行)。
        """
        if not self.enabled:
            return
        outcome = ("被打断(执行前检查或确认期间,未开始执行)"
                   if interrupted
                   else "未开始(用户在此前请求了中断)")
        self._add(tool_name, summary, outcome, batch_index, batch_total)

    def _add(self, tool: str, summary: str, outcome: str,
             batch_index: int | None = None,
             batch_total: int | None = None) -> None:
        if not self.enabled:
            return
        self.runs.append(RunRecord(
            tool=tool, summary=summary, outcome=outcome,
            batch_index=batch_index, batch_total=batch_total))
        if len(self.runs) > MAX_RUNS:
            del self.runs[0]

    # ---------------------- 计划与判据(Phase 4 Step 1) ----------------------
    def plan_gate_pending(self) -> list[str] | None:
        """本会话计划里待确认的「推断」条目;没有则 None。见模块级同名函数。"""
        return plan_gate_pending(self.session_id)

    def plan_state(self) -> dict | None:
        """读模型开工时写的计划,结构化返回;没写计划返回 None。

        计划文件在 garage/_plan.md(模型产物区,不进仓库)。格式见
        docs/07-phase4-proactive/phase4-step1-plan-criteria-design.md §3.2。

        ============ 边界(实现时必须遵守) ============
        只做**结构解析**:数出几步、每步的判据以什么前缀声明。
        **不判断**判据内容对不对、不执行命令、不比对阈值 —— 那是语义判断,归模型。
        (判据内容校验会踩 verify_stop 的坑,见
         docs/91-experiences/verification-gate-rollback-star.md)

        ============ 只读本会话的计划(2026-12-01 修) ============
        计划文件名带 session 后缀,新会话读不到别的会话留下的计划。
        没有 session_id(极早期构造路径)时退回旧共享名,保持兼容。
        """
        # 文件可以跨轮保留，未修改的旧计划不再触发本轮确认和收尾。
        if self._previous_plan is not None and self._plan_stamp() == self._previous_plan:
            return None
        path = plan_path(self.session_id)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            return None
        steps = parse_plan_steps(text)
        premises = parse_plan_premises(text)
        done = parse_plan_done(text)
        if not steps and not premises and not done:
            return None
        return {"steps": steps, "premises": premises, "done": done,
                "path": path, "filename": plan_filename(self.session_id)}

    def build_plan_context(self) -> str | None:
        """把"计划的步骤与判据"摆回模型眼前;没计划返回 None。

        这是**收尾回显**:模型说"我做完了"时附上,让它交活前自查。
        只列事实(每步声明了什么判据),**不写"你偏离了""你应该"** ——
        模型看到"判据: 未声明"会自己判断要不要补。
        """
        state = self.plan_state()
        if not state:
            return None
        lines = ["[计划对照]", "以下是开工时的记录。若与后续工具结果冲突，以新证据为准。"]
        lines.append(f"你开工时写的计划({state.get('filename') or PLAN_FILE_LEGACY}):")
        if state.get("premises"):
            read = [p for p in state["premises"] if p.startswith("[读到]")]
            infer = [p for p in state["premises"] if p.startswith("[推断]")]
            if read:
                lines.append("  读到的(有出处的):")
                for p in read:
                    lines.append(f"    - {p[len('[读到] '):]}")
            if infer:
                # 推断单独起一段并加提示 —— 事故里正是这些没被核实的东西
                # 被当成事实,一路做到交付物。
                lines.append("  推断(没核实,错了会连带返工):")
                for p in infer:
                    lines.append(f"    - {p[len('[推断] '):]}")
        if state["steps"]:
            lines.append("  步骤:")
            for i, s in enumerate(state["steps"], 1):
                lines.append(f"  {i}. {s['text']}")
                lines.append(f"     判据: {CRITERION_LABEL[s['kind']]}")
            undeclared = sum(1 for s in state["steps"] if s["kind"] == "none")
            if undeclared:
                lines.append(
                    f"  其中 {undeclared} 步没有声明判据(上面标「未声明」的那几步)。")
        else:
            lines.append("  步骤: (计划里没有列出编号步骤)")
        if self._branch_check:
            lines.append("  本轮 Git 分支查询（工具原始数据，可能截断）")
            lines.append(self._branch_check)
        if state.get("done"):
            lines.append(f"  你自己标记完成的 {len(state['done'])} 项:")
            for d in state["done"][:8]:
                lines.append(f"    ✅ {d}")
            if len(state["done"]) > 8:
                lines.append(f"    …另有 {len(state['done']) - 8} 项")
        lines.append(
            "对照上面的计划核对:前提现在还成立吗、哪几步做完了、"
            "哪几步的判据真的核对过。**这个对照只陈述事实,怎么处置由你判断。**")
        return "\n".join(lines)

    # ---------------------- 产出情况说明 ----------------------
    def build_stop_context(self) -> str | None:
        """模型想收尾时,给一份**本轮情况说明**(陈述,非判决)。

        返回 None 的情况:本轮什么都没做(不值得打扰)。
        只要有过改动或执行,就把情况如实摆出来——**说过什么由模型判断**。
        """
        if not self.enabled or (not self.changed and not self.runs):
            return None

        lines: list[str] = ["[本轮运行情况]"]

        if self.changed:
            lines.append("本轮改动/新建的文件:")
            for p in dict.fromkeys(self.changed):
                lines.append(f"- {p}")

        if self._branch_check:
            lines.append("分支核查：分别说明远端引用、已提交版本、未提交改动和实际受测对象。"
                         "逐段核对报告与下列观测是否一致，未实测的结论注明推断。")
            lines.append(self._branch_check)
        if self.runs:
            lines.append("本轮执行记录(按时间顺序,最近 %d 条):" % MAX_RUNS)
            for r in self.runs:
                lines.append(r.render())

        lines.append(
            "对照上面的记录核对你刚才的说法,不一致就改述;"
            "没做/没验的直说,别写成已完成(需要补验现在还来得及)。"
            "**这一步是给你自己确认用的,结论不必写给用户看。**")
        lines.append(
            "然后另起一段,用「## 结论」开头,给用户一段**能独立看懂**的答复。"
            "假设用户只读这一段:"
            "① 结论本身——事实、数字、名单,一条都别省;"
            "② 怎么用;③ 哪些没验证、需要用户确认。"
            "**过程不用重写**(查了哪些资料、改了几次都省掉),"
            "但结论**照样要写全**,不要只留「见上」。"
            "**不要写「没有需要更改的」「与记录相符」这类自查结果** ——"
            "那是上一步的事,不属于结论。"
        )
        return "\n".join(lines)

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
PLAN_FILE = "_plan.md"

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


def parse_plan_steps(text: str) -> list[dict]:
    """从 _plan.md 正文里解析出步骤列表。

    认的是"## 步骤"段下的编号行:
        1. [判据: 命令: pytest -q 退出码 0] 动作描述
        1. 命令: pytest -q 退出码 0 —— 动作描述
    两种写法都接受(判据前缀在行内任意位置即可)。

    容错:没有"## 步骤"段 → 退化成"全文找编号行";
    完全没有编号行 → 返回空列表(调用方据此认为"没写计划")。
    """
    lines = text.splitlines()
    # 定位「## 步骤」段;找不到就全文扫
    start, end = 0, len(lines)
    for i, line in enumerate(lines):
        if line.strip().startswith("## 步骤"):
            start = i + 1
            for j in range(start, len(lines)):
                if lines[j].strip().startswith("## "):
                    end = j
                    break
            break
    steps = []
    for raw in lines[start:end]:
        line = raw.strip()
        if not line or not re.match(r"^\d+[.、)]", line):
            continue
        text = re.sub(r"^\d+[.、)]\s*", "", line)
        # 去掉 [判据: ...] 方括号,只留判据内容本身用于展示
        shown = re.sub(r"^\[\s*判据\s*[:：]\s*(.*?)\s*\]\s*", r"\1 —— ", text)
        steps.append({"text": shown.strip(), "kind": criterion_kind(line)})
    return steps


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
    """一次工具执行留下的记录(只记事实,不判成败)。"""

    tool: str
    summary: str          # 命令 / 路径等"做了什么"
    outcome: str          # 结果摘要(原始输出的一行)
    report: str | None = None   # 结构化回报(如终端的退出码行、写入成功标记)

    def render(self) -> str:
        line = f"- {self.tool}: {self.summary}"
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

    @classmethod
    def from_env(cls) -> "TurnContext":
        """DUMMY_TURN_CONTEXT=0 可关掉(默认开)。"""
        import os
        enabled = os.environ.get("DUMMY_TURN_CONTEXT", "1").strip().lower() \
            not in {"0", "false", "no", "off", ""}
        return cls(enabled=enabled)

    def reset_for_turn(self) -> None:
        """每轮开头清零(本轮的观察只属于本轮)。"""
        self.changed = []
        self.runs = []

    # ---------------------- 记录事实 ----------------------
    def note_tool_result(self, tool_name: str,
                         args: dict[str, Any] | None,
                         result: str | None) -> None:
        """记一次工具执行:做了什么 + 结果长什么样。

        **刻意不做"成功/失败"判定**——把原始结果摘要摆出来,
        由模型自己读。退出码、错误文本都在 outcome 里,模型看得见。
        """
        args = args or {}
        if tool_name == "write_file":
            path = args.get("path")
            if path:
                self.changed.append(str(path))
            what = f"写入 {path}" if path else "写入"
            self._add(tool_name, what, _digest(result))
            return

        if tool_name == "terminal":
            self._add(tool_name, str(args.get("command", ""))[:120],
                      _digest(result))
            return

        if tool_name == "read_file":
            self._add(tool_name, str(args.get("path", ""))[:120],
                      _digest(result))
            return

        self._add(tool_name, str(args)[:80], _digest(result))

    def _add(self, tool: str, summary: str, outcome: str) -> None:
        if not self.enabled:
            return
        self.runs.append(RunRecord(tool=tool, summary=summary, outcome=outcome))
        if len(self.runs) > MAX_RUNS:
            del self.runs[0]

    # ---------------------- 计划与判据(Phase 4 Step 1) ----------------------
    def plan_state(self) -> dict | None:
        """读模型开工时写的计划,结构化返回;没写计划返回 None。

        计划文件在 garage/_plan.md(模型产物区,不进仓库)。格式见
        docs/07-phase4-proactive/phase4-step1-plan-criteria-design.md §3.2。

        ============ 边界(实现时必须遵守) ============
        只做**结构解析**:数出几步、每步的判据以什么前缀声明。
        **不判断**判据内容对不对、不执行命令、不比对阈值 —— 那是语义判断,归模型。
        (判据内容校验会踩 verify_stop 的坑,见
         docs/91-experiences/verification-gate-rollback-star.md)
        """
        path = os.path.join(workspace.ensure(), PLAN_FILE)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            return None
        steps = parse_plan_steps(text)
        if not steps:
            return None
        return {"steps": steps, "path": path}

    def build_plan_context(self) -> str | None:
        """把"计划的步骤与判据"摆回模型眼前;没计划返回 None。

        这是**收尾回显**:模型说"我做完了"时附上,让它交活前自查。
        只列事实(每步声明了什么判据),**不写"你偏离了""你应该"** ——
        模型看到"判据: 未声明"会自己判断要不要补。
        """
        state = self.plan_state()
        if not state:
            return None
        lines = ["[计划对照]"]
        lines.append(f"你开工时写的计划({PLAN_FILE}):")
        for i, s in enumerate(state["steps"], 1):
            lines.append(f"  {i}. {s['text']}")
            lines.append(f"     判据: {CRITERION_LABEL[s['kind']]}")
        undeclared = sum(1 for s in state["steps"] if s["kind"] == "none")
        if undeclared:
            lines.append(
                f"  其中 {undeclared} 步没有声明判据(上面标「未声明」的那几步)。")
        lines.append(
            "对照上面的计划核对:哪几步做完了、哪几步的判据真的核对过。"
            "**这个对照只陈述事实,怎么处置由你判断。**")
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

        if self.runs:
            lines.append("本轮执行记录(按时间顺序,最近 %d 条):" % MAX_RUNS)
            for r in self.runs:
                lines.append(r.render())

        lines.append(
            "对照上面的记录核对你刚才的说法,不一致就改述;"
            "没做/没验的直说,别写成已完成(需要补验现在还来得及)。"
            "**核对的结论用一句话带过就行,不必逐条复述。**"
        )
        lines.append(
            "然后另起一段,用「## 结论」开头,给用户一个最终答复。"
            "**只写用户需要知道的,不要重复你上面已经说过的内容**:"
            "做完了什么(一句话)、怎么用、哪些没验证需要用户确认。"
            "如果你刚才的回答已经说清楚且没有需要更正的地方,"
            "这一段就写短一点,只保留结论和待确认项即可。"
        )
        return "\n".join(lines)

"""Select evidence for the active request. Never dispatch tools or infer external effects."""
from dataclasses import dataclass
import json
import re


@dataclass(frozen=True)
class ContextNeeds:
    activity: bool = False
    memory: bool = True
    lessons: bool = True
    history: bool = True
    temporary: bool = False


def needs(query: str) -> ContextNeeds:
    """Conservative defaults for ambiguous requests. Sources can be combined."""
    text = query.strip().lower()
    past = re.search(r"上次|之前|以前|记得|一贯|习惯|通常|偏好|照旧|按我|历史|上个月|last session|remember", text)
    recent = re.search(r"刚才|刚刚|这轮|这一轮|本轮|这次|这版|这一版|目前进度|做到哪|刚做|恢复后|just now", text)
    action = re.search(r"改动|修改|写入|删除|生成|发出|发送|验证|核实|测试|验过|提交|执行|动过|运行|交付|完成|做了|为什么|changed|tested|sent", text)
    followup = bool(recent or (action and re.search(r"你|有没有|是否|了吗|过吗|did you", text)))
    if re.search(r"对比的是|用的是|基于哪个|which version", text):
        followup = True
    # 有明确历史范围时允许查询长期记录。例如“上次你测试过哪个版本”。
    if past and not recent:
        followup = False
    temporary = bool(re.search(r"这次|本次|仅限|临时|只在这|今天先|本轮|这轮", text))
    general = re.fullmatch(r"(你好|您好|谢谢|hi|hello|thanks)[！!。 ]*", text) or (
        re.match(r"解释(一下)?|科普|什么是|请解释|what is |explain ", text)
        and not re.search(r"我|你|项目|这里|当前|这个|这份|上述", text))
    if followup or general:
        return ContextNeeds(followup, bool(past), False, False, temporary)
    return ContextNeeds(temporary=temporary)


def _legacy_file_observation(message, calls):
    """旧格式只采用同批配对的明确写入回执，不猜作者、运行段或首次创建。"""
    call_id = message.get("tool_call_id")
    fn = calls.get(call_id) or {}
    tool = fn.get("name")
    text = message.get("content")
    if tool not in ("write_file", "edit_file") or not isinstance(text, str):
        return None
    try:
        args = json.loads(fn["arguments"])
    except (ValueError, TypeError, KeyError):
        return None
    path = args.get("path") if isinstance(args, dict) else None
    if not isinstance(path, str) or not path:
        return None
    for op in ("写入", "修改", "追加", "修改行"):
        if text.startswith(f"{op}成功: {path} ("):
            return dict(run=None, turn="未知", attempt=str(call_id), tool=tool,
                        target=path, effect=f"旧回执：{op}成功，创建归属未知")
    return None


def describe_activity(history, run, limit=1300):
    """Use only structured observations still present in this session snapshot."""
    rows = []
    missing = 0
    latest = {}
    versions = {}
    changed_inputs = set()
    calls = {}
    for message in history:
        if message.get("role") != "tool":
            calls = {c["id"]: c.get("function") for c in message.get("tool_calls") or []
                     if isinstance(c, dict) and c.get("id")}
            continue
        obs = (message.get("_meta") or {}).get("observation")
        if not obs:
            obs = _legacy_file_observation(message, calls)
        if not obs:
            missing += 1
            continue
        rows.append(obs)
        if obs.get("version"):
            path = obs["target"]
            if path in versions and obs["version"] != versions[path]:
                changed_inputs.add(path)
            versions[path] = obs["version"]
        if obs.get("effect") in ("创建", "改写"):
            latest[obs["target"]] = obs["attempt"]

    lines = ["仅覆盖保留的工具回执。命令返回不证明外部效果，未记录不等于未发生。",
             "旧版本的验证不能沿用到后来改写的版本。输入和条件同时变化时不能断言单一原因。"]
    if missing:
        lines.append(f"另有 {missing} 条工具消息缺少结构化回执，不能据此认定未执行。")
    if changed_inputs:
        lines.append(f"同一路径的读取内容发生变化，共 {len(changed_inputs)} 项。旧结果需要按输入版本复核。")
    if not rows:
        lines.append("当前没有可定位的结构化回执，请说明缺口。")
    selected = []
    remaining = limit - sum(map(len, lines)) - 2
    for row in reversed(rows):
        scope = "本次运行" if row["run"] == run else "恢复前"
        if row["run"] is None:
            scope = "运行段未知"
        target = row.get("target")
        label = row["effect"]
        if row.get("verification"):
            label += "，" + row["verification"]
        if row.get("version"):
            label += " 版本 " + row["version"][:10]
            if row["version"] != versions[target]:
                label += "（后续读取内容不同）"
        if target in latest and latest[target] != row["attempt"] and row.get("effect") in ("创建", "改写"):
            label += "（此后已改写）"
        display = json.dumps(target, ensure_ascii=False) if target else ""
        if len(display) > 260:
            display = display[:100] + "…" + display[-150:]
        tool = json.dumps(row["tool"], ensure_ascii=False)
        line = f"{scope} 轮{row['turn'][:8]} {tool} {display} {label} [{row['attempt'][:10]}]"
        if len(line) + 1 > remaining:
            lines.append("仅列最近部分记录。")
            break
        selected.append(line)
        remaining -= len(line) + 1
    return "\n".join(lines + selected[::-1])

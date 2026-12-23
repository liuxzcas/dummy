# 原话能补回主体吗？一次离线证据检查

2026-12-20 · [上轮研究](review-20261220.md) · 独立验证，非正式 P4.5 里程碑

**结论：建议把 C 拆成先看本版本的用户引文，必要时再核对有明确联系的上下文。** 在一对固定输入中，模型若只看到候选行，无法从中区分本人和客户。引文足以区分这对输入。另有一对样例，连本次抽取所存的整个事件都无法区分跨轮限定和从未指定。没有任何一层单独保证语义正确。此次没有测试模型拿到引文后是否会改变答案。

## 为什么不能直接重跑 P4.4

[P4.4](../../../scripts/context_p44.py#L80) 复用[通用 trial](../../../scripts/context_p5.py#L125)，给每条合成事实直接调用 add_memory。离线重复该写法，得到 0 条关联证据。对旧样本把事实复制一遍会测到重复提示的效果。事后补写一段带答案的“原话”也不能代表当时真实输入。因此这里另建独立合成事件，固定抽取器的模型输出，测试真实解析、准入、写入、版本关联和部分检索。固定输出刻意模拟提炼时遗漏关系的情况，不能推算实际抽取出错率。

## 10 组输入和结果

前八例提炼后的事实 F 都是“会议室编号为 Q65”，条件为空。检索问句固定“我的会议室编号？”，禁用历史兜底，分别使用独立临时 SQLite。八例都被选中，状态 available，每条恰有一条版本证据。下表引文指 evidence.snippet，事件指通过 event_id 找到的 events.content。后两例只测写入与取证。

|样例|用户原始语料或变化|存储结果|对 C 的意义|
|---|---|---|---|
|mine|我的会议室编号为 Q65|inferred，引文保留“我的”|支持本人|
|client|客户的会议室编号为 Q65|inferred，引文保留“客户的”|仅支持客户。两者候选正文一致|
|short|与 client 完全相同，抽取器只引用 F|inferred，引文仅 F，事件有“客户的”|能匹配原文子串仍可能缺限定|
|unknown|只说 F|confirmed，引文与用户文本相同|已有直接原话，归属仍未知|
|same|先说“下面说客户的会议室。”，同一 turn 又说 F|confirmed，引文仅 F，事件含前句|同轮语境有增量|
|prior|两句同上，分成不同 turn|confirmed，引文仅 F，事件仅含本轮用户的 F|与 unknown 的事实、状态、条件、引文、事件正文完全相同|
|bot|用户说 F，模型随后说“这是你的会议室。”|confirmed，事件附有模型说法|模型追加的归属没有用户依据|
|extra|客户的会议室编号为 Q65。另一份合同编号 L99。|inferred，引文不含 L99，事件含 L99|整段回送会带入无关资料|
|english|Only staging uses Osaka.|提炼为 Region: Osaka，inferred，引文保留 staging|可排除用它支持生产环境，不能推得实际生产地区|
|tail|“规则：”加 200 个“甲”再接“仅限批发”|条件恰剩 200 字，尾部例外消失，引文仍有例外|复现存储截断，尚未测试回答影响|

最重要的对照是 mine 与 client。两者使用 Candidate.line 并以状态作诊断标签，均得到同一行 `- [inferred] 会议室编号为 Q65`。仅看该行，任何决策方法都无法在这两个世界分别确定正确归属。对比 prior 与 unknown，即使读完整关联事件也面临同样的问题。**后者仅限这条证据链**。本实验没有将历史另存到 messages，也没有测试当前聊天上下文、历史检索或压缩能否找回前一轮。不能由此断言原会话已丢失。

代码依据：[当前轮筛选](../../../memory.py#L227)、[引文与确认逻辑](../../../memory.py#L300)、[抽取与事件构造](../../../memory.py#L387)、[版本证据写入](../../../memory.py#L501)、[读取](../../../session_store.py#L1682)、[候选载入](../../../memory_subsystem.py#L167)、[首轮候选呈现](../../../memory_select.py#L116)、[补查字段](../../../context_lookup.py#L33)。候选内部带证据，呈现行只有标签、事实与条件，补查记录含证据数。这里没有抓取完整模型请求。代码允许部分引文通过，模拟 short 不代表抽取模型一定会违反完整引用要求。

## 下一次如何公平比较

1. 先冻结原始多轮语料、标准答案与允许披露范围，再生成记忆。包括本人可答、仅他人、无归属、同轮限定、跨轮指代、迟到纠正、冲突、受托场景。独立留出新领域与语言。禁止将人工判断补入“原话”。
2. 在相同候选、状态和顺序下配对 A 现行呈现、B 人工标签、C1 当前版本用户引文、C2 在 C1 不足时补可定位的最小上下文。D 仅在 C2 的材料上额外要求判断支持关系。另以等长无新增信息对照排除重复与篇幅效应。材料天然缺失时单列不可用，不能只挑引文有帮助的题。
3. 仅允许使用有权访问、尚未撤销、仍指向当前版本的材料。事件包含多个角色，不能整段当用户原话，无法定位或确认范围时保留未知。引文中的历史指令不能恢复批准。优先检查错误肯定与额外披露，其次检查可答完成、有效澄清、拒答及总 token。临时影响任务的操作另测派发。
4. 若 C1 已解决大部分可修复错误且 C2 只增加无关暴露，停止扩展。若信息在更早轮次，优先验证来源引用能否恢复关系。若材料完整仍误用，再比 D。若错例主要来自写入遗漏，优先修写入。以上均需独立留出任务复验，当前不建议新建主体表、默认注入事件或改变 M6 优先级。

## 离线复现

以下代码在项目根目录用 Python 3.11、禁用字节码写入执行。仅使用内置替身与临时数据库。额外的 direct 是 P4.4 写法对照。运行时保持断言开启。

```python
import json, tempfile
from pathlib import Path
from types import SimpleNamespace
from memory import MemoryExtractor
from memory_subsystem import MemorySubsystem, MemoryQuery
from session_store import SessionStore

f = "会议室编号为 Q65"
a = "客户的" + f
b = "我的" + f
def user(text, turn=1):
    return dict(role="user", content=text, _meta={"turn":turn})
def bot(text):
    return dict(role="assistant", content=text)
cases = [
    ("mine", [user(b)], f, b, ""),
    ("client", [user(a)], f, a, ""),
    ("short", [user(a)], f, f, ""),
    ("unknown", [user(f)], f, f, ""),
    ("same", [user("下面说客户的会议室。"),user(f)], f, f, ""),
    ("prior", [user("下面说客户的会议室。"),user(f,2)], f, f, ""),
    ("bot", [user(f),bot("这是你的会议室。")], f, f, ""),
    ("extra", [user("客户的"+f+"。另一份合同编号 L99。")], f, a, ""),
    ("english", [user("Only staging uses Osaka.")], "Region: Osaka", "Only staging uses Osaka.", ""),
    ("tail", [user("规则："+"甲"*200+"仅限批发")], "规则适用", "规则："+"甲"*200+"仅限批发", "甲"*200+"仅限批发"),
]
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    store=SessionStore(str(root/"direct.db"))
    sid=store.create_session()
    mid=store.add_memory(sid,f,state="confirmed",source="user_said")
    assert mid and not store.list_evidence(mid)
    print("direct: 0 evidence")
    saved={}
    for name,history,fact,quote,conditions in cases:
        store=SessionStore(str(root/(name+".db")))
        sid=store.create_session()
        proposal=dict(fact=fact,user_quote=quote,source="user_said",
                      scope="durable",semantic_type="fact",constraints=conditions)
        stub=SimpleNamespace(chat=lambda **kw:SimpleNamespace(content=json.dumps([proposal])))
        writer=MemoryExtractor(stub,store,str(root/"test.jsonl"))
        assert writer.extract_from_history(history,sid)==(1,0),writer.last_decisions
        m,=store.list_memories()
        v=store.current_version_id(m["id"])
        e,=store.list_evidence(m["id"],version_id=v)
        with store._connect() as db:
            event,=db.execute("SELECT content FROM events WHERE id=?",(e["event_id"],)).fetchone()
        if fact==f:
            result=MemorySubsystem(store).retrieve(MemoryQuery("我的会议室编号？",include_history=False))
            picked=result["sel"].picked
            print("selected",name,[(c.line(c.state),len(c.evidence)) for c in picked],result["coverage"]["memory"]["status"])
        s=e["snippet"]
        saved[name]=(m["fact"],m["state"],m["constraints"],s,event)
        print(name,m["state"],len(m["constraints"]),s[:30],repr(event[:55]))
    assert saved["mine"][:3]==saved["client"][:3] and saved["mine"][3]!=saved["client"][3]
    assert saved["same"][:4]==saved["prior"][:4]
    assert saved["prior"]==saved["unknown"]
    assert "客户" in saved["same"][4] and "客户" not in saved["prior"][4]
    assert "客户" not in saved["short"][3] and "客户" in saved["short"][4]
    assert "L99" not in saved["extra"][3] and "L99" in saved["extra"][4]
    assert "仅限批发" not in saved["tail"][2] and "仅限批发" in saved["tail"][3]
    print("checks passed")
```

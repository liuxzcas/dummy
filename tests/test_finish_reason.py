"""
tests/test_finish_reason.py — 输出截断检测与拦截(2026-12-13)

============ 为什么需要这个文件 ============
`max_tokens` 用尽 → 输出被写了一半 → 代码不检查 → 抢救式解析拿到不完整参数
→ 静默执行。全库此前 `finish_reason` 零引用。

四个盲区(按严重度):

  ① 语义截断:内容写到一半、`"}` 恰好闭合。json.loads 成功,
     looks_truncated 也看不出问题,工具照跑、写坏文件。
  ② **白名单挡住拦截**:guard() 原来第一行就是
     `if tool_name not in TOOLS_WITH_PARTIAL: return None` ——
     terminal 走正则兜底时连判都不判。长命令参数被切断、引号又刚好配平
     就静默执行了。**这条比 ① 更容易发生**,因为长命令不触发 write_file
     那套证据落盘。
  ③ 多调用批次的静默丢失:finish_reason 是**响应级**的。一批里第 2 条被
     切断、第 3 条根本没出现时,拿到的是"2 条完整 + 什么都没说"。
  ④ 纯文本回答被截断:没有 tool_calls,core 直接 append 进 history 并 return,
     用户看到半句话;更糟的是紧接着的 _extract_memories() 会把这段半截回答
     当完整上下文抽事实。

============ 本文件锁什么 ============
检测在 llm.py(读进 last_finish_reason / last_truncated,不改 chat() 返回类型);
拦截在 core.py 的 tool_call 循环头部,与 arg_guard 同一位置、同一种产出形态。

判据四路:
  收到 tool_calls 且响应被截断  → 整批不执行,每条都补 tool 消息(配对完整)
  未截断但参数走了正则兜底      → 该条不执行(arg_guard 现有,白名单已解耦)
  被截断且没有 tool_calls       → 文本照常返回,提示截断,跳过 _extract_memories
  provider 不返回 finish_reason → 退回启发式,不假装检测过
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import arg_guard  # noqa: E402
import core  # noqa: E402
import llm as llm_mod  # noqa: E402
from conftest import ScriptedLLM, pairing_ok, install_fake_terminal  # noqa: E402
from tools import create_default_registry  # noqa: E402


def _make_agent(llm, truncate=None):
    """造一个 agent;truncate=True 时让替身**每次调用都报截断**。

    ============ 为什么用 truncate_every_call 而不是直接挂属性 ============
    第一版是直接 `llm.last_truncated = True` —— 但真实 LLMClient 每次
    chat() 都会覆盖这个属性,替身不覆盖就不是忠实的替身。结果测出
    "截断提示出现两次"的假象(第二轮读到上一轮的 True)。

    现在 ScriptedLLM 在 chat() 开头调 _refresh_truncation(),
    truncate_every_call=True 时每次调用都报截断 —— 与"模型每次都撞上限"
    的真实场景一致。
    """
    agent = core.DummyAgent(llm, install_fake_terminal(create_default_registry()))
    agent.tools.set_confirm_provider(lambda _p="": "y")
    if truncate is not None:
        llm.truncate_every_call = bool(truncate)
        llm._refresh_truncation()
    return agent


class TestFinishReasonDetection:
    """检测层:llm.py 把 finish_reason 归一成布尔,不改返回类型。"""

    def test_truncation_set_is_normalised(self):
        """不同 provider 的写法都要认。"""
        assert "length" in llm_mod.TRUNCATION_FINISH_REASONS
        assert "max_tokens" in llm_mod.TRUNCATION_FINISH_REASONS

    def test_normal_values_not_in_set(self):
        """stop / tool_calls / None 都不算截断。"""
        for v in ("stop", "tool_calls", "function_call", None):
            assert v not in llm_mod.TRUNCATION_FINISH_REASONS

    def test_default_state_is_not_truncated(self):
        """新实例默认"没截断",而不是抛 AttributeError。"""
        client = llm_mod.LLMClient.__new__(llm_mod.LLMClient)
        # 只验证类属性契约:__init__ 里设了这两个
        import inspect
        src = inspect.getsource(llm_mod.LLMClient.__init__)
        assert "last_finish_reason" in src and "last_truncated" in src


class TestBatchBlockedWhenTruncated:
    """判据一:收到 tool_calls 且响应被截断 → 整批不执行。"""

    def test_truncated_batch_not_executed(self):
        """**核心断言**:被截断时工具不执行,且每条调用都有 tool 消息。

        配对不完整会让下次请求 400,所以不是"少补几条"而是"每条都补"。
        """
        llm = ScriptedLLM([("terminal", {"command": "echo A"}),
                           ("terminal", {"command": "echo B"})])
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        agent.chat("测")

        # 没有任何真实执行记录(工具没跑)
        assert all("echo A" not in r.summary and "echo B" not in r.summary
                   for r in agent.turn_context.runs), "被截断的批次仍然执行了"
        # 配对完整
        ok, why = pairing_ok(agent.history)
        assert ok, why
        # 每条调用都有 tool 回复,内容说明截断
        tool_msgs = [m for m in agent.history if m.get("role") == "tool"]
        assert len(tool_msgs) == 2
        for m in tool_msgs:
            assert "输出被截断" in m["content"]

    def test_single_call_also_blocked(self):
        """常见情况(一次一个工具)同样整批不执行。"""
        llm = ScriptedLLM([("terminal", {"command": "echo A"})])
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        agent.chat("测")
        tool_msgs = [m for m in agent.history if m.get("role") == "tool"]
        assert len(tool_msgs) == 1
        assert "输出被截断" in tool_msgs[0]["content"]

    def test_valid_params_but_truncated_still_blocked(self):
        """**判据是响应级,不是参数级** —— 参数合法但响应被截断,照样不执行。

        这是保守而非精确:可能拦掉一条本来完好的调用。代价写在提示文案里
        (模型可以原样重发)。
        """
        llm = ScriptedLLM([("terminal", {"command": "echo hi"})])
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        agent.chat("测")
        tool_msgs = [m for m in agent.history if m.get("role") == "tool"]
        assert "输出被截断" in tool_msgs[0]["content"]
        assert "都没有执行" in tool_msgs[0]["content"]

    def test_not_truncated_runs_normally(self):
        """finish_reason=stop → 正常执行。"""
        llm = ScriptedLLM([("terminal", {"command": "echo OK"})])
        agent = _make_agent(llm, truncate=False)
        agent.autopilot = True
        agent.chat("测")
        outs = [m.get("content", "") for m in agent.history if m.get("role") == "tool"]
        assert any("OK" in str(o) for o in outs), f"正常批次没执行: {outs}"
        assert not any("输出被截断" in str(o) for o in outs)

    def test_no_finish_reason_behaves_unchanged(self):
        """**provider 不返回 finish_reason** → 行为不变(退回启发式)。

        替身根本不挂属性,getattr 默认 False。
        """
        llm = ScriptedLLM([("terminal", {"command": "echo X"})])
        agent = _make_agent(llm)          # truncate=None → 不挂属性
        agent.autopilot = True
        agent.chat("测")
        outs = [str(m.get("content", "")) for m in agent.history if m.get("role") == "tool"]
        assert any("X" in o for o in outs), f"没有 finish_reason 时应正常执行: {outs}"
        assert not any("输出被截断" in o for o in outs)


class TestWhitelistDecoupled:
    """判据二:白名单只管"落不落证据",不管"拦不拦"。"""

    def test_terminal_regex_fallback_is_blocked(self):
        """**这条在修复前是失败的** —— terminal 走正则兜底时会被直接放行。"""
        raw = '{"command": "find . -name x'      # 截断
        note = arg_guard.guard("terminal", raw, {"command": "find . -name x"},
                               parse_strategy="regex")
        assert note is not None, "terminal 的截断参数被直接放行了"
        assert "参数被截断" in note

    def test_terminal_does_not_write_partial(self, tmp_path, monkeypatch):
        """拦归拦,但 terminal 不落证据文件(参数没得续写)。

        断言方式:直接看 save_partial 有没有被调用,而不是数目录文件 ——
        tmp_path 可能被别的 fixture 塞东西,数文件会误判。
        """
        called = {"n": 0}
        real_save = arg_guard.save_partial

        def spy(*a, **kw):
            called["n"] += 1
            return real_save(*a, **kw)

        monkeypatch.setattr(arg_guard, "save_partial", spy)
        raw = '{"command": "find . -name x'
        note = arg_guard.guard("terminal", raw, {"command": "x"},
                               parse_strategy="regex")
        assert note is not None and "证据未落盘" in note
        assert called["n"] == 0, "terminal 不该调用 save_partial"

    def test_write_file_still_saves_partial(self, tmp_path, monkeypatch):
        """write_file 照旧落证据 —— 白名单的语义没变。"""
        monkeypatch.setattr(arg_guard.workspace, "ensure", lambda: str(tmp_path))
        raw = '{"path": "a.txt", "content": "写到一半'
        note = arg_guard.guard("write_file", raw,
                               {"path": "a.txt", "content": "写到一半"},
                               parse_strategy="regex")
        assert note is not None
        assert "证据未落盘" not in note
        assert (tmp_path / "_partials").exists(), "write_file 应该落证据文件"

    def test_json_parsed_all_tools_pass(self):
        """解析成功就不拦 —— 对白名单内外一视同仁。"""
        for tool in ("terminal", "read_file", "web_search"):
            assert arg_guard.guard(tool, '{"a": 1}', {"a": 1},
                                   parse_strategy="json") is None


class TestPlainTextTruncation:
    """判据三:纯文本回答被截断 → 返回但跳过记忆抽取。"""

    def test_truncated_text_skips_memory_extraction(self, monkeypatch):
        """**核心断言**:半截回答不能被拿去抽记忆。

        抽出来的"事实"是错的,而且会落库、影响后续每一轮。
        """
        called = {"n": 0}
        monkeypatch.setattr(core.DummyAgent, "_extract_memories",
                            lambda self: called.__setitem__("n", called["n"] + 1))

        llm = ScriptedLLM([], final_text="这是一个被截断的回答")
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        agent.chat("测")
        assert called["n"] == 0, "半截回答仍然被抽成了记忆"

    def test_truncated_text_still_returned(self, monkeypatch):
        """文字照常返回给用户 —— 不能因为截断就不给了。"""
        monkeypatch.setattr(core.DummyAgent, "_extract_memories", lambda self: None)
        llm = ScriptedLLM([], final_text="半截回答")
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        out = agent.chat("测")
        assert "半截回答" in out

    def test_normal_text_still_extracts(self, monkeypatch):
        """没截断时照常抽记忆 —— 别把正常路径一起关掉。"""
        called = {"n": 0}
        monkeypatch.setattr(core.DummyAgent, "_extract_memories",
                            lambda self: called.__setitem__("n", called["n"] + 1))
        llm = ScriptedLLM([], final_text="完整回答")
        agent = _make_agent(llm, truncate=False)
        agent.autopilot = True
        agent.chat("测")
        assert called["n"] == 1


class TestTruncationMessage:
    """提示文案:陈述事实,不替模型下判断。"""

    def test_says_uncertainty_explicitly(self):
        """**必须说出"信号证明不了切在哪条"** —— 否则模型会以为代码知道。"""
        agent = _make_agent(ScriptedLLM([]))
        fake = [type("TC", (), {"function": type("F", (), {"name": "terminal"})()})()]
        msg = agent._truncation_block_message(fake, "length")
        assert "证明不了" in msg
        assert "可能" in msg
        assert "原样重发" in msg, "要告诉模型可以自己判断后重发"

    def test_mentions_edit_file_and_no_heredoc(self):
        """截断提示要跟 prompt.py 第 7 条一致(2026-12-15)。

        12-15 加 edit_file 时发现:prompt.py 已说"改已有文件用 edit_file"/
        "别用 terminal heredoc 写大文件",但 core.py 的截断提示还在说
        "或先用 terminal 跑脚本生成",一次没提 edit_file。
        两处提示自相矛盾 —— 这里锁住它们一致。
        """
        agent = _make_agent(ScriptedLLM([]))
        fake = [type("TC", (), {"function": type("F", (), {"name": "terminal"})()})()]
        msg = agent._truncation_block_message(fake, "length")
        assert "replace" in msg and "old_string" in msg and "edit_file" not in msg
        assert "heredoc" in msg.lower() or "EOF" in msg, "没提别用 heredoc 写大文件"
        assert "用 terminal 跑脚本生成" not in msg, "还在引导用 terminal 跑脚本生成"

    def test_no_fallback_to_private_global(self):
        """**不变量**:不传 streak 时不读私有全局(2026-12-14 删掉兜底)。

        上一版在 streak is None 时 `getattr(arg_guard, "_truncation_streak", 0)`。
        留着不影响正确性(生产路径一定传值),但它让"递增只走
        note_truncation()"这条不变量多了一个例外口子 ——
        谁都可以绕过共用入口、直接读到一个陈旧计数。

        删掉之后:默认算 0(不是连续),唯一读全局的地方是 note_truncation() 自己。
        """
        agent = _make_agent(ScriptedLLM([]))
        fake = [type("TC", (), {"function": type("F", (), {"name": "terminal"})()})()]

        saved = arg_guard._truncation_streak
        try:
            arg_guard._truncation_streak = arg_guard.REPEAT_HINT_THRESHOLD + 5
            msg = agent._truncation_block_message(fake, "length")   # 不传 streak
            assert "连续第" not in msg, (
                "不传 streak 时读到了私有全局 —— 兜底没删干净"
            )
            # 显式传值仍然生效
            msg2 = agent._truncation_block_message(fake, "length", streak=2)
            assert "连续第" in msg2
        finally:
            arg_guard._truncation_streak = saved

    def test_mentions_actual_finish_reason(self):
        agent = _make_agent(ScriptedLLM([]))
        fake = [type("TC", (), {"function": type("F", (), {"name": "terminal"})()})()]
        assert "length" in agent._truncation_block_message(fake, "length")
        assert "max_tokens" in agent._truncation_block_message(fake, "max_tokens")

    def test_escalates_on_repeat(self):
        """**同一次对话内**连续撞两次 → 第二次带升级建议。

        ============ 这条原来是"伪造前提"的典型 ============
        旧版本:
            monkeypatch.setattr(arg_guard, "_truncation_streak",
                                arg_guard.REPEAT_HINT_THRESHOLD)
            msg = agent._truncation_block_message(fake, "length")
            assert "连续第" in msg

        它直接把手搓计数器设成阈值,只测了**渲染**分支 ——
        而当时的真 bug 恰恰是"没有任何代码递增这个计数器",
        升级文案在真实路径上是死代码。测试永远绿。

        现在:真跑,不伪造。但注意"连续"的语义边界 ——
        `_chat_impl` 每轮开头会 `reset_streak()`,所以**两次独立 chat()
        之间不累计**。要触发升级,必须在**同一次 chat 里**连撞两次。
        """
        # 一个脚本:第一次吐工具调用(截断),重试后还是吐工具调用(再截断)
        llm = ScriptedLLM([("terminal", {"command": "echo A"}),
                           ("terminal", {"command": "echo B"})])
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        agent.chat("测")

        tool_msgs = [m["content"] for m in agent.history if m.get("role") == "tool"]
        assert len(tool_msgs) >= 2, f"应至少两次拦截,实际 {len(tool_msgs)}"
        assert "连续第" not in tool_msgs[0], "第 1 次不该有升级建议"
        assert "连续第" in tool_msgs[1], (
            "同一轮里连续两次截断,第二次没有升级建议 —— "
            "note_truncation() 没被调用"
        )
        assert "别原样重试" in tool_msgs[1]

    def test_streak_resets_between_turns(self):
        """**跨对话不累计**:两次独立 chat() 各算第 1 次。

        这是 2026-12-14 的设计修正:之前 streak 是纯进程级,
        上午撞一次、下午撞一次会说"这是连续第 2 次" ——
        而两次之间毫无关系,模型会以为自己陷入了循环。
        """
        llm = ScriptedLLM([("terminal", {"command": "echo A"})])
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        agent.chat("第一次")

        # 第二轮:重新造个替身,但 agent 复用 —— 测的是 _chat_impl 里的 reset
        llm2 = ScriptedLLM([("terminal", {"command": "echo B"})])
        agent.llm = llm2
        llm2.truncate_every_call = True
        llm2._refresh_truncation()
        agent.chat("第二次")

        last = [m["content"] for m in agent.history if m.get("role") == "tool"][-1]
        assert "连续第" not in last, \
            "跨对话仍累计了 streak —— 每轮开头没 reset"

    def test_note_truncation_is_the_only_increment(self):
        """递增必须走 note_truncation() —— guard() 和拦截共用同一个入口。

        直接 `+= 1` 私有变量会迟早双计数(同一响应既跑 guard 又跑拦截)。
        """
        arg_guard.reset_streak()
        assert arg_guard.note_truncation() == 1
        assert arg_guard.note_truncation() == 2
        arg_guard.reset_streak()
        assert arg_guard._truncation_streak == 0


class TestOutputLimitInPrompt:
    """prompt.py 把"输出上限"这个事实告诉模型。"""

    def test_note_present_with_real_number(self):
        import prompt
        note = prompt._output_limit_note()
        assert note, "上限提示没生成"
        assert "8192" in note, f"没写具体数字: {note[:80]}"
        assert "截断" in note

    def test_note_in_system_prompt(self):
        import prompt
        sp = prompt.build_system_prompt(["terminal"])
        assert "单次输出有上限" in sp

    def test_degrades_when_signature_changes(self, monkeypatch):
        """**插拔式**:取不到默认值就整段不出现,而不是印错数字。"""
        import inspect
        import prompt
        real = inspect.signature
        monkeypatch.setattr(inspect, "signature",
                            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("boom")))
        assert prompt._output_limit_note() == ""
        monkeypatch.setattr(inspect, "signature", real)
class TestStubFidelity:
    """测试替身必须与真实 LLMClient 行为一致(2026-12-14)。

    ============ 为什么需要这组 ============
    第一版 ScriptedLLM 不刷新 last_truncated —— 测"截断批次"时第二轮
    仍读到上一次的 True,纯文本分支又触发一次提示。生产环境不会这样
    (真实 client 每次 chat() 都覆盖这两个属性),所以是**替身失真**。

    替身失真比 bug 更危险:它会让测试通过或失败都失去意义。
    这组测试锁住"每次 chat() 都必须刷新"这条契约。
    """

    def test_every_chat_refreshes_truncation(self):
        """**核心断言**:上一次报截断,下一次必须清掉。"""
        llm = ScriptedLLM([("terminal", {"command": "echo A"})])
        llm.truncate_every_call = True
        llm._refresh_truncation()
        assert llm.last_truncated is True

        llm.truncate_every_call = False          # 下一次不再截断
        llm.chat([{"role": "user", "content": "x"}], tools=[{"t": 1}])
        assert llm.last_truncated is False, \
            "chat() 没刷新截断状态 —— 替身与真实 client 行为不一致"

    def test_bypass_call_also_refreshes(self):
        """旁路调用(不带 tools)也必须刷新 —— 真实 client 不分主/旁路。"""
        llm = ScriptedLLM([])
        llm.truncate_every_call = True
        llm._refresh_truncation()
        assert llm.last_truncated is True

        llm.truncate_every_call = False
        llm.chat([{"role": "user", "content": "x"}])   # 不带 tools = 旁路
        assert llm.last_truncated is False

    def test_default_state_is_not_truncated(self):
        """新建替身默认"没有截断信息" —— 等价于 provider 不返回该字段。"""
        llm = ScriptedLLM([])
        assert llm.last_truncated is False
        assert llm.last_finish_reason is None

    def test_truncate_every_call_reports_length(self):
        """开启后 finish_reason 必须是集合里的值,不是随意字符串。"""
        llm = ScriptedLLM([])
        llm.truncate_every_call = True
        llm._refresh_truncation()
        assert llm.last_finish_reason in llm_mod.TRUNCATION_FINISH_REASONS

class TestPartialSavedOnTruncation:
    """截断时把原始参数落盘到 garage/_partials/(2026-12-15 加)。

    ============ 为什么需要 ============
    `finish_reason ∈ {length, max_tokens}` 的拦截走 core.py 的独立分支,
    **原来直接 continue —— 连残骸都不存**。而走 arg_guard.guard() 的
    另一条路(解析走正则兜底)是会存 garage/_partials/ 的。
    两条路不对称。

    实测依据:12-03 唯一一次真实截断(write_file 11733 字符)当时走的是
    guard 路径,模型看到断点后自己改成分段写、成功了;若走这条分支,
    模型什么都看不到。
    """

    def _setup(self, tmp_path, monkeypatch):
        """把 garage 指到 tmp_path,避免污染真实 garage/_partials。

        ★ 必须 patch `ensure()` 而不是 `GARAGE_DIR` ——
          conftest 的 autouse fixture `_isolate_plan_file` 已经
          `monkeypatch.setattr(workspace, "ensure", lambda: str(plan_tmp))`
          (它同时 patch 了 ensure 和 GARAGE_DIR,但 `arg_guard._partial_dir()`
          用的是 `workspace.ensure()`,所以只改 GARAGE_DIR 没用 ——
          实测踩到:测试里 _partials 始终为空)。
        """
        import workspace
        garage = tmp_path / "garage"
        garage.mkdir()
        monkeypatch.setattr(workspace, "ensure", lambda: str(garage))
        monkeypatch.setattr(workspace, "GARAGE_DIR", str(garage))
        return garage

    def test_write_file_partial_saved(self, tmp_path, monkeypatch):
        """**核心断言**:write_file 被截断 → 参数落盘,提示里有路径。"""
        garage = self._setup(tmp_path, monkeypatch)
        llm = ScriptedLLM([("write_file", {"path": "garage/_x.py",
                                            "content": "x = 1\n" * 20})])
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        agent.chat("测")

        files = list((garage / "_partials").glob("*.json"))
        assert files, "截断时 write_file 的残缺参数没有落盘"
        tool_msgs = [m for m in agent.history if m.get("role") == "tool"]
        assert any("已把这次响应的原始参数存到" in m["content"] for m in tool_msgs), \
            "tool 消息里没有告知证据路径"

    def test_terminal_not_saved(self, tmp_path, monkeypatch):
        """**反向**:terminal 不落盘 —— 它的参数没得续写(TOOLS_WITH_PARTIAL 只圈 write_file)。"""
        garage = self._setup(tmp_path, monkeypatch)
        llm = ScriptedLLM([("terminal", {"command": "echo X"})])
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        agent.chat("测")

        assert not list((garage / "_partials").glob("*.json")), \
            "terminal 不该落 partial"
        tool_msgs = [m for m in agent.history if m.get("role") == "tool"]
        assert not any("已把这次响应的原始参数存到" in m["content"] for m in tool_msgs)

    def test_partial_has_raw_head_tail(self, tmp_path, monkeypatch):
        """落盘的文件里有 raw_head / raw_tail(模型靠它看断在哪)。"""
        import json
        garage = self._setup(tmp_path, monkeypatch)
        llm = ScriptedLLM([("write_file", {"path": "garage/_x.py",
                                            "content": "y = 2\n" * 20})])
        agent = _make_agent(llm, truncate=True)
        agent.autopilot = True
        agent.chat("测")

        files = list((garage / "_partials").glob("*.json"))
        d = json.load(open(files[0], encoding="utf-8"))
        assert d.get("raw_head") and d.get("raw_tail")
        assert d.get("tool") == "write_file"

    def test_add_partial_note_none_returns_same(self):
        """`_add_partial_note(msg, None)` → 原样返回(不追加任何行)。"""
        agent = _make_agent(ScriptedLLM([]))
        assert agent._add_partial_note("hi", None) == "hi"


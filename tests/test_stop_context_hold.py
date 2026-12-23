"""
tests/test_stop_context_hold.py — 情况说明要把回答扣住(2026-12-05)

============ 为什么 ============
12-04 实测(conversation_20261204_173935):用户问"河南技能大赛奖励政策",
模型查完给了完整答案,收尾时框架追加[本轮运行情况],模型回的是:
    「核对结论:…没有夸大
      ## 结论
      补验后没有需要更改的结论」
用户连问两次"结论是什么"。

根因不在措辞,在**时序**:框架先把半成品 final_text 当成 assistant 消息
写进历史,再追问。等于告诉模型"你已经跟用户说过这句了",它下一轮自然
只补一句"没有需要更改的"。

============ 修法(照 Hermes verify-on-stop) ============
Hermes conversation_loop.py:_pending_verification_response ——
被核对扣住的回答**不给用户看**,但**留在历史里**保角色交替,
作为预算耗尽时的兜底。

dummy 对应:
  ① 扣住 final_text(存 pending_final,不原样进历史)
  ② assistant 那条仍要占位(否则 tool→user 违反角色交替,
     自愈逻辑会补一条「操作被中断。」污染历史)
  ③ 下一轮模型在"还没开口"的状态下重新作答
  ④ 预算耗尽时把 pending_final 交出去,别白丢
"""
import json

import pytest

import core
import tools
from conftest import _Msg, _TC, _Usage

# ============ 本文件的工具调用不真跑 shell(2026-12-09) ============
# 这些测试只关心工具循环 / 打断 / 历史配对,不关心命令输出。
# 真跑 git-bash 每条要 1.02 秒(Windows 冷启动),纯浪费。
# 替身见 tests/conftest.py::install_fake_terminal —— 它保留 command 参数,
# 所以断言"调用方传了什么"依然有效。
pytestmark = pytest.mark.usefixtures("fast_tools")



class SeqLLM:
    """先 tool_call,再半成品文本,最后完整文本。"""
    last_usage = _Usage()
    last_reasoning = None

    def __init__(self):
        self.i = 0
        self.seen = []
        self.main_calls = 0

    def get_model_name(self):
        return "fake"

    def chat(self, messages, tools=None, temperature=0.7, max_tokens=4096):
        self.seen.append([dict(m) for m in messages])
        if not tools:
            return _Msg(content="(旁路) ok")
        self.main_calls += 1
        self.i += 1
        if self.i == 1:
            return _Msg(tool_calls=[_TC(1, "terminal",
                                        json.dumps({"command": "echo hi"}))])
        if self.i == 2:
            return _Msg(content="我查了一下,应该是前5名拿技师。")      # 半成品
        return _Msg(content="## 结论\n河南:前5名→技师,优胜奖→高级工。")  # 完整版


def _run(max_turns=6):
    llm = SeqLLM()
    a = core.DummyAgent(llm_client=llm, tool_registry=tools.create_default_registry(),
                        system_prompt="sys")
    a.autopilot = True
    a.max_tool_turns = max_turns
    a.history = [{"role": "system", "content": "sys"}]
    out = a.chat("河南的技能大赛奖励政策?")
    return a, llm, out


def _ctx_at(llm, idx):
    """第 idx 次 main 调用看到的消息里有没有情况说明。"""
    return any("本轮运行情况" in (m.get("content") or "") for m in llm.seen[idx])


def _half_at(llm, idx):
    """第 idx 次 main 调用看到的消息里有没有那句半成品。"""
    return any("我查了一下" in (m.get("content") or "") for m in llm.seen[idx])


def test_half_answer_not_left_in_history():
    """**回归锁**:扣住之后,模型后续调用里不该再看到那句半成品。

    旧行为:半成品进历史 → 模型以为"已经说过了" → 下一轮只补
    "没有需要更改的结论" → 用户拿不到结论。
    """
    a, llm, out = _run()
    for idx in range(len(llm.seen)):
        assert not _half_at(llm, idx), f"第{idx+1}次调用里残留了半成品"


def test_assistant_placeholder_keeps_alternation():
    """assistant 占位必须在 —— 否则 tool→user 会触发「操作被中断」的自愈。"""
    a, llm, out = _run()
    contents = [m.get("content") or "" for m in a.history]
    assert not any("操作被中断" in c for c in contents), "历史被中断收尾污染了"
    assert not any("还没交出去" in c for c in contents)
    assert any("还没交出去" in (m.get("content") or "") for ms in llm.seen for m in ms)


def test_final_answer_is_complete_not_self_check():
    """最终给用户的是完整结论,不是「没有需要更改的」。"""
    a, llm, out = _run()
    assert "前5名→技师" in out
    assert "没有需要更改" not in out


def test_pending_answer_returned_when_budget_runs_out():
    """预算耗尽时,被扣住的那句要交出去 —— 不能白丢。"""
    # 2 轮上限:tool 一轮 + 半成品一轮,没机会再被追问
    a, llm, out = _run(max_turns=2)
    # 要么真的走完追问,要么把扣住的交回;总之不能是空
    assert out, "预算耗尽后不该返回空"
    assert ("我查了一下" in out) or ("前5名→技师" in out), out

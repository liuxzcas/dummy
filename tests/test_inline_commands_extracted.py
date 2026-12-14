"""
tests/test_inline_commands_extracted.py — 两段内联逻辑抽成纯函数后的测试(2026-12-14)

============ 为什么需要这个文件 ============
`main.py` 的扁平 if 链本身不难读,真正的复杂度在两处内联逻辑里:

  ① `/history del` 的 `_mark_tool_block` —— 按 tool_calls **整组增删**
  ② `/sessions del` 的"删当前会话并 reset()"

这两处是 `main.py` 里**唯一碰协议不变量**的地方,但此前没有任何测试 ——
因为它们在 REPL 循环里,测不到。

提成两个纯函数之后:
  · `tool_block_indices(history, idx) -> set[int]`
  · `delete_session_command(agent, session_id) -> list[str]`

本文件锁这三件事:

1. **整组增删**(协议不变量)
   assistant(tool_calls) 声明了 N 个调用,后面就必须有 N 条 tool 响应。
   只删一半 → 剩下一半成孤儿 → API 400。

2. **删当前会话的顺序**(数据不变量)
   先 delete_session 再 reset —— 反过来会拿不到 current_session_id。

3. **两种"没执行"的边界**
   idx 越界返回空集;非当前会话不 reset。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import main as M  # noqa: E402


def _tc(tid: str) -> dict:
    return {"id": tid, "type": "function",
            "function": {"name": "terminal", "arguments": "{}"}}


def _mk_history() -> list[dict]:
    """一段含两组 tool_calls 的 history。"""
    return [
        {"role": "system", "content": "sys"},                                  # 0
        {"role": "user", "content": "hi"},                                     # 1
        {"role": "assistant", "content": None, "tool_calls": [_tc("tc1")]},    # 2
        {"role": "tool", "tool_call_id": "tc1", "content": "r1"},              # 3
        {"role": "assistant", "content": "done"},                              # 4
        {"role": "user", "content": "again"},                                  # 5
        {"role": "assistant", "content": None,
         "tool_calls": [_tc("tc2"), _tc("tc3")]},                              # 6
        {"role": "tool", "tool_call_id": "tc2", "content": "r2"},              # 7
        {"role": "tool", "tool_call_id": "tc3", "content": "r3"},              # 8
    ]


class TestToolBlockIndices:
    """`tool_block_indices(history, idx)` —— 整组增删的判据。"""

    def test_assistant_with_single_tool_call(self):
        """删 assistant(tool_calls) → 它 + 名下唯一响应。"""
        h = _mk_history()
        assert M.tool_block_indices(h, 2) == {2, 3}

    def test_assistant_with_multiple_tool_calls(self):
        """删 assistant(2 个 tool_calls) → 整组 3 条。"""
        h = _mk_history()
        assert M.tool_block_indices(h, 6) == {6, 7, 8}

    def test_tool_response_deletes_parent_and_siblings(self):
        """**核心断言**:删一条 tool 响应 → 父 assistant + 所有兄弟响应。

        只删自己会让同组其他响应成孤儿 → 发请求 400:
            Messages with role 'tool' must be a response to a preceding
            message with 'tool_calls'
        """
        h = _mk_history()
        assert M.tool_block_indices(h, 7) == {6, 7, 8}
        assert M.tool_block_indices(h, 8) == {6, 7, 8}

    def test_single_tool_group(self):
        """单调用的组:父 + 1 响应。"""
        h = _mk_history()
        assert M.tool_block_indices(h, 3) == {2, 3}

    def test_plain_user_message_only_self(self):
        h = _mk_history()
        assert M.tool_block_indices(h, 1) == {1}
        assert M.tool_block_indices(h, 5) == {5}

    def test_plain_assistant_text_only_self(self):
        """没有 tool_calls 的 assistant —— 没有可连带的东西。"""
        h = _mk_history()
        assert M.tool_block_indices(h, 4) == {4}

    def test_system_message_only_self(self):
        """system 本身没特判(调用方在更上层挡了 idx==0)。"""
        h = _mk_history()
        assert M.tool_block_indices(h, 0) == {0}

    def test_out_of_range_returns_empty(self):
        h = _mk_history()
        assert M.tool_block_indices(h, -1) == set()
        assert M.tool_block_indices(h, 99) == set()
        assert M.tool_block_indices([], 0) == set()

    def test_deleting_block_leaves_history_valid(self):
        """**端到端**:按算出的集合删完之后,history 配对仍合法。"""
        from conftest import pairing_ok
        h = _mk_history()
        for idx in (2, 3, 6, 7, 8):
            copy = list(h)
            for i in sorted(M.tool_block_indices(copy, idx), reverse=True):
                copy.pop(i)
            ok, why = pairing_ok(copy)
            assert ok, f"删 idx={idx} 之后配对坏了: {why}"

    def test_orphan_tool_does_not_crash(self):
        """历史本就被损坏时(找不到父 assistant),至少不能崩。"""
        h = [{"role": "user", "content": "u"},
             {"role": "tool", "tool_call_id": "ghost", "content": "?"}]
        assert M.tool_block_indices(h, 1) == {1}

    def test_search_stops_at_user_boundary(self):
        """找父 assistant 时遇到 user 就停 —— 不跨过用户消息乱认亲。

        构造:一条 assistant(tool_calls) 在 user 之前,但 tool 在 user 之后。
        这种畸形历史下不该把前面那个 assistant 当成父。
        """
        h = [
            {"role": "assistant", "content": None, "tool_calls": [_tc("wrong")]},
            {"role": "user", "content": "u"},
            {"role": "tool", "tool_call_id": "tcX", "content": "not mine"},
        ]
        # tcX 不属于 wrong → 找不到父 → 只删自己
        assert M.tool_block_indices(h, 2) == {2}


class _FakeAgent:
    """最小替身:记录 delete_session / reset 的调用顺序。"""

    def __init__(self, current_session_id="sess-A"):
        self.current_session_id = current_session_id
        self.calls: list[str] = []
        self.session_store = self

    def delete_session(self, sid):
        self.calls.append(f"delete:{sid}")
        return sid != "ghost-session"

    def reset(self):
        self.calls.append("reset")
        self.current_session_id = "sess-NEW"


class TestDeleteSessionCommand:
    """`delete_session_command(agent, sid)` —— 删当前会话的顺序。"""

    def test_delete_current_resets_after_delete(self):
        """**核心断言**:删当前会话 → 先 delete 再 reset,顺序不能反。

        反过来(先 reset)会拿不到 current_session_id,删错对象。
        """
        a = _FakeAgent("sess-A")
        lines = M.delete_session_command(a, "sess-A")
        assert a.calls == ["delete:sess-A", "reset"], \
            f"顺序不对: {a.calls}"
        assert any("已删除当前会话" in l for l in lines)

    def test_delete_other_does_not_reset(self):
        """删别人的会话不该动当前会话。"""
        a = _FakeAgent("sess-A")
        M.delete_session_command(a, "sess-B")
        assert a.calls == ["delete:sess-B"]
        assert a.current_session_id == "sess-A"

    def test_missing_session_reports(self):
        """会话不存在 → 提示,不 reset。"""
        a = _FakeAgent("sess-A")
        lines = M.delete_session_command(a, "ghost-session")
        assert any("会话不存在" in l for l in lines)
        assert "reset" not in a.calls

    def test_returns_lines_not_prints(self):
        """**纯函数契约**:只返回行,不直接打印(不碰 ui)。"""
        a = _FakeAgent("sess-A")
        out = M.delete_session_command(a, "sess-B")
        assert isinstance(out, list)
        assert all(isinstance(l, str) for l in out)

    def test_current_none_does_not_crash(self):
        """current_session_id 为 None(还没开过会话)时也能删。"""
        a = _FakeAgent(current_session_id=None)
        M.delete_session_command(a, "sess-B")
        assert a.calls == ["delete:sess-B"]

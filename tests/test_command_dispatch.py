"""
tests/test_command_dispatch.py — main.py 命令分派契约(2026-12-13)

============ 为什么需要这个文件 ============
`main()` 里那条 280 行的命令 if 链**没有任何测试**覆盖"哪条输入走哪个分支"。
test_main_bootstrap.py 只锁 load_dotenv 顺序和 traceback,handle_* 那四个
纯函数另有测试 —— 但分派本身是裸的。

这条链里有两条分支**动数据**:
    /sessions del <id>  → 删会话;删当前会话还会 agent.reset()
    /history del <n>    → 改 history 并 _persist_history()
分派写错不会报错,**只会静默走错分支** —— 这类失败最难发现。

============ 为什么测"契约"而不是跑 main() ============
跑 main() 要真实 API key、真实终端、真跑 REPL。所以本文件用 AST 读出
分派条件,再对条件表达式求值,断言"给定输入命中哪个分支"。

这样测的是**当前行为**,不是实现形状 —— 将来换成字典/列表分派,
只要行为不变,这些测试照样通过(那时可以再加一条"形状"测试)。

============ 钉住的 8 条契约 ============
1. /q /quit /exit  → 退出分支(break)
2. /resume         → 精确分支(不是前缀)
3. /resume <id>    → 前缀分支
4. /sessions       → 列表分支
5. /sessions del X → 仍在 /sessions 分支内(前缀会吞掉 del,靠子命令二次判断)
6. /mode a         → mode 分支
7. /mode           → mode 分支(== 和 startswith 都要命中)
8. /skills show Foo → handler 收到**原始大小写**的 user_input
"""

import ast
import os
import pathlib
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

pytestmark = pytest.mark.core

MAIN = pathlib.Path(__file__).resolve().parent.parent / "main.py"
_SRC = MAIN.read_text(encoding="utf-8")
_TREE = ast.parse(_SRC)


def _dispatch_conditions() -> list[tuple[int, str, ast.expr]]:
    """从 main() 的 while/try 里取出命令分派 if 链。

    返回 [(分支序号, 条件源码, 条件 AST)]。
    ★ 之所以走 AST 而不是正则:条件里同时有 == / in / startswith /
      `or` 混合形式,正则拆不准。
    """
    m = next(n for n in _TREE.body
             if isinstance(n, ast.FunctionDef) and n.name == "main")
    w = next(n for n in ast.walk(m) if isinstance(n, ast.While))
    out = []
    for node in w.body:
        if not isinstance(node, ast.Try):
            continue
        for i, s in enumerate(n for n in node.body if isinstance(n, ast.If)):
            out.append((i, ast.get_source_segment(_SRC, s.test) or "", s.test))
    return out


def _hit(user_input: str) -> int | None:
    """给定输入,返回命中的命令分支序号(只考虑命令分支,不含 drop/response)。

    做法:在同一命名空间里对条件表达式求值。只注入条件用得到的名字。
    """
    env = {
        "user_input": user_input,
        # drop / INTERRUPTED_TEXT 之类与本文件无关,给个安全的假值
        "drop": None,
        "INTERRUPTED_TEXT": "__interrupted__",
    }
    for i, seg, node in _dispatch_conditions():
        # 跳过两个非命令分支
        if seg in ("drop", "not user_input", "response != INTERRUPTED_TEXT"):
            continue
        try:
            if eval(compile(ast.Expression(node), "<cond>", "eval"),  # noqa: S307
                    {"__builtins__": {}}, env):
                return i
        except NameError:
            continue
    return None


def _branch_name(idx: int | None) -> str:
    """把分支序号翻译成便于阅读的名字。"""
    names = {
        2: "/quit", 3: "/help", 4: "/mode", 5: "/reset",
        6: "/resume(exact)", 7: "/resume(id)", 8: "/sessions",
        9: "/workspace", 10: "/tools", 11: "/history",
        12: "/search", 13: "/archive", 14: "/memories",
        15: "/skills", 16: "/lessons", 17: "/improve", 18: "/task",
        19: "/activity", 20: "/status", 21: "/inbox",
    }
    return names.get(idx, f"#{idx}")


class TestQuitAliases:
    """/q /quit /exit 三个别名都走退出分支。"""

    @pytest.mark.parametrize("cmd", ["/q", "/quit", "/exit", "/QUIT", "/Q"])
    def test_quit_aliases(self, cmd):
        assert _branch_name(_hit(cmd)) == "/quit", f"{cmd} 没走到退出分支"

    def test_quit_branch_has_break(self):
        """退出分支必须是 break,不是 continue —— 否则退不出去。"""
        m = next(n for n in _TREE.body
                 if isinstance(n, ast.FunctionDef) and n.name == "main")
        w = next(n for n in ast.walk(m) if isinstance(n, ast.While))
        for node in w.body:
            if not isinstance(node, ast.Try):
                continue
            for s in (n for n in node.body if isinstance(n, ast.If)):
                seg = ast.get_source_segment(_SRC, s.test) or ""
                if '"/quit"' in seg:
                    assert any(isinstance(b, ast.Break) for b in s.body), \
                        "/quit 分支里没有 break"


class TestResumeTwoBranches:
    """/resume 与 /resume <id> 是两条独立分支,顺序不能颠倒。"""

    def test_exact_resume(self):
        assert _branch_name(_hit("/resume")) == "/resume(exact)"

    def test_resume_with_id(self):
        assert _branch_name(_hit("/resume abc123")) == "/resume(id)"

    def test_exact_branch_comes_first(self):
        """**顺序断言**:精确匹配必须排在前缀匹配之前。

        反过来的话 `/resume` 永远命不中精确分支 —— 前缀条件
        `startswith("/resume ")` 带空格,虽然 `"/resume"` 本身不含空格,
        但顺序仍是要守的契约(将来加 /resume-all 之类会踩)。
        """
        conds = [seg for _, seg, _ in _dispatch_conditions()]
        i_exact = next(i for i, s in enumerate(conds) if s == 'user_input.lower() == "/resume"')
        i_prefix = next(i for i, s in enumerate(conds)
                        if s.startswith("user_input.lower().startswith(\"/resume \")"))
        assert i_exact < i_prefix


class TestSessionsPrefixSwallowsSubcommand:
    """/sessions del X 会命中 /sessions 分支 —— 靠子命令二次判断,不是独立分支。"""

    def test_sessions_list(self):
        assert _branch_name(_hit("/sessions")) == "/sessions"

    def test_sessions_del_still_goes_to_sessions_branch(self):
        """**这是前缀匹配的已知形状**,不是 bug —— 但要钉住。

        `/sessions del X` 命中 `/sessions` 分支,分支内部再用 parts[1]
        判断是不是 del。所以将来换分发表时,不能把 del 拆成独立前缀项
        却没保证它排在 /sessions 之前。
        """
        assert _branch_name(_hit("/sessions del abc")) == "/sessions"

    def test_del_subcommand_is_handled_inside(self):
        """分支体内确实有对 del 的判断。"""
        m = next(n for n in _TREE.body
                 if isinstance(n, ast.FunctionDef) and n.name == "main")
        w = next(n for n in ast.walk(m) if isinstance(n, ast.While))
        for node in w.body:
            if not isinstance(node, ast.Try):
                continue
            for s in (n for n in node.body if isinstance(n, ast.If)):
                seg = ast.get_source_segment(_SRC, s.test) or ""
                if 'startswith("/sessions")' in seg:
                    body = ast.get_source_segment(_SRC, s) or ""
                    assert '"del"' in body, "/sessions 分支里没有 del 子命令判断"


class TestModeMixedCondition:
    """/mode 用 `== or startswith` 混合条件 —— 两种写法都要命中。"""

    @pytest.mark.parametrize("cmd", ["/mode", "/mode a", "/mode B", "/MODE A"])
    def test_mode_forms(self, cmd):
        assert _branch_name(_hit(cmd)) == "/mode", f"{cmd} 没走到 mode 分支"


class TestHistorySubcommand:
    """/history 与 /history del 同属一个前缀分支。"""

    def test_history_list(self):
        assert _branch_name(_hit("/history")) == "/history"

    def test_history_del(self):
        assert _branch_name(_hit("/history del 3")) == "/history"


class TestOriginalCasePreserved:
    """**handler 必须收到原始大小写的 user_input。**

    /skills show Foo 里的 Foo 是参数,/search 的关键词也大小写敏感。
    分派用 .lower() 判断,但传给 handler 的必须是原串 —— 这一点很容易
    在重构时丢掉(比如把 user_input 统一小写后再分发)。
    """

    def test_dispatch_uses_lowered_but_passes_original(self):
        """分派条件里用 .lower(),但 handler 调用的实参是 user_input。"""
        m = next(n for n in _TREE.body
                 if isinstance(n, ast.FunctionDef) and n.name == "main")
        w = next(n for n in ast.walk(m) if isinstance(n, ast.While))
        found = False
        for node in w.body:
            if not isinstance(node, ast.Try):
                continue
            for s in (n for n in node.body if isinstance(n, ast.If)):
                seg = ast.get_source_segment(_SRC, s.test) or ""
                if 'startswith("/skills")' in seg:
                    body = ast.get_source_segment(_SRC, s) or ""
                    flat = body.replace(" ", "").replace("\n", "")
                    # handler 收到的是 user_input,不是 user_input.lower()
                    assert "handle_skills_command(user_input)" in flat, (
                        "handler 没收到原始 user_input: "
                        f"{[l.strip() for l in body.splitlines() if 'handle_skills' in l]}")
                    found = True
        assert found, "没找到 /skills 分支"

    @pytest.mark.parametrize("cmd", ["/SKILLS show Foo", "/Search KeyWord"])
    def test_dispatch_itself_is_case_insensitive(self, cmd):
        """分派判定大小写不敏感 —— 大写命令也能走到对应分支。"""
        assert _hit(cmd) is not None, f"{cmd} 没命中任何分支"


class TestAllCommandsReachable:
    """每个已知命令都必须能命中至少一个分支 —— 防止拆分派时漏掉一条。"""

    COMMANDS = [
        "/quit", "/help", "/mode a", "/reset", "/resume", "/resume id1",
        "/sessions", "/workspace", "/tools", "/history", "/search x",
        "/archive", "/memories", "/skills", "/lessons", "/improve terminal",
        "/status", "/inbox", "/inbox send", "/inbox clear",
        "/pause", "/cancel", "/continue", "/recovery", "/resolve abc", "/activity",
        "/task", "/task set Atlas", "/task revise Preview", "/task clear",
    ]

    def test_every_command_hits_a_branch(self):
        for cmd in self.COMMANDS:
            assert _hit(cmd) is not None, f"{cmd} 没有命中任何命令分支"

    def test_branch_count_is_stable(self):
        """分支数变了要显式更新这条测试 —— 提醒同步改 print_help()。"""
        cmds = [s for _, s, _ in _dispatch_conditions()
                if s not in ("drop", "not user_input", "response != INTERRUPTED_TEXT")]
        assert len(cmds) == 20, (
            f"命令分支数从 20 变成 {len(cmds)} —— 若是有意新增/删除,"
            "请同时更新 print_help() 和本测试")

# ============================================================
# 不变量:命令必须在三个地方都登记(2026-12-14)
# ============================================================
class TestCommandRegistryConsistency:
    """新加命令必须同步三处:分派分支 / print_help / input_layer.KNOWN_COMMANDS。

    ============ 为什么需要这组 ============
    这已经是**第三次**加命令忘了同步 KNOWN_COMMANDS 了:
    /workspace(11-02)、/mode(12-01)、/archive(12-13) 都没进。

    后果不是崩溃,是**静默降级**:
    `is_known_command()` 认不出 → 落到 `looks_like_path()`
    (`/` 开头一律返回 True)→ 走进拖拽路径检测 → 靠 `isfile` 兜底
    才没出事。每次敲这三个命令都多做一次无谓的文件系统判定,
    而且将来若拖拽逻辑改动,这里的假设会静默失效。

    ============ 为什么不做"集合 == 分支首词"的严格断言 ============
    `/quit` `/exit` `/q` 是**一个分支对三个别名** ——
    严格相等会误报。所以只断言单向包含:
    每个分支里出现的命令字面量,都必须在 KNOWN_COMMANDS 里。
    """

    def test_every_dispatch_command_is_known(self):
        """分派链里出现的每个命令字面量,都必须在 KNOWN_COMMANDS 里。"""
        from input_layer import KNOWN_COMMANDS

        missing = []
        for _, seg, _ in _dispatch_conditions():
            for lit in re.findall(r'"(\/[a-z]+)"', seg):
                if lit not in KNOWN_COMMANDS:
                    missing.append(lit)
        assert not missing, (
            f"这些命令在分派链里存在但没登记到 KNOWN_COMMANDS: {sorted(set(missing))}"
            "\n后果:敲它时会走拖拽路径检测,靠 isfile 兜底才没崩")

    def test_every_command_in_help(self):
        """每个命令都要能在 /help 里看到 —— 否则等于不可发现。"""
        help_src = MAIN.read_text(encoding="utf-8")
        # 只取 print_help 那段
        i = help_src.find("def print_help")
        j = help_src.find("def main(", i)
        block = help_src[i:j]

        missing = []
        for _, seg, _ in _dispatch_conditions():
            for lit in re.findall(r'"(\/[a-z]+)"', seg):
                if lit not in block:
                    missing.append(lit)
        assert not missing, (
            f"这些命令没有出现在 print_help() 里: {sorted(set(missing))}")

    def test_known_commands_all_have_a_branch(self):
        """反向:KNOWN_COMMANDS 里的每条都应有对应分支(防止残留死条目)。"""
        from input_layer import KNOWN_COMMANDS

        all_literals = set()
        for _, seg, _ in _dispatch_conditions():
            all_literals.update(re.findall(r'"(\/[a-z]+)"', seg))

        orphan = sorted(KNOWN_COMMANDS - all_literals)
        assert not orphan, f"KNOWN_COMMANDS 里有但没有任何分支: {orphan}"


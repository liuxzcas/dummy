"""测试公共设施:项目模块导入路径 + 假 LLM 驱动真实工具循环的夹具。

为什么要有假 LLM:
工具循环的行为(护栏、验证门、历史配对)只有在**真实循环**里才能被证伪,
但真实 API 既花钱又不可重复。所以用一个按脚本返回 tool_calls 的假 LLM 驱动
core.chat(),把"循环/接线"这件事变成可断言的确定性事实。

区分主循环与旁路调用靠 tools 参数:主循环会传 tools=工具定义,旁路调用
(记忆抽取、教训生成、压缩摘要)不传。这样假 LLM 只在主循环里吐 tool_calls。
"""

import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core  # noqa: E402
import turn_context  # noqa: E402
import workspace  # noqa: E402
from tools import create_default_registry  # noqa: E402


class _Fn:
    def __init__(self, name, arguments):
        self.name, self.arguments = name, arguments


class _TC:
    def __init__(self, i, name, arguments):
        self.id, self.type = f"call_{i}", "function"
        self.function = _Fn(name, arguments)


class _Msg:
    """模仿 OpenAI SDK 的返回消息(需要 to_dict,core 会调它落库)。"""

    def __init__(self, content=None, tool_calls=None):
        self.content, self.tool_calls = content, tool_calls or []

    def to_dict(self):
        data = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            data["tool_calls"] = [
                {"id": t.id, "type": "function",
                 "function": {"name": t.function.name,
                              "arguments": t.function.arguments}}
                for t in self.tool_calls
            ]
        return data


class _Usage:
    prompt_tokens = 100
    completion_tokens = 10
    cached_tokens = 0


class ScriptedLLM:
    """按脚本返回 tool_calls 的假 LLM;脚本用尽后一律返回纯文本。

    - 主循环调用(带 tools)按脚本吐 tool_calls;
    - 旁路调用(不带 tools:记忆抽取/教训生成/压缩摘要/轮次用尽后的收尾总结)
      一律返回 bypass_text;
    - raise_on_bypass=True 时旁路调用直接抛异常(用于测"兜底不崩")。
    """

    def __init__(self, script=(), final_text="(fake) 结束。",
                 bypass_text="(旁路) ok", raise_on_bypass=False):
        self.script, self.final_text = list(script), final_text
        self.bypass_text, self.raise_on_bypass = bypass_text, raise_on_bypass
        self.i = 0
        self.last_usage, self.last_reasoning = _Usage(), None
        # 截断状态:与真实 LLMClient 一样,**每次 chat() 都刷新**。
        # 默认 None/False 表示"provider 不返回 finish_reason",
        # 消费方 getattr(..., False) 拿到 False,行为与真实 provider 一致。
        # 设 truncate_every_call=True 时,每次调用都报"被截断"。
        self.last_finish_reason: str | None = None
        self.last_truncated: bool = False
        self.truncate_every_call: bool = False
        self.main_calls = 0
        self.bypass_calls = 0
        self.seen_messages: list[list[dict]] = []

    def _refresh_truncation(self) -> None:
        """模拟真实 client 的 last_truncated 刷新。

        ★ 为什么必须有(2026-12-14):原来替身不刷新,导致测"截断批次"
        时第二轮仍然读到上一次的 True,纯文本分支又触发一次提示 ——
        生产环境不会这样(每次 chat 都覆盖),但替身不刷新就不是忠实的替身。
        """
        if getattr(self, "truncate_every_call", False):
            self.last_finish_reason = "length"
            self.last_truncated = True
        else:
            self.last_finish_reason = None
            self.last_truncated = False

    def get_model_name(self):
        return "fake"

    def chat(self, messages, tools=None, temperature=0.7, max_tokens=4096):
        self.seen_messages.append(list(messages))
        self._refresh_truncation()         # 与真实 client 一致:每次调用都刷新
        if not tools:                      # 旁路调用
            self.bypass_calls += 1
            if self.raise_on_bypass:
                raise RuntimeError("bypass call failed (模拟旁路调用失败)")
            return _Msg(content=self.bypass_text)
        self.main_calls += 1
        if self.i < len(self.script):
            name, args = self.script[self.i]
            self.i += 1
            return _Msg(tool_calls=[_TC(self.i, name, json.dumps(args))])
        return _Msg(content=self.final_text)


@pytest.fixture()
def run_script(tmp_path, monkeypatch):
    """在隔离的 session 库里跑一遍脚本,返回 (agent, llm)。

    隔离两点:会话库指向 tmp(不碰真实 session.db);
    确认提问用桩自动放行(真机是人工确认,测试里排除这个变量)。
    """
    real_store = core.SessionStore
    monkeypatch.setattr(
        core, "SessionStore",
        lambda *a, **k: real_store(db_path=str(tmp_path / "t.db")))

    def _run(script=(), confirm="y", llm=None):
        # 危险写法拦截:run_script 会**真跑**工具。脚本里若让 terminal 真跑
        # pytest,而套件内部又要跑 pytest,就会递归套娃 —— 实测一次误写跑出
        # 101 个残留 pytest 进程(约 9GB),把系统资源耗尽,连别的测试都起不来。
        # 要么用 --collect-only(见 test_verify_stop 的 _COLLECT),要么自己建
        # agent 并替换 tools.dispatch(见 test_guardrails 的两条 e2e)。
        for name, args in script:
            cmd = str((args or {}).get("command", "")) if name == "terminal" else ""
            if cmd and re.search(r"pytest(?!.*--collect-only)", cmd):
                raise AssertionError(
                    "run_script 的脚本里不能真跑 pytest(会递归套娃炸进程): "
                    f"{cmd!r}\n改用 '--collect-only',或自建 agent 并替换 "
                    "tools.dispatch。")
        llm = llm or ScriptedLLM(script)
        agent = core.DummyAgent(llm, create_default_registry())
        agent.tools.set_confirm_provider(lambda prompt: confirm)
        agent.chat("开始")
        return agent, llm

    return _run


# ---------------------- 断言辅助 ----------------------
def tool_msgs(history):
    return [m for m in history if m.get("role") == "tool"]


@pytest.fixture(autouse=True)
def _reset_plan_session():
    """每个测试前后清空"计划归属哪个会话"的全局状态。

    ============ 为什么必须 autouse(2026-12-01 实测) ============
    workspace.set_plan_session() 是进程级全局状态(DummyAgent 建会话时设)。
    某个测试设了它却没清,后面的测试就会看到"有会话"——于是
    `_plan.md` 被重定向成 `_plan_xxx.md`,而断言期望共享名的用例就挂了。
    实测表现:单文件跑全绿,全量跑 1 条失败(test_no_session_falls_back_to_legacy)。
    """
    import tools.terminal as terminal
    terminal.bind_directory(None, restore=True)
    workspace.set_plan_session(None)
    yield
    terminal.bind_directory(None, restore=True)
    workspace.set_plan_session(None)


@pytest.fixture(autouse=True)
def _isolate_plan_file(monkeypatch, tmp_path):
    """所有测试自动把 garage 指向临时目录,绝不读到项目里的 _plan.md。

    ============ 为什么必须隔离(2026-11-25 实测踩到) ============
    计划对照(Phase 4)读的是 workspace.ensure()/_plan.md。开发时我在项目
    garage 下留了一份调试用的 _plan.md,结果**6 条无关测试**全部失败:
    chat() 收尾多出一段「计划对照」注入 → 测试里的假 LLM 脚本被多消耗
    一轮 → IndexError: pop from empty list。
    根因不是残留文件,而是"测试读了全局可变状态"。任何人跑过真实任务、
    garage 里留了计划,测试就会挂 —— 这种脆弱必须从 fixture 层堵掉。
    """
    plan_tmp = tmp_path / "_test_garage"
    plan_tmp.mkdir(exist_ok=True)
    # ensure() 给路径解析用,GARAGE_DIR 给 is_inside_garage() 判定用 ——
    # 只 patch 一个会让"相对路径是否落在 garage 内"的断言失真(实测踩到)。
    monkeypatch.setattr(turn_context.workspace, "ensure", lambda: str(plan_tmp))
    monkeypatch.setattr(turn_context.workspace, "GARAGE_DIR", str(plan_tmp))


@pytest.fixture(autouse=True)
def _isolate_conversation_log(monkeypatch, tmp_path):
    """所有测试自动把对话日志写进临时目录,绝不污染项目 logs/。

    ============ 为什么必须隔离(2026-12-02 实测踩到) ============
    用户让我分析"最新一份日志",我打开 logs/ 最新那个文件,内容是:
        user: "测试"  →  fake LLM →  "(fake) 结束。"
    那不是用户的会话,是一次 pytest 跑出来的。

    根因:_save_conversation_log 用 __file__/logs 定位,而 chat() 在测试里
    会被调用 10 处以上。一次全量测试在真实 logs/ 里留下二十多份
    conversation_*.json,把用户真实会话淹掉 —— 分析日志时真假难辨,
    这件事本身就浪费了一轮排查。

    做法:给 DummyAgent 传 log_dir(构造参数),这里 autouse 改成 tmp_path。
    不改 _save_conversation_log 的默认行为,生产调用零影响。
    """
    log_tmp = tmp_path / "_test_logs"
    log_tmp.mkdir(exist_ok=True)
    real_init = core.DummyAgent.__init__

    def _patched(self, *a, **kw):
        kw.setdefault("log_dir", str(log_tmp))
        return real_init(self, *a, **kw)

    monkeypatch.setattr(core.DummyAgent, "__init__", _patched)


@pytest.fixture(autouse=True)
def _isolate_session_store(monkeypatch):
    """所有测试自动指向临时会话库,绝不碰生产 session.db。

    ============ 为什么必须 autouse(2026-11-23) ============
    原先只有 run_script 这个 fixture 做了隔离,其他测试直接
    `core.DummyAgent(llm, registry)` —— 内部 new 的是**生产库**。两个后果:
      1. 慢:每轮 chat 触发 FTS 全量重建(4800+ 行 ≈ 22s),
         两条用例各慢 45s,占全量测试时长的 62%;
      2. 脏:测试会往真实会话历史里写消息。

    现在改成 autouse:任何 new DummyAgent 的地方都拿到临时库。
    需要断言生产库行为的测试可以显式传 session_store 覆盖。
    """
    real_store = core.SessionStore
    created: list[str] = []

    def _factory(*args, **kwargs):
        if kwargs.get("db_path"):
            return real_store(*args, **kwargs)      # 调用方显式指定 → 尊重
        import tempfile
        path = os.path.join(tempfile.mkdtemp(prefix="dummy-test-"), "t.db")
        created.append(path)
        return real_store(db_path=path)

    monkeypatch.setattr(core, "SessionStore", _factory)
    yield
    for p in created:
        try:
            os.remove(p)
        except OSError:
            pass


def tool_contents(history):
    return [str(m.get("content")) for m in tool_msgs(history)]


def pairing_ok(history):
    """assistant(tool_calls) 的声明与紧随其后的 tool 回复必须一一对应。"""
    i, n = 0, len(history)
    while i < n:
        msg = history[i]
        if msg.get("role") == "tool":
            return False, f"第{i}条是孤儿 tool"
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            want = [t.get("id") for t in msg["tool_calls"]]
            j, got = i + 1, []
            while j < n and history[j].get("role") == "tool":
                got.append(history[j].get("tool_call_id"))
                j += 1
            if want != got:
                return False, f"第{i}条配对不符 declared={want} got={got}"
            i = j
            continue
        i += 1
    return True, ""

# ---------------------------------------------------------------------------
# 快速工具替身:让"不关心命令真正执行"的测试不再拉起 git-bash
# ---------------------------------------------------------------------------
#
# ============ 为什么需要(2026-12-09 实测) ============
# Windows 下每次真调 terminal 工具要 1.02 秒(冷启动 git-bash),
# 而大量测试其实只关心**工具循环/打断/历史配对**,不关心命令输出:
#
#     test_interrupt_stops_loop.py    7 条 × 1~2 次调用
#     test_interrupt_semantics.py     2 条
#     test_stop_context_hold.py       3 条
#     test_history_architecture.py    4 条
#     test_self_improve.py            3 次
#
# 实测这批合计 93.54s,其中 ~60s 纯粹是等 bash 启动。
#
# ============ 替身做什么 ============
# 同名注册一个 terminal,行为是**立刻返回固定字符串**:
#     echo X  →  "X\n"      (模拟 shell 的 echo,让断言照旧能过)
#     其它     →  "ok"
# 保留 arguments 里的 command 字段,所以断言"调用方传了什么"依然有效。
#
# ============ 什么时候不该用 ============
# 测试本身就在验 terminal 行为时 —— 超时、进程树强杀、编码、cwd 持久化。
# 那些必须真跑,它们已经按 @pytest.mark.slow 归在慢组。
FAKE_TERMINAL_DEFAULTS = {
    "name": "terminal",
    "description": "执行 shell 命令(测试替身:不真跑)",
    "parameters": {"command": {"type": "string"}},
}


def install_fake_terminal(registry):
    """把 registry 里的 terminal 换成不启动子进程的替身。

    用法(测试里一行):
        install_fake_terminal(registry)
    """

    def _fake(command="", **kwargs):
        cmd = (command or "").strip()
        # 模拟最常见的形式:echo X / echo "X"
        if cmd.startswith("echo "):
            return cmd[5:].strip().strip('"').strip("'")
        return "ok"

    registry.register(handler=_fake, **FAKE_TERMINAL_DEFAULTS)
    return registry


@pytest.fixture
def fast_tools(monkeypatch):
    """让本测试内所有 create_default_registry() 都拿到快速 terminal。

    ============ 为什么要包一层 ============
    这些测试各自在内部调 create_default_registry(),没法从外部传 registry。
    直接 monkeypatch 那个函数,把返回值里的 terminal 换掉 ——
    测试代码一行都不用改。
    """
    import tools as tools_pkg

    orig = tools_pkg.create_default_registry

    def _factory(*a, **kw):
        return install_fake_terminal(orig(*a, **kw))

    monkeypatch.setattr(tools_pkg, "create_default_registry", _factory)

    # ============ 为什么要扫所有已加载的模块 ============
    # 测试文件普遍写的是 `from tools import create_default_registry` ——
    # 导入那一刻就把函数对象绑进了自己的命名空间。只 patch tools 包里的
    # 名字,测试模块里那个引用仍指向原函数,fake 完全不生效。
    # (第一版就踩了这个:加了 fixture 但耗时纹丝不动,单条仍 2.1~3.6s。)
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        if getattr(mod, "create_default_registry", None) is orig:
            try:
                monkeypatch.setattr(mod, "create_default_registry", _factory, raising=False)
            except (AttributeError, TypeError):
                pass
    return _factory

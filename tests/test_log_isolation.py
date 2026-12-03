"""
tests/test_log_isolation.py — 测试不得污染项目 logs/(2026-12-02)

============ 为什么(实测踩到) ============
用户让我分析"最新一份日志",我打开 logs/ 最新那个文件,内容是:
    user: "测试"  →  fake LLM →  "(fake) 结束。"
那不是用户的会话,是一次 pytest 跑出来的。

根因:_save_conversation_log 用 __file__/logs 定位,而 chat() 在测试里
被调用 10 处以上。一次全量测试在真实 logs/ 里留下二十多份
conversation_*.json —— 实测清理时发现有 1388 份、16 MB 是这么来的,
把用户 126 份真实会话淹掉,分析日志时真假难辨。

修法:DummyAgent 增加 log_dir 构造参数(默认行为不变),
conftest 的 _isolate_conversation_log 自动指向 tmp_path。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import core  # noqa: E402
from conftest import ScriptedLLM  # noqa: E402
from tools import create_default_registry  # noqa: E402

pytestmark = pytest.mark.core

PROJECT_LOGS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")


def _count_logs() -> int:
    if not os.path.isdir(PROJECT_LOGS):
        return 0
    return len([f for f in os.listdir(PROJECT_LOGS)
                if f.startswith("conversation_") and f.endswith(".json")])


def test_chat_does_not_write_project_logs():
    """**核心回归**:跑一次带对话的 chat,项目 logs/ 不能多出文件。

    这条是用户视角的底线 —— 测试产物混进真实日志,会让人误判
    "最新一次会话"到底是什么。
    """
    before = _count_logs()
    agent = core.DummyAgent(ScriptedLLM(final_text="你好"), create_default_registry())
    agent.chat("随便说点什么")
    assert _count_logs() == before, "测试把对话日志写进了项目 logs/"


def test_default_log_dir_is_not_empty():
    """不传 log_dir 时也要有个合理的默认值(不会被 conftest 改坏)。

    conftest 的 autouse fixture 会把 log_dir 改指向 tmp_path,所以这里
    没法直接验"默认是 <项目>/logs"。退一步验:默认值非空、且是个目录路径 ——
    真正防的回归是"__init__ 忘了算默认值"。
    """
    agent = core.DummyAgent(ScriptedLLM(), create_default_registry())
    assert agent.log_dir, "log_dir 不能为空"
    assert os.path.isabs(agent.log_dir), agent.log_dir


def test_log_dir_injectable(tmp_path):
    """传了 log_dir 就写那里。"""
    log_dir = tmp_path / "mylogs"
    agent = core.DummyAgent(ScriptedLLM(final_text="完成"), create_default_registry(),
                            log_dir=str(log_dir))
    assert agent.log_dir == str(log_dir)
    agent.chat("做点事")
    files = [f for f in os.listdir(log_dir) if f.startswith("conversation_")]
    assert len(files) == 1, f"应该写了一份日志,实际 {files}"


def test_conftest_redirects_every_test(tmp_path):
    """conftest 的 autouse fixture 要能覆盖掉所有测试里的 DummyAgent。"""
    agent = core.DummyAgent(ScriptedLLM(), create_default_registry())
    assert agent.log_dir != PROJECT_LOGS, \
        "conftest 的日志隔离没生效 —— 测试会污染真实 logs/"
    assert "_test_logs" in agent.log_dir, agent.log_dir

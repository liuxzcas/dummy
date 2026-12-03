"""
tests/test_plan_redirect.py — `_plan.md` 相对路径重定向到会话专属文件

============ 为什么在 workspace 层做(2026-12-01) ============
计划文件原来固定 garage/_plan.md —— 全局单文件。实测后果:
11-26 的会话写了"做 17 份 html"的计划,12-01 的会话一个字没写,
收尾却把那份旧计划当成本轮计划回显给模型(logs/conversation_20261201_172608.json
的 #40/#70/#86/#288/#291/#344),与当期任务毫无关系。

让模型自己拼会话 id 不可靠(它根本不知道 id),所以在**唯一的路径解析
入口** workspace.resolve 做重定向:模型照旧写 `_plan.md`,落到
`_plan_<sid8>.md`。

本文件锁:
1. 有会话时 _plan.md 落到会话专属文件
2. 没会话时退回共享名(兼容)
3. **只改 _plan.md** —— 其他任何路径(包括 _plan_abc.md)原样保留
4. 绝对路径不受影响(模型显式指定就不改)
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import workspace  # noqa: E402

pytestmark = pytest.mark.fast   # 测试分组见 pytest.ini


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    """每个用例都在干净 garage + 无会话状态下开始。"""
    monkeypatch.setattr(workspace, "ensure", lambda: str(tmp_path))
    monkeypatch.setattr(workspace, "GARAGE_DIR", str(tmp_path))
    workspace.set_plan_session(None)
    yield
    workspace.set_plan_session(None)


def test_plan_redirected_with_session():
    workspace.set_plan_session("abcd1234efgh5678")
    got = os.path.basename(workspace.resolve("_plan.md"))
    assert got == "_plan_abcd1234.md", got


def test_no_session_keeps_shared_name():
    workspace.set_plan_session(None)
    assert os.path.basename(workspace.resolve("_plan.md")) == "_plan.md"


def test_switch_session_switches_file():
    workspace.set_plan_session("aaaa1111")
    a = os.path.basename(workspace.resolve("_plan.md"))
    workspace.set_plan_session("bbbb2222")
    b = os.path.basename(workspace.resolve("_plan.md"))
    assert a != b


def test_other_paths_untouched(tmp_path):
    """只改 _plan.md,别的一律不动 —— 误伤普通文件是灾难。"""
    workspace.set_plan_session("abcd1234")
    for p in ("foo.py", "sub/dir/x.txt", "_plan.md.bak", "my_plan.md",
              "_plan_abc.md", "_planA.md"):
        got = workspace.resolve(p)
        assert got == os.path.join(str(tmp_path), p), f"{p} 被误改: {got}"


def test_absolute_path_untouched(tmp_path):
    """绝对路径是模型显式指定的,尊重它。"""
    workspace.set_plan_session("abcd1234")
    explicit = str(tmp_path / "my" / "_plan.md")
    assert workspace.resolve(explicit) == explicit


def test_empty_path_passthrough():
    assert workspace.resolve("") == ""


def test_same_session_stable():
    """同一会话多次解析 → 同一个文件(否则每次写到不同地方)。"""
    workspace.set_plan_session("stable01")
    got = {os.path.basename(workspace.resolve("_plan.md")) for _ in range(5)}
    assert got == {"_plan_stable01.md"}, got


def test_session_id_shorter_than_8():
    """极短 id 不能崩,只用现有字符。"""
    workspace.set_plan_session("ab")
    assert os.path.basename(workspace.resolve("_plan.md")) == "_plan_ab.md"


# ---------------------------------------------------------------
# 子目录里的 _plan.md 也要重定向(2026-12-02 实测踩到)
# ---------------------------------------------------------------
def test_plan_in_subdir_redirected():
    """**核心**:`cw/_plan.md` 也必须按会话隔离。

    实测(conversation_20261202_211215.json #80):模型把模板副本放在
    garage/cw 下,计划也跟着写成 `cw/_plan.md`。原来只认恰好等于
    "_plan.md" 的路径 —— 于是那次计划落到共享名,没隔离,检查点也读不到。
    """
    workspace.set_plan_session("c7a766cf2f0d")
    got = workspace.resolve("cw/_plan.md")
    assert got.endswith(os.path.join("cw", "_plan_c7a766cf.md")), got


def test_plan_subdir_keeps_directory():
    """重定向只改文件名,不打乱模型自己建的目录结构。"""
    workspace.set_plan_session("abcd1234")
    got = workspace.resolve("a/b/c/_plan.md")
    assert got.endswith(os.path.join("a", "b", "c", "_plan_abcd1234.md")), got


@pytest.mark.parametrize("p", ["cw/render.py", "sub/_plan.md.bak", "sub/my_plan.md",
                               "sub/_plan_abc.md", "_plan.md.bak"])
def test_non_plan_files_in_subdir_untouched(tmp_path, p):
    """只有文件名恰好是 _plan.md 才动 —— 其余一律原样。"""
    workspace.set_plan_session("abcd1234")
    assert workspace.resolve(p) == os.path.join(str(tmp_path), p), p

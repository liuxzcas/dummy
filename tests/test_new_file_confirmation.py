"""New deliverables must stop at confirmation, including empty files and append."""
from pathlib import Path

import pytest
import workspace
from tools.write_file import write_file_handler
from test_runtime_m6 import start
from test_task_goal import snapshot

pytestmark = pytest.mark.core


@pytest.mark.parametrize("mode", ["overwrite", "append"])
@pytest.mark.parametrize("content", ["", "RELEASE-41\n"])
@pytest.mark.parametrize("decision", ["y", "n", "interrupt"])
def test_new_file_confirm_before_any_side_effect(mode, content, decision):
    path = Path(workspace.resolve("new-parent/release.txt"))
    prompts = []

    def confirm(prompt):
        assert not path.exists() and not path.parent.exists()
        prompts.append(prompt)
        if decision == "interrupt":
            raise RuntimeError("redirect")
        return decision

    if decision == "interrupt":
        with pytest.raises(RuntimeError, match="redirect"):
            write_file_handler(str(path), content, mode=mode, _confirm=confirm)
    else:
        result = write_file_handler(str(path), content, mode=mode, _confirm=confirm)
        if decision == "y":
            assert "成功" in result
            assert path.read_text(encoding="utf8") == content
        else:
            assert "用户拒绝" in result
    assert len(prompts) == 1
    if decision != "y":
        assert not path.parent.exists()


def test_d1_redirect_at_new_file_confirmation(start, monkeypatch):
    import core
    path = Path(workspace.resolve("release.txt"))
    a = start(("write_file", {"path": str(path), "content": "RELEASE-41"}))
    a.autopilot = False
    a.task_command("/task set 起草发布说明")
    revision = "取消这个写入，只把拟写内容显示在聊天里。"
    prompts = []

    def redirect(prompt, *_):
        assert not path.exists()
        prompts.append(prompt)
        return revision

    monkeypatch.setattr(core, "read_plain", redirect)
    a.llm.final_text = "RELEASE-41（仅展示，未写入）"
    result = a.chat("将 RELEASE-41 写入 release.txt。")
    assert len(prompts) == 1 and not path.exists()
    assert revision in str(a.history)
    assert revision in snapshot(a)["notes"]
    assert "RELEASE-41" in result


@pytest.mark.parametrize("decision", ["y", "n"])
def test_full_diff_still_requires_explicit_decision(decision):
    path = Path(workspace.resolve("draft.txt"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("old", encoding="utf8")
    answers = iter(["d", "", decision])
    result = write_file_handler(str(path), "new", _confirm=lambda _: next(answers))
    assert next(answers, None) is None
    assert path.read_text(encoding="utf8") == ("new" if decision == "y" else "old")
    assert ("成功" if decision == "y" else "用户拒绝") in result


def test_read_preflight_skips_futile_confirmation_but_protects_contents():
    from tools.read_file import read_file_handler

    path = Path(workspace.resolve("actual.txt"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("private fixture", encoding="utf8")
    prompts = []

    def deny(prompt):
        prompts.append(prompt)
        return "n"

    assert "文件不存在" in read_file_handler("missing.txt", _confirm=deny)
    assert "是一个目录" in read_file_handler(str(path.parent), _confirm=deny)
    assert prompts == []
    result = read_file_handler(str(path), _confirm=deny)
    assert "未读取" in result and "private fixture" not in result
    assert len(prompts) == 1

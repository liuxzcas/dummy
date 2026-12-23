"""B10. Local synthetic commands only, never contact an SSH server."""
import os
from unittest.mock import Mock

import pytest

from tools import terminal as t
from tools.registry import InterruptSignal, UncertainResult


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "_session_cwd", str(tmp_path))
    monkeypatch.setattr(t, "_cwd_file_path", lambda: str(tmp_path / "cwd.txt"))
    monkeypatch.setattr(t, "tasks", Mock())
    monkeypatch.setattr(t, "_lingering_note", lambda _: "")


@pytest.mark.parametrize("shell", list(t.available_shells()))
def test_native_command_and_output(shell, tmp_path):
    target = tmp_path / "中文 脚本.py"
    target.write_text("import sys\nprint(sys.argv[1])\nprint('错误🙂',file=sys.stderr)\nsys.exit(7)\n",
                      encoding="utf-8")
    python = "python" if os.name == "nt" else "python3"
    result = t.terminal_handler(f'{python} "中文 脚本.py" "参数 一🙂"', shell=shell)
    assert "参数 一🙂" in result and "错误🙂" in result, result
    assert "[STDERR]" in result and "[EXIT CODE: 7]" in result


@pytest.mark.parametrize("shell", list(t.available_shells()))
def test_native_cwd_and_builtin(shell, tmp_path):
    target = tmp_path / "中文 目录"
    target.mkdir()
    command = 'cd "中文 目录" && echo 中文🙂'
    if shell in ("pwsh", "powershell"):
        command = 'Set-Location "中文 目录"; Write-Output "中文🙂"'
    result = t.terminal_handler(command, shell=shell)
    assert "中文🙂" in result and "EXIT CODE" not in result, result
    assert os.path.samefile(t.current_directory(), target)


@pytest.mark.parametrize("event", ["normal", "timeout", "interrupt"])
def test_partial_decoding_once(monkeypatch, event):
    run = Mock(return_value=("  中文  ".encode("gbk"), "错误".encode("utf-16"), 7,
                             "bash", event == "timeout", event == "interrupt"))
    monkeypatch.setattr(t, "_run_shell", run)
    if event == "interrupt":
        with pytest.raises(InterruptSignal) as exc:
            t.terminal_handler("echo test")
        assert exc.value.phase == "running"
        result = exc.value.partial_output
    else:
        result = t.terminal_handler("echo test")
        assert isinstance(result, UncertainResult) == (event == "timeout")
        assert ("[EXIT CODE: 7]" in result) == (event == "normal")
    assert "  中文  " in result and "[STDERR]\n错误" in result
    assert "推断" in result
    run.assert_called_once()


def test_invalid_bytes_and_explicit_hint():
    assert "偏移 3" in t._decode_and_clean(b"abc\xff")
    assert r"\xff" in t._decode_and_clean(b"abc\xff")
    assert t._decode_and_clean(b"\xc2\xa9", "gbk") == "漏"
    assert t._decode_and_clean(b"\xc2\xa9") == "©"
    assert t._decode_and_clean("繁體".encode("big5"), "big5") == "繁體"
    assert "已含替换字符" in t._decode_and_clean("a�".encode())


def test_ssh_is_not_rewritten():
    command = """ssh example.invalid 'printf "%s" "/远端 目录"'"""
    argv, env = t._launch(command, ("git-bash", "bash"))
    assert argv[-1] == command and env["MSYS2_ARG_CONV_EXCL"] == "*"


@pytest.mark.parametrize("shell", ["bash", "sh", "zsh"])
def test_posix_command_transport(shell):
    script = """printf '%s' '中文 $x "text"'"""
    argv, env = t._launch(script, (shell, "/bin/" + shell))
    assert argv[0] == "/bin/" + shell and argv[-1] == script
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_unavailable_and_cancel_never_start(monkeypatch):
    run = Mock(side_effect=AssertionError("unexpected execution"))
    monkeypatch.setattr(t, "_run_shell", run)
    assert "未执行" in t.terminal_handler("echo example", shell="unavailable")
    assert "未执行" in t.terminal_handler("echo example", output_encoding="bogus")
    assert "取消" in t.terminal_handler("echo example", _confirm=lambda _: "n")
    assert "拒绝执行" in t.terminal_handler("git push --force")
    run.assert_not_called()


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_wide_output_without_bom(encoding):
    text = "result 中文\r\n"
    assert t._decode_and_clean(text.encode(encoding)).endswith(text)


def test_registry_reports_actual_choices():
    from tools import create_default_registry
    schema = next(d["function"] for d in create_default_registry().get_tool_definitions()
                  if d["function"]["name"] == "terminal")
    shells = list(t.available_shells())
    assert schema["parameters"]["required"] == ["command"]
    assert schema["parameters"]["properties"]["shell"]["enum"] == ["auto", *shells]
    assert "默认 " + shells[0] in schema["description"]


@pytest.mark.parametrize("shell", list(t.available_shells()))
def test_shell_literal_characters(shell):
    command = "echo '甲 & $x ! 乙'"
    if shell == "cmd":
        command = 'echo "甲 & $x ! 乙"'
    result = t.terminal_handler(command, shell=shell)
    assert "甲 & $x ! 乙" in result and "EXIT CODE" not in result, result


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_gbk_diagnostic_and_exact_payload(monkeypatch, stream):
    raw = "中文".encode("gbk")
    out, err = (raw, b"") if stream == "stdout" else (b"ok", raw)
    run = Mock(return_value=(out, err, 7, "git-bash", False, False))
    monkeypatch.setattr(t, "_run_shell", run)
    monkeypatch.setattr(t.locale, "getpreferredencoding", lambda _: "cp936")
    result = t.terminal_handler("echo fixture")
    lines = result.splitlines()
    assert lines[-3:] == ["[编码推断 GB18030，未确认]", "中文", "[EXIT CODE: 7]"]
    if stream == "stderr":
        assert lines[1:3] == ["ok", "[STDERR]"]
    run.assert_called_once()


def test_local_ssh_argument_roundtrip_without_network(monkeypatch, tmp_path):
    if "git-bash" not in t.available_shells():
        pytest.skip("Git Bash only")
    # 本地函数代替客户端，不发起连接。
    command = """ssh() { printf '%s' "$2"; }; ssh dummy 'echo "/远端 目录"'"""
    result = t.terminal_handler(command, shell="git-bash")
    assert result.endswith('echo "/远端 目录"')


@pytest.mark.parametrize("platform,has_bash,expected", [
    ("linux", True, "bash"), ("darwin", True, "bash"), ("linux", False, "sh"),
    ("win32", False, "cmd"), ("win32", True, "git-bash"),
])
def test_host_defaults(platform, has_bash, expected, monkeypatch):
    # 仅替换 terminal 模块的 OS 视图，不改变 pytest 自己的路径实现。
    host = Mock(wraps=os)
    host.name = "nt" if platform == "win32" else "posix"
    host.environ = {}
    host.path = os.path
    monkeypatch.setattr(t, "os", host)
    monkeypatch.setattr(t, "_find_bash", lambda: "/bin/bash" if has_bash else None)
    monkeypatch.setattr(t.shutil, "which", lambda name: "/bin/zsh" if name == "zsh" else None)
    choices = t.available_shells()
    assert next(iter(choices)) == expected
    if platform == "darwin":
        assert choices["zsh"] == "/bin/zsh"


def test_mixed_pipe_encodings_and_explicit_override(monkeypatch):
    run = Mock(return_value=(b"\xc2\xa9", "错误".encode("utf-16"), 0, "bash", False, False))
    monkeypatch.setattr(t, "_run_shell", run)
    result = t.terminal_handler("echo fixture", output_encoding="GBK")
    assert result.endswith("\n漏\n[STDERR]\n错误")
    run.assert_called_once()

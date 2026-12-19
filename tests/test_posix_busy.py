"""Linux PTY integration. No credentials, model access or real stdin required."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux PTY")


def test_busy_tty_handoff_and_restore():
    # A separate session owns the PTY so no test modifies the runner's terminal.
    script = r"""
import fcntl, io, os, pty, sys, termios, threading, time
from input_source import PosixBusyReader, BusyInput

master, slave = pty.openpty()
os.setsid()
fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
sys.stdin = os.fdopen(os.dup(slave), encoding="utf8")
attrs = termios.tcgetattr(slave)
flags = fcntl.fcntl(slave, fcntl.F_GETFL)
busy = BusyInput()
received = []
condition = threading.Condition()

def echo(text):
    with condition:
        received.append(text)
        condition.notify_all()

def feed(line):
    with condition:
        n = len(received)
        os.write(master, (line + "\r").encode())
        assert condition.wait_for(lambda: len(received) > n, timeout=2), received
        return received[-1]

reader = PosixBusyReader(busy.submit, echo)
for i in range(3):
    busy.begin(str(i))
    assert reader.start()
    try:
        assert "当前阶段" in feed("/status")
        assert "已收到补充" in feed("中文说明")
        reader.pause()
        os.write(master, b"yes\n")
        time.sleep(.05)
        assert os.read(slave, 100) == b"yes\n"
        reader.resume()
        assert "已限制后续派发" in feed("、p")
        assert busy.stopped()
        assert "暂存" in feed("改用乙名单")
        assert "已限制后续派发" in feed("/p")
    finally:
        reader.close()
        busy.finish()
    assert busy.pending(str(i)) == ["中文说明", "改用乙名单"]
    assert termios.tcgetattr(slave) == attrs
    assert fcntl.fcntl(slave, fcntl.F_GETFL) == flags
    assert not any(t.name == "busy-tty" for t in threading.enumerate())
    os.write(master, b"next\n")
    assert os.read(slave, 100) == b"next\n"
read_fd, write_fd = os.pipe()
sys.stdin = os.fdopen(read_fd, encoding="utf8")
os.write(write_fd, b"piped input\n")
assert not reader.start()
assert sys.stdin.readline() == "piped input\n"
os.close(write_fd)
sys.stdin = io.StringIO()
assert not reader.start()
"""
    completed = subprocess.run([sys.executable, "-c", script],
                               cwd=Path(__file__).resolve().parents[1],
                               capture_output=True, timeout=15)
    assert completed.returncode == 0, completed.stderr.decode(errors="replace")


def test_posix_sh_fallback_keeps_exit_status_and_directory(tmp_path, monkeypatch):
    from tools import terminal
    monkeypatch.setattr(terminal, "_find_bash", lambda: None)
    monkeypatch.setattr(terminal, "_session_cwd", str(tmp_path))
    monkeypatch.setattr(terminal, "_cwd_file_path", lambda: str(tmp_path / "cwd.txt"))
    (tmp_path / "sub").mkdir()
    result = terminal.terminal_handler("cd sub && false", on_poll=lambda: False)
    assert "[EXIT CODE: 1]" in result
    assert terminal._session_cwd == str(tmp_path / "sub")
    assert not (tmp_path / "nul").exists()


@pytest.mark.parametrize("phase", ["model", "terminal"])
def test_linux_agent_stop_during_real_wait(phase, tmp_path):
    """在独立控制终端上驱动真实 chat 和终端探针。只替换模型请求。"""
    script = r"""
import fcntl, os, pty, sys, termios, threading, time
master, slave = pty.openpty()
os.setsid()
fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
sys.stdin = os.fdopen(os.dup(slave), encoding="utf8")
attrs = termios.tcgetattr(slave)
sys.path.insert(0, "tests")
from conftest import ScriptedLLM, pairing_ok
import core
from tools import create_default_registry
from session_store import SessionStore, INTERRUPTED_TEXT
phase, tmp = sys.argv[1:]
entered, ack = threading.Event(), threading.Event()
marker = os.path.join(tmp, "started")
cmd = 'echo partial; touch "' + marker + '"; sleep 12'
llm = ScriptedLLM([("terminal", {"command": cmd})])
old_chat = llm.chat
def chat(**kwargs):
    if kwargs.get("tools") and phase == "model":
        entered.set()
        assert ack.wait(4)
    return old_chat(**kwargs)
llm.chat = chat
agent = core.DummyAgent(llm, create_default_registry(),
                         session_store=SessionStore(os.path.join(tmp, "db")),
                         log_dir=tmp)
agent.autopilot = True
agent.memory_extractor.log_path = os.path.join(tmp, "memory.jsonl")
assert agent.busy_input_available
def echo(text):
    if "已限制后续派发" in text:
        ack.set()
agent._interrupt_listener._posix.echo = echo
def submit():
    if phase == "model":
        assert entered.wait(4)
    else:
        deadline = time.monotonic()+5
        while not os.path.exists(marker) and time.monotonic() < deadline:
            time.sleep(.02)
        assert os.path.exists(marker)
    os.write(master, "/status\n补充内容\n/p\n".encode())
sender = threading.Thread(target=submit)
sender.start()
start = time.monotonic()
assert agent.chat("test") == INTERRUPTED_TEXT
sender.join()
assert ack.is_set() and time.monotonic()-start < 9
assert agent.pending_input() == ["补充内容"]
assert os.path.exists(marker) == (phase == "terminal")
assert pairing_ok(agent.history)[0]
result, = [m["content"] for m in agent.history if m["role"]=="tool"]
if phase == "terminal":
    assert result.startswith("[结果未知]") and "partial" in result, result
else:
    assert result.startswith("[未执行]"), result
assert attrs == termios.tcgetattr(slave)
assert not any(t.name == "busy-tty" for t in threading.enumerate())
"""
    env = os.environ.copy()
    env.pop("DUMMY_NO_INTERRUPT_LISTENER", None)
    result = subprocess.run([sys.executable, "-c", script, phase, str(tmp_path)],
                            cwd=Path(__file__).resolve().parents[1], env=env,
                            capture_output=True, timeout=24)
    assert result.returncode == 0, result.stderr.decode(errors="replace")

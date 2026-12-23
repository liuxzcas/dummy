"""Offline real Windows console probe; optional pywinpty, no network/model service."""
import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

pytestmark = [pytest.mark.core, pytest.mark.skipif(os.name != "nt", reason="Windows console")]


@pytest.mark.parametrize("cancel", [False, True])
def test_busy_console_after_foreground_prompt(tmp_path, cancel):
    winpty = pytest.importorskip("winpty")
    root = Path(__file__).resolve().parents[1]
    child = tmp_path / "probe.py"
    child.write_text(f'''
import os, sys, time, json, socket
from pathlib import Path
sys.path[:0] = [{str(root)!r}, {str(root / 'tests')!r}]
os.environ.pop("DUMMY_NO_INTERRUPT_LISTENER", None)
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
connect = socket.socket.connect
def offline(sock, address):
    if address[0] not in ("127.0.0.1", "::1"):
        raise AssertionError("external network forbidden")
    return connect(sock, address)
socket.socket.connect = offline
import core, workspace
from session_store import SessionStore
from tools import create_default_registry
from conftest import ScriptedLLM
from input_layer import read_plain
workspace.GARAGE_DIR = str(Path.cwd() / "garage")
model = ScriptedLLM(bypass_text="[]")
original = model.chat
def delayed(**kw):
    if kw.get("tools") and not Path("release").exists():
        print("MODEL_WAIT", flush=True)
        deadline = time.monotonic() + 20
        while not Path("release").exists():
            if time.monotonic() > deadline:
                raise RuntimeError("probe release timeout")
            time.sleep(.02)
    return original(**kw)
model.chat = delayed
a = core.DummyAgent(model, create_default_registry(),
                    session_store=SessionStore("session.db"), log_dir=str(Path.cwd()))
a.memory_extractor.log_path = str(Path.cwd() / "memory.jsonl")
text = read_plain("PROBE_INPUT> ", a)
a.chat(text)
Path("result.json").write_text(json.dumps({{"history": a.history,
    "inbox": a._input_source.busy.pending(a._inbox_key()),
    "buffer": a._interrupt_listener._buffer}}, ensure_ascii=False), encoding="utf8")
a._interrupt_listener._stop = True
print("PROBE_DONE", flush=True)
''', encoding="utf8")
    proc = winpty.PtyProcess.spawn([sys.executable, "-X", "utf8", str(child)], cwd=str(tmp_path))
    chunks = []

    def read():
        try:
            while True:
                chunks.append(proc.read())
        except EOFError:
            pass

    reader = threading.Thread(target=read, daemon=True)
    reader.start()

    def wait(text):
        deadline = time.monotonic() + 15
        while text not in "".join(chunks):
            assert time.monotonic() < deadline, "".join(chunks)[-3000:]
            time.sleep(.02)

    def send(text):
        proc.write(text)
        time.sleep(.3)
        proc.write("\r")

    try:
        wait("PROBE_INPUT>")
        time.sleep(.5)
        send("拟定七段计划，先不要写文件。")
        wait("MODEL_WAIT")
        send("/status")
        wait("当前阶段")
        send("缩成三条，每条最多二十字。")
        wait("已收到补充")
        if cancel:
            send("/cancel")
            wait("已保存取消决定")
        send("/continue")
        wait("已暂存到 /inbox")
        (tmp_path / "release").touch()
        wait("PROBE_DONE")
        data = json.loads((tmp_path / "result.json").read_text(encoding="utf8"))
        if cancel:
            assert data["inbox"] == ["缩成三条，每条最多二十字。", "/continue"]
        else:
            assert "缩成三条，每条最多二十字。" in str(data["history"])
            assert data["inbox"] == ["/continue"]
        assert data["buffer"] == ""
    finally:
        (tmp_path / "release").touch()
        reader.join(5)
        if proc.isalive():
            proc.terminate(force=True)  # Offline child only; never a paid request.
        (tmp_path / "console.txt").write_text("".join(chunks), encoding="utf8")

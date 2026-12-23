"""Host defaults and on-disk invariants for ordinary write_file calls."""
import os
import stat
from pathlib import Path
from unittest.mock import Mock

import pytest

from tools import write_file


def write(path, content, mode="overwrite"):
    return write_file.write_file_handler(str(path), content, mode=mode,
                                         line=2 if mode == "line" else None,
                                         old_string="true" if mode == "replace" else None,
                                         _confirm=lambda _: "y")


@pytest.mark.parametrize("host", ["\r\n", "\n"], ids=["windows", "linux-macos"])
@pytest.mark.parametrize("mode", ["overwrite", "append"])
def test_new_file_host_default(tmp_path, monkeypatch, host, mode):
    monkeypatch.setattr(os, "linesep", host)
    path = tmp_path / "中文 目录" / "新 文件.txt"
    result = write(path, "一\r\n二\n三", mode)
    assert "成功" in result
    assert path.read_bytes() == host.join("一二三").encode()


@pytest.mark.parametrize("mode", ["append", "overwrite", "line"])
@pytest.mark.parametrize("ending", ["\r\n", "\n"])
def test_existing_format_wins(tmp_path, monkeypatch, mode, ending):
    monkeypatch.setattr(os, "linesep", "\n" if ending == "\r\n" else "\r\n")
    path = tmp_path / "source.txt"
    path.write_bytes(ending.join(["A", "B", ""]).encode())
    result = write(path, "C\r\nD\n", mode)
    prefix = {"overwrite": "", "append": "AB", "line": "A"}[mode]
    assert path.read_bytes() == ending.join([*prefix, "C", "D", ""]).encode()
    assert ("[换行 CRLF]" if ending == "\r\n" else "[换行 LF]") in result


def test_line_preserves_missing_final_newline(tmp_path):
    path = tmp_path / "last.txt"
    path.write_bytes(b"A\nB")
    write(path, "C", "line")
    assert path.read_bytes() == b"A\nC"
    write(path, "D\n", "line")
    assert path.read_bytes() == b"A\nD\n"


@pytest.mark.parametrize("bom,enc", [(b"\xfe\xff", "utf-16-be"), (b"\xff\xfe", "utf-16-le")])
def test_utf16_receipt(tmp_path, bom, enc):
    path = tmp_path / "source.txt"
    path.write_bytes(bom + "上\r\n".encode(enc))
    assert "[换行 CRLF]" in write(path, "新\n", "append")
    assert path.read_bytes() == bom + "上\r\n新\r\n".encode(enc)


@pytest.mark.skipif(os.name != "posix", reason="requires native POSIX permission bits")
@pytest.mark.parametrize("mode", ["append", "overwrite", "line", "replace"])
def test_posix_mode(tmp_path, mode):
    path = tmp_path / "run.sh"
    path.write_bytes(b"#!/bin/sh\ntrue\n")
    path.chmod(0o750)
    assert "成功" in write(path, "echo OK\n", mode)
    assert stat.S_IMODE(path.stat().st_mode) == 0o750


def test_failed_replace_keeps_original_and_unrelated_temp(tmp_path, monkeypatch):
    path = tmp_path / "file.txt"
    path.write_bytes(b"original")
    sibling = tmp_path / "file.txt.hermes-tmp"
    sibling.write_bytes(b"unrelated")

    before = set(tmp_path.iterdir())

    def fail_replace(source, target):
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", fail_replace)
    assert "[错误]" in write(path, "new")
    assert path.read_bytes() == b"original"
    assert sibling.read_bytes() == b"unrelated"
    assert set(tmp_path.iterdir()) == before


def test_native_default_and_relative_path():
    garage = Path(write_file.workspace.ensure())
    result = write("示例 文件.txt", "a\r\nb\n")
    assert "成功" in result
    assert (garage / "示例 文件.txt").read_bytes() == ("a" + os.linesep + "b" + os.linesep).encode()


def test_posix_permission_copy_before_replace(tmp_path, monkeypatch):
    path = tmp_path / "script.sh"
    path.write_bytes(b"old\n")
    host = Mock(wraps=os, name="posix_host")
    host.name = "posix"
    host.path = os.path
    host.lstat.return_value = Mock(st_mode=stat.S_IFREG | 0o750)
    host.fchmod = Mock()
    monkeypatch.setattr(write_file, "os", host)

    def replace(source, target):
        host.fchmod.assert_called_once()
        assert host.fchmod.call_args.args[1] == 0o750
        assert Path(source).parent == path.parent
        os.replace(source, target)

    host.replace.side_effect = replace
    assert "成功" in write(path, "new\n")
    assert path.read_bytes() == b"new\n"

"""Memory Subsystem 门面（memory_subsystem.py）的独立测试 —— MIG-4.5。

**不启动 DummyAgent**（不 import core）：直接用 SessionStore + 一个假 LLM，
证明「Memory 可以独立开发/测试」——
SDD: A1.5-IF2-5 / A1.5-IF2-6。
"""

import os

import pytest

from memory_subsystem import MemoryQuery, MemorySubsystem
from session_store import SessionStore

pytestmark = pytest.mark.fast


def make_store(tmp_path):
    return SessionStore(os.path.join(tmp_path, "ms.db"))


def test_retrieve_finds_memory_and_returns_structure(tmp_path):
    """门面 retrieve：只返回结构化（sel/hist_lines/mems_count），不拼 prompt 文本。"""
    store = make_store(tmp_path)
    store.add_memory("s1", "前端框架用 Vue", "项目", 0.9)
    ms = MemorySubsystem(store)
    res = ms.retrieve(MemoryQuery(query="前端框架"))
    assert res["sel"].picked, "应当召回命中"
    assert res["mems_count"] == 1
    assert "hist_lines" in res
    # 结构化结果里**没有** prompt 文本（"已知事实(记忆):" 是适配层拼的）
    assert "已知事实(记忆):" not in str(res["sel"].picked[0].fact)


def test_retrieve_excludes_already_in_context(tmp_path):
    """MemoryQuery.exclude_* ：调用方说「这段已在上下文里」→ 不再返回。

    SDD: A1.6-TC-N7 ④
    """
    store = make_store(tmp_path)
    sid = store.create_session()
    store.save_history(sid, [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "数据库名定为 mydb"},
    ])
    ms = MemorySubsystem(store)
    # 不过滤 → 能搜到
    q0 = MemoryQuery(query="数据库名叫什么?")
    lines0, _ = ms._history_evidence(q0, store=store, memory_extractor=_StubExpander(["数据库名"]))
    assert "mydb" in "".join(lines0)
    # 传 exclude（同 session + max_seq=2）→ 被排除
    q1 = MemoryQuery(query="数据库名叫什么?", exclude_session_id=sid, exclude_max_seq=2)
    lines1, omitted = ms._history_evidence(q1, store=store, memory_extractor=_StubExpander(["数据库名"]))
    assert "mydb" not in "".join(lines1)
    assert omitted >= 1


class _StubExpander:
    """最小 expander（避开 LLM）。"""

    def __init__(self, terms):
        self.terms = terms

    def expand_query(self, q):
        return self.terms


def test_ingest_returns_counts(tmp_path):
    """门面 ingest：透传 extract_from_history 的 (n, conflicts) 计数。"""
    store = make_store(tmp_path)
    ms = MemorySubsystem(store, memory_extractor=_StubExtractor((2, 1)))
    n, c = ms.ingest([{"role": "user", "content": "x"}], "s1")
    assert (n, c) == (2, 1)


class _StubExtractor:
    def __init__(self, ret):
        self.ret = ret

    def extract_from_history(self, history, session_id):
        return self.ret


def test_facade_does_not_import_core():
    """门面 / 记忆模块**不得 import core**（解耦方案 §4.3 的守卫 —— MIG-4.7 会正式加）。"""
    import ast
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent
    for name in ("memory_subsystem.py", "memory.py", "memory_select.py",
                 "confidence.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    assert a.name != "core", f"{name} 不得 import core"
            elif isinstance(node, ast.ImportFrom):
                assert node.module != "core", f"{name} 不得 from core import"

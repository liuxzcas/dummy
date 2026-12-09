"""
tests/test_tokenize_search.py — 中文分词检索(2026-12-07)

============ 为什么 ============
SQLite FTS5 的 trigram 分词器最小匹配单位是 3 个字符,中文 2 字词
(晋升/唤醒/教案/分页)全部搜不到。实测 34 条真实记忆上,
16 个自然提问的命中率是 **0%** —— 记忆系统一直在空转。

改成 jieba 分词后:索引存词序列、查询也分词,命中率 100%。

本文件锁住四件事:
1. 分词本身正确(中文切词、英文保留、型号不拆)
2. 2 字词能搜到(这是改动的核心动机)
3. snippet 还原成原文(不带分词产生的空格)
4. jieba 不可用时降级不崩溃
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import text_tokenize  # noqa: E402
from session_store import SessionStore  # noqa: E402

pytestmark = pytest.mark.core


@pytest.fixture()
def store(tmp_path):
    return SessionStore(db_path=str(tmp_path / "t.db"))


def _seed(store, texts, sid=None):
    sid = sid or store.create_session()
    hist = [{"role": "system", "content": "sys"}]
    hist += [{"role": "user", "content": t} for t in texts]
    store.save_history(sid, hist)
    return sid


# ---------------------------------------------------------------- 分词
def test_tokenize_splits_chinese_words():
    """中文切成完整词,不是按字切。"""
    out = text_tokenize.tokenize("职业等级怎么晋升")
    assert "职业" in out and "等级" in out and "晋升" in out
    assert " " in out


def test_tokenize_keeps_english_intact():
    """英文单词完整保留,不被 jieba 拆碎。"""
    out = text_tokenize.tokenize("用 pytest 跑测试")
    assert "pytest" in out.split()


def test_tokenize_keeps_model_code():
    """型号/标识符不拆(实测 '亚龙YL-R1B' 切成 亚龙 + YL-R1B)。"""
    out = text_tokenize.tokenize("亚龙YL-R1B 服务机器人")
    parts = out.split()
    assert "YL-R1B" in parts
    assert "亚龙" in parts


def test_tokenize_empty_safe():
    assert text_tokenize.tokenize("") == ""
    assert text_tokenize.tokenize(None) == ""


# ---------------------------------------------------------------- 检索
def test_two_char_word_searchable(store):
    """**核心断言**:2 字词必须能搜到。

    这是整个改动的动机 —— trigram 下 '晋升' '唤醒' 一律 0 命中。
    """
    _seed(store, ["赛项前五名可以晋升技师等级"])
    hits = store.search("晋升")
    assert hits, "2 字词'晋升'必须能搜到"


def test_two_char_word_in_long_query(store):
    """长句里的 2 字词也要能命中(不只是单独查)。"""
    _seed(store, ["电脑每天半夜自己唤醒，查了半天是睡眠定时器"])
    hits = store.search("电脑为什么自己唤醒")
    assert hits, "长句里的'唤醒'必须能命中"


def test_chinese_long_query_not_phrase_locked(store):
    """长中文查询不再被当成整段短语(旧实现要求逐字连续出现)。"""
    _seed(store, ["单片机 32 份教案按课逐份拆分，文件名沿用已有习惯"])
    hits = store.search("单片机教案怎么拆")
    assert hits, "长查询必须能命中,不能被短语匹配锁死"


def test_english_still_works(store):
    """英文检索不受影响。"""
    _seed(store, ["The archive search is word level precise"])
    assert store.search("search")


# ---------------------------------------------------------------- snippet
def test_snippet_restored_to_original(store):
    """snippet 要还原成原文 —— 不能带分词产生的空格。"""
    _seed(store, ["我们讨论过上下文压缩模块的设计"])
    hits = store.search("压缩")
    assert hits
    assert "上下文压缩模块" in hits[0]["snippet"], hits[0]["snippet"]


def test_snippet_has_no_tokenizer_spaces(store):
    """还原后的 snippet 不该出现中文之间的空格。"""
    _seed(store, ["教案模板共有四个表格结构"])
    hits = store.search("教案模板")
    assert hits
    snip = hits[0]["snippet"]
    assert "教 案" not in snip and "模 板" not in snip, snip


def test_no_internal_field_leaks(store):
    """内部标记 _table 不能出现在返回结果里。"""
    _seed(store, ["测试框架用 pytest"])
    hits = store.search("pytest")
    assert hits
    assert "_table" not in hits[0]


def test_restore_snippets_isolated_by_session_id(store):
    """不同会话相同 sequence 的中文消息回表还原 snippet 不能串文。

    messages.sequence 在每个会话内独立从 1 计数；若回表漏传 session_id，
    检索命中一会话时会被另一会话同序号的消息正文覆盖。
    """
    sid_a = _seed(store, ["会话甲的专属内容：咖啡豆烘焙曲线"])
    sid_b = _seed(store, ["会话乙的专属内容：新能源汽车电池"])

    hits_a = store.search("烘焙曲线", source="message")
    assert len(hits_a) == 1
    assert hits_a[0]["session_id"] == sid_a
    assert "咖啡豆烘焙曲线" in hits_a[0]["snippet"]
    assert "新能源汽车" not in hits_a[0]["snippet"]

    hits_b = store.search("电池", source="message")
    assert len(hits_b) == 1
    assert hits_b[0]["session_id"] == sid_b
    assert "新能源汽车电池" in hits_b[0]["snippet"]
    assert "咖啡豆" not in hits_b[0]["snippet"]


# ---------------------------------------------------------------- 降级
def test_degrades_without_jieba(monkeypatch):
    """jieba 不可用时返回原文,不崩溃。"""
    monkeypatch.setattr(text_tokenize, "_jieba", None)
    monkeypatch.setattr(text_tokenize, "_jieba_checked", True)
    text_tokenize.tokenize.cache_clear()      # 缓存里可能有 jieba 正常时的结果
    out = text_tokenize.tokenize("职业等级怎么晋升")
    assert out == "职业等级怎么晋升"
    assert text_tokenize.available() is False
    text_tokenize.tokenize.cache_clear()      # 别把降级结果留给后续用例


def test_available_reports_true_when_installed():
    """装了 jieba 时 available() 应为 True(本机环境断言)。"""
    assert text_tokenize.available() is True

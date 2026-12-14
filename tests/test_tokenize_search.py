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

# ============================================================
# 英文标识符 dual 输出(2026-12-14)
# ============================================================
class TestEnglishDualOutput:
    """驼峰标识符:原文 + 拆开副本都要出现在 tokenize() 的输出里。

    ============ 为什么 ============
    porter 分词器只把非字母数字当分隔符 —— 下划线/连字符能切(所以
    `read_file` / `YL-R1B` 本来就能子词查),**驼峰不能**:
    `HiberbootEnabled` 整体一个 token(`hiberbooten`),查 `Hiberboot`
    或 `Enabled` 都是 0 条。

    实测(标准库 167 文件 / 13 万行 / 217 个查询):
        现状 porter          R@5 = 0.373
        trigram 双索引       R@5 = 0.567
        dual(原文+拆开都写)  R@5 = 0.700   ← 选它
    完整标识符查询不受影响(0.893 → 0.897)。
    """

    def test_camel_case_both_parts_present(self):
        """**核心断言**:原文和拆开的子词都在输出里。"""
        out = text_tokenize.tokenize("HiberbootEnabled")
        parts = out.split()
        assert "HiberbootEnabled" in parts, "原文丢了 —— 完整标识符会查不到"
        assert "Hiberboot" in parts and "Enabled" in parts, "子词没拆出来"

    def test_http_prefix_uppercase_run(self):
        """大写串 + 小写:`HTTPServer` → HTTP / Server。"""
        out = text_tokenize.tokenize("HTTPServer").split()
        assert "HTTP" in out and "Server" in out
        assert "HTTPServer" in out

    def test_lowercase_first_camel(self):
        """小写开头:`getHTTPResponseCode` → get / HTTP / Response / Code。"""
        out = text_tokenize.tokenize("getHTTPResponseCode").split()
        for w in ("get", "HTTP", "Response", "Code", "getHTTPResponseCode"):
            assert w in out, f"缺 {w}"

    def test_digits_are_not_split(self):
        """**数字不拆** —— 第一版拆了,把 YL-R1B 切成 YL-R 1 B。

        标准库 583 个含数字的标识符里 65% 数字在中间
        (BOM_UTF16 / AF_INET6 / BININT1 / ROS2) ——
        拆了只产生 1/2/3 这类无意义 token,收益远不及噪声。
        """
        for s in ("YL-R1B", "R1B", "A1B2", "ROS2", "power64", "BININT1"):
            parts = text_tokenize.tokenize(s).split()
            assert s in parts, f"{s} 的原文丢失"
            # 不应出现把数字剥出来的单字符 token(1 / 2)
            assert parts == [s], f"{s} 被拆了: {parts}"

    def test_snake_case_not_split_again(self):
        """下划线本来 porter 就能切 —— 不重复拆(避免产生重复 token)。"""
        parts = text_tokenize.tokenize("read_file").split()
        assert parts == ["read_file"], f"下划线被多拆了: {parts}"

    def test_plain_english_word_untouched(self):
        """普通单词:无驼峰 → 输出只一个 token。"""
        assert text_tokenize.tokenize("pytest").split() == ["pytest"]
        assert text_tokenize.tokenize("python").split() == ["python"]

    def test_chinese_part_unaffected(self):
        """中文分词不受影响。"""
        out = text_tokenize.tokenize("快速启动已开启 HiberbootEnabled")
        parts = out.split()
        assert "快速" in parts and "启动" in parts
        assert "HiberbootEnabled" in parts and "Hiberboot" in parts


class TestSplitIdentifier:
    """`split_identifier` 的单元测试(纯函数)。"""

    def test_returns_list_with_original_when_no_boundary(self):
        assert text_tokenize.split_identifier("plainword") == ["plainword"]
        assert text_tokenize.split_identifier("read_file") == ["read_file"]
        assert text_tokenize.split_identifier("YL-R1B") == ["YL-R1B"]

    def test_splits_camel(self):
        assert text_tokenize.split_identifier("HiberbootEnabled") == [
            "Hiberboot", "Enabled"]

    def test_splits_acronym_boundary(self):
        assert text_tokenize.split_identifier("HTTPServer") == ["HTTP", "Server"]

    def test_splits_multiple(self):
        assert text_tokenize.split_identifier("getHTTPResponseCode") == [
            "get", "HTTP", "Response", "Code"]

    def test_empty_input_safe(self):
        assert text_tokenize.split_identifier("") == [""]


class TestCamelSubstringSearchable:
    """端到端:重建索引后,驼峰子词真的能查到了。"""

    def test_subword_hits_after_rebuild(self, store, monkeypatch):
        """写一条含驼峰的记录 → 重建 → 子词能命中。

        这是 dual 的最终目的 —— 之前 `Hiberboot` 查 `HiberbootEnabled`
        永远是 0 条。
        """
        import session_store as ss
        store.add_memory("s1", "快速启动已开启（HiberbootEnabled = 1）")
        store.rebuild_search_index()

        hits = store.search("Hiberboot", source="memory", limit=5)
        assert hits, "驼峰子词 Hiberboot 仍查不到"
        hits2 = store.search("Enabled", source="memory", limit=5)
        assert hits2, "驼峰子词 Enabled 仍查不到"

    def test_full_identifier_still_searchable(self, store):
        """完整标识符也不能丢(这是 dual 里"原文"那份的作用)。"""
        store.add_memory("s1", "快速启动已开启（HiberbootEnabled = 1）")
        store.rebuild_search_index()
        hits = store.search("HiberbootEnabled", source="memory", limit=5)
        assert hits, "完整标识符查不到了 —— dual 的原文部分丢了"

    def test_chinese_unaffected_by_dual(self, store):
        """中文 2 字词仍然可查(jieba 场景不能被 dual 弄坏)。"""
        store.add_memory("s1", "教案第二页的版式规格")
        store.rebuild_search_index()
        assert store.search("教案", source="memory", limit=5)
        assert store.search("版式", source="memory", limit=5)

class TestTokenizeVersionRebuild:
    """分词规则变了 → 索引必须重建(2026-12-14 加)。

    ============ 为什么需要 ============
    ensure_search_index() 原来的三条判据(无快照 / 行数快照不一致 / fts_dirty=1)
    **全都检测不到 tokenize() 规则变化** —— 源文本的行数没变、内容也没变,
    只是索引里存的 token 不再是新规则下的产物。

    实例:英文段 dual 输出上线后,老索引里 HiberbootEnabled 仍是
    一个 token,查 Hiberboot 永远 0 条。我在当前库手工 rebuild 过,
    但**任何别的库(旧库 / 克隆 / 别台机器)**都会静默过期。

    修法:meta 里记 fts_tokenize_version,不等就重建。
    """

    def test_stale_version_triggers_rebuild(self, tmp_path):
        """**核心断言**:老索引(无版本号) + 新代码 → 自动重建。"""
        import sqlite3
        db = str(tmp_path / "old.db")
        store = SessionStore(db_path=db)
        store.add_memory("s1", "快速启动已开启（HiberbootEnabled = 1）")
        store.rebuild_search_index()

        # 模拟「旧版代码建的」:fts_zh 是旧 token + 没有版本号
        c = sqlite3.connect(db)
        c.execute("UPDATE fts_zh SET content = '快速 启动 已 开启 HiberbootEnabled = 1 ）' "
                  "WHERE content LIKE '%Hiberboot%'")
        c.execute("DELETE FROM meta WHERE k='fts_tokenize_version'")
        c.commit(); c.close()

        # 新 Store 实例(等价于新进程)
        store2 = SessionStore(db_path=db)
        hits = store2.search("Hiberboot", source="memory", limit=5)
        assert hits, "老索引没被重建 —— 驼峰子词仍查不到"
        # 版本号应被写回
        c = sqlite3.connect(db)
        v = c.execute("SELECT v FROM meta WHERE k='fts_tokenize_version'").fetchone()
        c.close()
        assert v and v[0] == str(text_tokenize.TOKENIZE_VERSION)

    def test_fresh_store_does_not_extra_rebuild(self, tmp_path):
        """**反面**:新库的增量写入已记版本号 → 第一次 search 不该再全量重建。

        （不记的话,新库第一次 search 会白做一次全量重建。）
        """
        db = str(tmp_path / "fresh.db")
        store = SessionStore(db_path=db)
        sid = store.create_session()
        store.save_history(sid, [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "你好"},
        ])
        # 增量写入应该已经记了版本号
        import sqlite3
        c = sqlite3.connect(db)
        v = c.execute("SELECT v FROM meta WHERE k='fts_tokenize_version'").fetchone()
        c.close()
        assert v and v[0] == str(text_tokenize.TOKENIZE_VERSION), \
            f"增量写入没记版本号: {v}"

    def test_version_constant_exists(self):
        """版本常量应存在且是整数。"""
        assert isinstance(text_tokenize.TOKENIZE_VERSION, int)
        assert text_tokenize.TOKENIZE_VERSION >= 1

    def test_rebuild_writes_version(self, store):
        """rebuild_search_index() 应写回版本号。"""
        import sqlite3
        store.rebuild_search_index()
        c = sqlite3.connect(store.db_path)
        v = c.execute("SELECT v FROM meta WHERE k='fts_tokenize_version'").fetchone()
        c.close()
        assert v and v[0] == str(text_tokenize.TOKENIZE_VERSION)


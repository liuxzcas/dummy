"""中文分词(2026-12-07)。

============ 为什么需要它 ============
SQLite FTS5 的 trigram 分词器**最小匹配单位是 3 个字符**。实测(34 条真实记忆):

    晋升(2字)   -> 0 条
    电脑(2字)   -> 0 条
    唤醒(2字)   -> 0 条
    教案(2字)   -> 0 条
    职业技能(4字) -> 2 条  ✅

中文里大量核心词就是 2 个字(晋升、唤醒、教案、分页、代理…),
trigram 一律搜不到 —— 这是 dummy 记忆检索"感觉没用"的直接原因:
baseline 在 16 个真实主题查询上命中率 **0%**。

============ 方案 ============
用 jieba 切成完整词,空格连接后交给 FTS5 的 porter 分词器(词级):

    "职业等级怎么晋升"  →  "职业 等级 怎么 晋升"
    "电脑为什么自己唤醒" →  "电脑 为什么 自己 唤醒"

实测(LoCoMo 中文 698 条纯文本查询):
    baseline(trigram)  R@5 = 0.050
    3 字滑窗            R@5 = 0.299
    jieba 分词          R@5 = 0.324   ← 最好
英文上同样可用(英文段不切分,保持原词),R@5 0.289 → 0.291。

============ 设计取舍 ============
· **缺 jieba 时自动降级**:返回原文不改动,索引行为退回 trigram。
  这样没装 jieba 的环境照常能跑,只是中文检索精度差。
· **按语言分段**:中文段用 jieba,英文/数字段原样保留,
  避免 jieba 把 "YL-R1B" 这类型号拆碎。
· **分词结果缓存**:同一个字符串可能被索引多次(重建索引时),
  用 lru_cache 省掉重复计算。
"""
import re
from functools import lru_cache

_jieba = None
_jieba_checked = False

# 中文字符段 / 英文数字段(含常见标识符字符) / 其余单字符
_SEG = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9_][A-Za-z0-9_.\-/\\:]*|[^\s]")


def _get_jieba():
    """惰性加载 jieba。不可用时返回 None(调用方降级)。"""
    global _jieba, _jieba_checked
    if not _jieba_checked:
        _jieba_checked = True
        try:
            import jieba
            jieba.setLogLevel(20)      # 关掉 "Building prefix dict" 之类的提示
            _jieba = jieba
        except ImportError:
            _jieba = None
    return _jieba


def available() -> bool:
    """jieba 是否可用 —— 测试和状态显示用。"""
    return _get_jieba() is not None


@lru_cache(maxsize=4096)
def tokenize(text: str) -> str:
    """把文本切成空格分隔的词序列,供 FTS5 词级索引。

    jieba 不可用时原样返回 —— 此时 fts_zh 的内容与原文一致,
    行为退回改之前的 trigram(降级但不报错)。
    """
    if not text:
        return ""
    jb = _get_jieba()
    if jb is None:
        return text

    out: list[str] = []
    for seg in _SEG.findall(text):
        if re.match(r"[\u4e00-\u9fff]", seg):
            out.extend(w for w in jb.cut(seg) if w.strip())
        else:
            out.append(seg)
    return " ".join(out)


def add_word(word: str, freq: int | None = None) -> bool:
    """补充自定义词(专业术语、型号名)。

    jieba 是通用词典,"亚龙YL-R1B""单片机"这类专名可能切错。
    调用方可以在启动时喂一批领域词。返回 False 表示 jieba 不可用。
    """
    jb = _get_jieba()
    if jb is None:
        return False
    jb.add_word(word, freq=freq) if freq else jb.add_word(word)
    tokenize.cache_clear()          # 词表变了,缓存失效
    return True

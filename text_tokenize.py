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

============ 英文标识符的 dual 输出(2026-12-14) ============
问题:porter 分词器只把非字母数字当分隔符 —— 下划线/连字符能切,
**驼峰不能**。所以 `HiberbootEnabled` 整体是一个 token
(`hiberbooten`),查 `Hiberboot` / `Enabled` 都是 0 条。

实测(标准库 167 文件 / 13 万行 / 217 个子词查询):
    现状 porter          R@5 = 0.373
    trigram 双索引       R@5 = 0.567
    dual(原文+拆开都写)  R@5 = 0.700   ← 选它
完整标识符查询不受影响(0.893 → 0.897),中文查询不受影响。

做法:英文段**原文 + 拆开副本**都输出。原文保住完整标识符精确匹配,
副本让子词也能命中。

    "HiberbootEnabled" → "Hiberboot Enabled HiberbootEnabled"
                          ^^^^^^^^^^^^^^^^^^ ^^^^^^^^^^^^^^^^^
                          拆开(子词可查)      原文(完整可查)

代价(实测):
    建索引  大规模 2.6×(但 dummy 的 37 条记忆库 0.02s → 0.01s,无感)
    查询    无差别(0.11ms)
    体积    2.07×(绝对量很小:0.1MB)
"""
import re
from functools import lru_cache

_jieba = None
_jieba_checked = False

# ============ 分词规则版本(2026-12-14) ============
# FTS 索引里存的是 tokenize() 的输出。**分词规则一变,索引就过期了** ——
# 但索引的内容和源文本的行数都没变,ensure_search_index() 的行数快照
# 检测不到。所以在 meta 里记这个版本号,不等就重建全量索引。
#
# 改 tokenize() 的**切分规则**时,把这里 +1。
#   v1: 只有中文 jieba 切分(2026-12-07 ~ 2026-12-14)
#   v2: 英文段 dual 输出 —— 原文 + 驼峰拆开副本(2026-12-14)
#       (原因:porter 切不开驼峰,HiberbootEnabled 整体一个 token,
#        查 Hiberboot/Enabled 都是 0 条。子词 R@5 0.373 → 0.700)
TOKENIZE_VERSION = 2

# 中文字符段 / 英文数字段(含常见标识符字符) / 其余单字符
_SEG = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9_][A-Za-z0-9_.\-/\\:]*|[^\s]")

# ============ 驼峰边界(2026-12-14) ============
# 只拆**驼峰**。两条规则的顺序不能换:
#   1. 小写 → 大写          HiberbootEnabled → Hiberboot Enabled
#   2. 大写串 → 大写+小写    HTTPServer → HTTP Server   ← 必须在下一条之前
#
# ============ 为什么数字不拆(实测砍掉的) ============
# 第一版加了"字母↔数字"边界,结果:
#     YL-R1B → YL-R 1 B      (拆完丢了 r1b 这个原 token)
#     R1B    → R 1 B
#     A1B2   → A1 B2
# 更糟的是规则 `([a-z0-9])([A-Z])` 把**数字当小写**:
#     R1B → R1 B  ← `1` 被当成小写,`B` 当成大写的驼峰边界
#
# 查标准库 583 个含数字的标识符:65% 数字在中间(BOM_UTF16 / AF_INET6 /
# BININT1 / ROS2)—— 拆了只产生 1/2/3 这类无意义单字 token,
# 剩下的"字母+数字尾"类型(204 个)也主要是 power64 这种,
# 拆成 power 64 的收益远不及噪声。
#
# 修正:`([a-z])([A-Z])` —— 去掉 [0-9]。数字整段保留。
_CAMEL_BOUNDARIES = (
    (re.compile(r"([a-z])([A-Z])"), r"\1 \2"),
    (re.compile(r"([A-Z]+)([A-Z][a-z])"), r"\1 \2"),
)


def split_identifier(ident: str) -> list[str]:
    """把一个标识符按**驼峰边界**拆成几段。

        "HiberbootEnabled"  → ["Hiberboot", "Enabled"]
        "HTTPServer"        → ["HTTP", "Server"]
        "getHTTPResponseCode" → ["get", "HTTP", "Response", "Code"]
        "read_file"         → ["read_file"]      ← 下划线不拆(porter 自己能切)
        "YL-R1B"            → ["YL-R1B"]         ← 数字不拆(见上面的说明)

    ============ 为什么不拆下划线/连字符/数字 ============
    porter 分词器把非字母数字当分隔符 —— `read_file` 已经是 `read` `file`
    两个 token、`YL-R1B` 已经是 `yl` `r1b`。再拆一遍只是重复。

    只有**驼峰**是 porter 切不到的。
    """
    parts = [ident]
    for pat, repl in _CAMEL_BOUNDARIES:
        nxt: list[str] = []
        for p in parts:
            nxt.extend(pat.sub(repl, p).split())
        parts = nxt
    return parts or [ident]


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

    ============ 英文段是 dual 输出(2026-12-14) ============
    英文段**原文 + 拆开副本**都输出:

        "HiberbootEnabled" → "Hiberboot Enabled HiberbootEnabled"

    为什么两份都要:porter 分词器只按非字母数字切 → 驼峰切不开。
    只输出拆开的 → 完整标识符 `HiberbootEnabled` 查不到了(实测 0.893→0.650)。
    只输出原文   → 子词 `Hiberboot` 查不到(0.373)。
    两份都要 → 子词 0.700、完整 0.897(都不掉)。

    拆分只发生在**没有分隔符**的段上:_ / - 已经会被 porter 切开
    (read_file → read file),再拆一遍是重复。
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
            out.append(seg)                     # 原文(保住完整标识符)
            parts = split_identifier(seg)
            if len(parts) > 1:                  # 拆开(让子词可查)
                out.extend(parts)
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

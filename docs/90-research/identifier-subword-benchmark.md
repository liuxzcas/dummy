# 英文标识符子词检索方案对比实验（2026-12-14）

> 目的：`porter` 分词器切不开驼峰 —— `HiberbootEnabled` 是**一个** token，
> 查 `Hiberboot` / `Enabled` 都是 0 条。先量化差多远，再决定改什么。
> 结论已落地为 `3247cad feat(tokenize): 英文标识符 dual 输出`。
> 实验脚本在 `~/hr_tmp/dummy_probes/eval_*.py`（不入仓库）。

---

## 1. 为什么要做这个实验

**问题**：porter 分词器只把「非字母数字」当分隔符。

| 标识符形态 | 现状能子词查吗 | 例 |
|---|---|---|
| `snake_case` | ✅ 能（`_` 是分隔符） | `read_file` → `read` / `file` |
| 带连字符 | ✅ 能 | `YL-R1B` → `YL` / `R1B` |
| **驼峰** | ❌ **不能** | `HiberbootEnabled` → 整体一个 token（`hiberbooten`） |

**实测**：查 `Hiberboot` / `Enabled` / `Effective` / `State` / `Target` 全是 0 条。

**范围**（Python 标准库 12,716 个去重标识符）：

| 形态 | 占比 |
|---|---|
| `snake_case` | 46.5% |
| `plain` | 38.1% |
| `PascalCase` | 5.3% |
| `ALLCAPS` | 3.4% |
| `with-digits` | 2.6% |
| `camelCase` | 1.4% |

**前提**：12-07 刚因「中文 2 字词 trigram 搜不到（0% 命中）」从 trigram 换成 jieba，
**不能换回 trigram** —— 走「词级 + 双写（dual）」这条路。

**业界**：GitHub 代码搜索 / Sourcegraph(Zoekt) 用 **trigram 索引**、不拆标识符。
但它们没 dummy 这个「中文 2 字词」约束。

---

## 2. 实验设计

### 2.1 两个语料

**语料 A：Python 标准库**（主依据）

```
C:\Program Files\Python311\Lib\*.py
167 个文件，130,387 行，平均 780 行，最大 _pydecimal.py 6,425 行
```

选它的理由：

| 优点 | 说明 |
|---|---|
| 真实代码 | 不是合成数据 |
| 命名风格齐全 | 见上表 |
| 自带 ground truth | 标识符的定义位置就在文件里 |
| 无网络依赖 | 本机就有 |

**缺点**：**没有中文**（所以标准库那组的中文列全 0，是语料问题不是方案问题）。

**语料 B：dummy 真实记忆库**（37 条 / 4,145 字符 / 平均 112 字）—— 用来验真实收益。

### 2.2 查询集与 ground truth（自动生成，不人工标注）

```
从语料里提取标识符
  → 拆成子词（TargetState → Target / State）
  → 「子词」当查询、「原文所在文件」当正确答案
  → 查回来看 top-5 里有没有那个文件
```

**三条过滤规则**：

| 规则 | 原因 |
|---|---|
| 只保留出现 1~3 个文档的查询 | 太常见的词（如 `the`）没有区分度 |
| 子词长度 ≥3 | 太短的噪声大 |
| 子词必须是原标识符的子串 | 防止拆出不相干的词 |

**指标**：R@1 / R@5。

**规模**（标准库语料）：

| 查询集 | 条数 |
|---|---|
| A 子词（驼峰中段取） | **217** |
| B 完整标识符 | **300** |
| C 中文（用记忆库） | 37 |

（较早一轮设计里是 204 / 400 —— 两轮过滤规则略有不同，下面的两张表分别属于两轮）

### 2.3 候选方案

| 方案 | 做法 |
|---|---|
| **baseline**（现状） | 不改（porter 只按非字母数字切） |
| **split_camel** | 索引前把驼峰边界插空格，**只输出拆开的** |
| **split_all** | 同上，但 snake_case 也拆 |
| **dual** | **原文 + 拆开的都写进去** |
| **trigram** | 另建一张 trigram 表（GitHub/Sourcegraph 的做法） |

---

## 3. 结果

### 3.1 第一轮：split_camel / split_all（子词 204 查询）

```
raw                R@1 0.206   R@5 0.397   0.40ms
split_camel        R@1 0.343   R@5 0.578   0.41ms
split_all          R@1 0.456   R@5 0.755   0.34ms
```

`split_all` 子词最好（0.755）—— **但它把 snake_case 也拆了，会不会影响完整查询？**

### 3.2 第一轮补测：完整标识符查询（400 查询）

```
raw                R@1 0.880   R@5 0.995
split_camel        R@1 0.655   R@5 0.762    ← 打坏
split_all          R@1 0.647   R@5 0.750    ← 打坏
dual               R@1 0.882   R@5 0.995    ← 不掉
```

**关键发现**：`split_camel` / `split_all` 把完整标识符查询从 **0.995 打到 0.75-0.76**。
→ 说明**原文必须在索引里**。→ 引出 `dual`（原文 + 拆开都写）。

### 3.3 三方案对照（本轮最终版，子词 217 / 完整 300 / 中文 37）

| 方案 | 子词 R@1 | 子词 R@5 | 完整 R@1 | 完整 R@5 | 中文 R@5 | 索引耗时 |
|---|---|---|---|---|---|---|
| baseline | 0.194 | **0.373** | 0.623 | **0.893** | 0.000 | 0.1s |
| **dual** | **0.415** | **0.700** | **0.627** | **0.897** | 0.000 | 0.2s |
| trigram 双索引 | 0.286 | 0.567 | 0.623 | 0.893 | 0.000 | 0.3s |

**读法**：

- **子词 R@5**：baseline 0.373 → dual **0.700**（**+88%**）；trigram 0.567（+52%，低于 dual）
- **完整标识符**：三个都不掉（dual 还略高 0.897 vs 0.893）
- **索引耗时**：dual 0.2s vs baseline 0.1s（多 0.1s）

**为什么 trigram 不如 dual**：trigram 是字符级匹配，噪声大（`Error` 的 trigram
会命中各种含这些片段的词）；dual 是词级拆分，边界清楚精确。
且 trigram 要**多维护一张表 + 一个查询分支**。

### 3.4 真实记忆库（语料 B）

37 条记忆，4,145 字符；查询集：

| 查询集 | 条数 | 样本 |
|---|---|---|
| A 子词（驼峰中段） | **6** | `Effective` `State` `Target` `Hiberboot` `Enabled` |
| B 完整标识符 | 46 | `conda` `robot` `response` `request` … |
| C 中文 2 字词 | 876 | `包含` `六部` `出题` `试卷` … |
| D 普通英文词 | 37 | `sjcj` `conda` `pptx` … |

| 方案 | A 子词 R@1/R@5 | B 完整 R@1/R@5 | C 中文 R@1/R@5 | D 普通英文 R@1/R@5 |
|---|---|---|---|---|
| baseline | **0.000 / 0.000** | 0.761 / 1.000 | 0.354 / 0.537 | 0.595 / 0.946 |
| **dual** | **1.000 / 1.000** | 0.761 / 1.000 | 0.365 / 0.547 | 0.595 / 0.946 |
| trigram | 1.000 / 1.000 | 0.761 / 1.000 | 0.354 / 0.537 | 0.595 / 0.946 |

**baseline 在 A 列是全灭的（0.000）** —— 这是「驼峰子词查不到」的直接证据。
dual 和 trigram 都到 1.000。

### 3.5 两个语料对照

| | 标准库（13 万行） | 真实记忆（37 条） |
|---|---|---|
| baseline 子词 R@5 | 0.373 | **0.000** |
| **dual 子词 R@5** | **0.700** | **1.000** |
| trigram 子词 R@5 | 0.567 | 1.000 |
| dual vs baseline | +88% | 从 0 到 1 |

**结论一致**：dual 最好（标准库上明显优于 trigram；记忆库上两者打平，样本太小分不出）。

---

## 4. 局限（必须说清）

**真实记忆库的 A 类查询只有 6 个** —— 1.000 统计上不可靠：

- 6 个查询命中 6 个 = 100%，但样本太小
- **这 6 个全来自同 2 条记忆**（id=31 `HiberbootEnabled`、id=33 `EffectiveState` / `TargetState`）
- **换一批记忆，数字可能完全不同**

**所以主依据是标准库那组**（13 万行 / 217 个查询），记忆库那组只作旁证。

**另一条局限**：语料是 Python 标准库（英文代码），不是 dummy 自己的真实使用分布。

---

## 5. 结论与落地

**选 dual** —— `HiberbootEnabled` → `HiberbootEnabled Hiberboot Enabled`
（原文保完整标识符、拆开让子词可查）。

**落地**（`3247cad`）：

| 文件 | 改动 |
|---|---|
| `text_tokenize.py` | 新增 `split_identifier()`（**只拆驼峰两条规则**）；`tokenize()` 英文段 dual 输出 |
| `session_store.py` | `search()` 的英文片段**也查 `fts_zh`** —— `fts_en` 存原文（精确短语）、`fts_zh` 存 dual（子词），两张都查并集去重 |

**为什么「数字不拆」**：第一版加了数字边界规则，把 `YL-R1B` 切成 `YL-R 1 B`、
`R1B` 切成 `R 1 B`（`[a-z0-9]` 把数字当小写）。标准库 583 个含数字标识符里
**65% 数字在中间**（`BOM_UTF16` / `AF_INET6` / `BININT1` / `ROS2`），
拆了只产生无意义的单字 token → **砍掉数字边界**。

**相邻的一个缺口**（12-14 第三轮 review 抓到）：`ensure_search_index()` 原来只有
三条判据（没快照 / 行数不一致 / `fts_dirty=1`），**tokenize 规则变了但行数没变 →
三条都检测不到**。补了 `TOKENIZE_VERSION` + `meta.fts_tokenize_version` 比对。

---

## 6. 出典

| 内容 | 位置 |
|---|---|
| 方案对比表 + 结论 | 本文 §3 |
| 实现细节 | `text_tokenize.py` docstring、`development-history.md` §12-14 晚 |
| 接口/需求 | `module-interface-specification.md`（`split_identifier` / `tokenize`）、`system-requirements.md` FR-4.1 |
| 探针脚本 | `~/hr_tmp/dummy_probes/eval_camel_schemes.py` / `eval_exact_identifier.py` / `eval_dual_subword.py` / `eval_three_schemes.py` / `eval_three_real_memory.py` / `eval_chinese_regression.py` / `eval_query_prefix.py` |

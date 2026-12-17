"""SDD 规范追溯检查（2026-12-16，对应 docs/.../SDD-规范驱动开发的做法.md §4 / §9）。

设计目标：让 SDD 在第一天就长牙 —— 规范文档一写出来，就有一个**会变红**的守卫盯着它。

查四件事（与 SDD §4 的表一致）：
  1. 规范文档里能扫出「最终规范 ID」，且格式合规
  2. 代码里的 `# SDD: <id>` 引用不能是孤儿（id 必须在规范里存在）
  3. 代码里 `# SDD:` 引用必须用「最终那一层」的 ID（§9 收口），不许混上层追溯
  4. 规范的「验收」行里写了 tests/xxx.py::test_yyy 的，那个测试必须真实存在

规范文档目录：docs/dec15tasks/memory-architecture/  （只看 .md）
代码范围：仓库里的 .py（不含 .venv / 不含 tests 自身 / 不含 docs）

「最终规范 ID」的形态（§9 收口）：
    A1.3-OBJ<n>-<m>     对象验收
    A1.4-FLOW<n>-<m>    流程验收
    A1.5-B<n>-<m> / A1.5-IF<n>-<m>   边界 / 接口验收
    A1.6-TC-<N|B|C|G|L><n>           业务验收用例
    A2-<KIND>-<n>        A2 的验收
"""

from __future__ import annotations

import pathlib
import re

import pytest

pytestmark = pytest.mark.fast   # 纯读文件/正则，不启动子进程（见 pytest.ini）

REPO = pathlib.Path(__file__).resolve().parent.parent
SPEC_DIR = REPO / "docs" / "dec15tasks" / "memory-architecture"

# 「最终规范 ID」——§9 收口后代码里 # SDD: 只允许引用这些
FINAL_ID_RE = re.compile(
    r"\b(?:"
    r"A1\.3-OBJ\d+-\d+"        # 对象验收
    r"|A1\.4-FLOW\d+-\d+"      # 流程验收
    r"|A1\.5-B\d+-\d+"         # 边界验收
    r"|A1\.5-IF\d+-\d+"        # 接口验收
    r"|A1\.6-TC-[NBCGL]\d+"    # 业务用例
    r"|A2-[A-Z]+-\d+"          # A2 验收
    r"|A3-[A-Z]+-\d+"          # A3 验收（资产/迁移）
    r")\b"
)

# 代码里的 SDD 引用：`# SDD: <ids>` —— 一行可以有多个 id（逗号分隔）
SDD_COMMENT_RE = re.compile(r"#\s*SDD:\s*(.+)")

# 规范文档里的「验收: …」行里出现的测试路径 tests/xxx.py::test_yyy
TEST_REF_RE = re.compile(r"tests/[\w./-]+\.py::\w+")


def _iter_spec_files():
    """规范文档 = memory-architecture/*.md；**排除** SDD 方法论本身（它写示例用的）。"""
    for p in sorted(SPEC_DIR.iterdir()):
        if p.suffix == ".md" and "SDD-" not in p.name:
            yield p


def _load_spec_texts() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in _iter_spec_files()}


def _iter_code_files():
    """遍历仓库 .py（排除 tests / docs / 虚拟环境 / 隐藏目录）。"""
    skip_dirs = {"tests", "docs", "__pycache__", ".venv", "venv", ".git", "garage", "node_modules"}
    for p in REPO.rglob("*.py"):
        rel = p.relative_to(REPO)
        if any(part in skip_dirs for part in rel.parts[:-1]):
            continue
        yield p


def collect_spec_ids() -> set[str]:
    """扫规范文档里出现的所有「最终规范 ID」。"""
    ids: set[str] = set()
    for text in _load_spec_texts().values():
        ids.update(FINAL_ID_RE.findall(text))
    return ids


def collect_code_sdd_refs() -> list[tuple[str, int, str, list[str]]]:
    """扫代码里的 `# SDD:` 引用 → [(文件, 行号, 原文, [ids])]。"""
    out = []
    for p in _iter_code_files():
        try:
            for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                m = SDD_COMMENT_RE.search(line)
                if not m:
                    continue
                body = m.group(1)
                # id 用逗号/空白分隔；只取形似 id 的 token（含字母数字-）
                raw = [t.strip() for t in re.split(r"[,\s]+", body) if t.strip()]
                out.append((str(p.relative_to(REPO)), lineno, line.strip(), raw))
        except Exception:
            continue
    return out


# ---------------------------------------------------------------------------
# 测试
# ---------------------------------------------------------------------------

def test_spec_documents_exist_and_have_ids():
    """规范文档存在，且能扫出「最终规范 ID」。"""
    texts = _load_spec_texts()
    assert texts, f"规范目录没找到 .md: {SPEC_DIR}"
    ids = collect_spec_ids()
    assert ids, f"{SPEC_DIR} 里没扫到「最终规范 ID」"
    # 至少要覆盖 A1.3/A1.4/A1.5/A1.6/A2 五个阶段
    for prefix in ("A1.3-OBJ", "A1.4-FLOW", "A1.5-", "A1.6-TC-", "A2-"):
        assert any(i.startswith(prefix) for i in ids), f"少了 {prefix} 的规范 ID"


def test_every_code_sdd_ref_exists_in_spec():
    """代码里的 `# SDD: <id>` 不能是孤儿 —— id 必须在规范文档里存在。"""
    spec_ids = collect_spec_ids()
    refs = collect_code_sdd_refs()
    orphans = []
    for f, ln, text, raw in refs:
        for tok in raw:
            # 只检查形似「最终规范 ID」的 token；其它（如自由文字）也报出来
            if tok not in spec_ids:
                orphans.append(f"{f}:{ln}  '{tok}'  —— 不在规范文档里")
    assert orphans == [], "发现孤儿 SDD 引用：\n" + "\n".join(orphans)


def test_code_sdd_refs_use_final_id_layer_only():
    """§9 收口：代码里 `# SDD:` 只能引「最终规范 ID」那一层，不许混上层追溯。"""
    refs = collect_code_sdd_refs()
    bad = []
    for f, ln, text, raw in refs:
        for tok in raw:
            if not FINAL_ID_RE.fullmatch(tok):
                bad.append(f"{f}:{ln}  引用 '{tok}' 不是最终规范 ID 格式（见 SDD §9）")
    assert bad == [], "代码 SDD 引用不合规：\n" + "\n".join(bad)


def test_sdd_acceptance_test_names_exist():
    """规范的「验收」行里写了的 tests/xxx.py::test_yyy，那个测试必须真实存在。

    例外：该行（或紧邻上一行）带 **PENDING** 的 = 「标准已写、测试还没造」——
    跳过存在性检查（但会由下面 test_sdd_pending_is_bounded 计数）。
    """
    missing = []
    for name, text in _load_spec_texts().items():
        lines = text.splitlines()
        for i, line in enumerate(lines):
            for m in TEST_REF_RE.finditer(line):
                ref = m.group(0)
                # PENDING 豁免：本行或上一行含 PENDING
                if "PENDING" in line or (i > 0 and "PENDING" in lines[i - 1]):
                    continue
                path_part, _, func = ref.partition("::")
                fp = REPO / path_part
                if not fp.exists():
                    missing.append(f"{name}: {ref} (文件不存在)")
                    continue
                if func and f"def {func}" not in fp.read_text(encoding="utf-8", errors="replace"):
                    missing.append(f"{name}: {ref} (函数不存在)")
    assert missing == [], "规范的验收测试不存在：\n" + "\n".join(missing)


def test_sdd_pending_is_declared():
    """PENDING 的验收测试引用：**必须**在行内明写 `PENDING`（不许裸写一个不存在的测试名）。

    也数一下现在有多少 PENDING（给「还有多少没造」一个可见数字）。
    """
    pending = []
    for name, text in _load_spec_texts().items():
        for line in text.splitlines():
            for m in TEST_REF_RE.finditer(line):
                ref = m.group(0)
                if "PENDING" in line:
                    continue
                path_part, _, func = ref.partition("::")
                fp = REPO / path_part
                if not fp.exists() or (func and f"def {func}" not in fp.read_text(encoding="utf-8", errors="replace")):
                    pending.append(f"{name}: {ref} —— 没写 PENDING 但测试也不存在")
    print(f"\n[SDD] PENDING 验收标准数: {sum(1 for name, t in _load_spec_texts().items() for l in t.splitlines() if l.strip().startswith('PENDING:') and TEST_REF_RE.search(l))}")
    assert pending == [], "这些测试名既不存在、也没标 PENDING：\n" + "\n".join(pending)


def test_sdd_doc_refs_exist_in_spec():
    """文档里引用的「像规范 ID 的东西」必须真的存在（防文档内悬空引用）。

    背景：之前 SDD 守卫只查**代码**里的 `# SDD:` 引用；文档里写的假 ID
    （如 `A1.5-BOUND-N4` —— 实际叫 `BOUND-N4`）抓不到。
    这里对所有规范文档里「末段含数字」的 ID-like token 做存在性检查。
    """
    ids = collect_spec_ids()
    id_like = re.compile(r"\bA[123](?:\.[0-9]+)?(?:-[A-Za-z0-9]+){2,}\b")
    bad = []
    for name, text in _load_spec_texts().items():
        for m in id_like.finditer(text):
            tok = m.group(0)
            if not re.search(r"\d", tok.split("-")[-1]):
                continue   # 末段无数字 = 前缀式（如 A1.6-TC-N* 的通配）→ 跳过
            if tok not in ids:
                bad.append(f"{name}: {tok} —— 不是已存在的规范 ID")
    assert bad == [], "文档里引用了不存在的规范 ID：\n" + "\n".join(bad)


def test_sdd_scan_summary():
    """汇总信息（不是断言型守卫）；有 SDD 引用后能一眼看到规模。"""
    ids = collect_spec_ids()
    refs = collect_code_sdd_refs()
    print(f"\n[SDD] 规范 ID: {len(ids)} 个；代码 `# SDD:` 引用: {len(refs)} 处")
    # 当前（设计阶段，还没实现代码）：引用数应为 0 —— 一旦开始写代码就会出现
    assert len(ids) > 0

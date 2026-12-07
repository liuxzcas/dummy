"""
tests/test_memory_fact_length.py — 记忆条目长度上限(2026-12-07)

============ 为什么 ============
实测 34 条记忆里 5 条超过 280 字,最长 355 字:
    [27] "河南省第四届职业技能大赛晋升政策一句话结论:赛项前5名…拿技师…
         优胜奖…高级工…前50%之外…三条硬前提——须有国家标准…不能重复
         晋升…2026年4月…70个赛项…1306名选手…"
一条里压了六个事实。

危害在**注入**而不在存储:每轮记忆预算只有 400 字符,一条 355 字就顶掉
了其它所有记忆 —— 34 条里每轮只能看到 6%。

两条措施:
  ① 提示词要求一条只讲一件事,超过 120 字就拆
  ② 解析层兜底截断(模型不听话时,宁可截断也不能撑爆预算)
"""
import pytest

import memory


def test_max_fact_chars_is_120():
    """上限值本身要锁住 —— 它和注入预算 400 字符联动。"""
    assert memory.MAX_FACT_CHARS == 120


def test_short_fact_untouched():
    """不超限的原样保留,不加任何修饰。"""
    s = "测试框架用 pytest"
    assert memory._clip_fact(s) == s


def test_exactly_at_limit_untouched():
    """正好等于上限不算超。"""
    s = "字" * 120
    assert memory._clip_fact(s) == s
    assert len(memory._clip_fact(s)) == 120


def test_over_limit_clipped_with_marker():
    """超限截断,结果不超过上限,且带省略号留痕。"""
    s = "字" * 400
    out = memory._clip_fact(s)
    assert len(out) <= memory.MAX_FACT_CHARS
    assert out.endswith("…"), "截断必须留痕,否则不知道被截过"


def test_clip_keeps_prefix():
    """截断要保留开头 —— 核心事实通常在前半。"""
    s = "赛事在前5名晋升技师" + "字" * 400
    out = memory._clip_fact(s)
    assert out.startswith("赛事在前5名晋升技师")


def test_empty_and_none_safe():
    assert memory._clip_fact("") == ""
    assert memory._clip_fact(None) == ""


def test_parse_applies_clip():
    """解析入口就要截断 —— 不能等落库时才处理。"""
    long_fact = "长" * 300
    raw = f'[{{"fact": "{long_fact}", "category": "项目", "source": "user_said", "confidence": 0.9}}]'
    facts = memory.parse_facts_response(raw)
    assert len(facts) == 1
    assert len(facts[0]["fact"]) <= memory.MAX_FACT_CHARS


def test_prompt_has_length_rule():
    """提示词必须写明长度纪律,否则模型无从遵守。"""
    rendered = memory.EXTRACT_PROMPT.format(
        existing="(无)", max_chars=memory.MAX_FACT_CHARS)
    assert "120 字" in rendered
    assert "拆成多条" in rendered
    # 反例/正例要给出来 —— 只说"要短"模型不会拆
    assert "反例" in rendered and "正例" in rendered


def test_prompt_formats_without_error():
    """{max_chars} 占位符必须能被 format 填上(否则抽取直接抛异常)。"""
    try:
        memory.EXTRACT_PROMPT.format(existing="x", max_chars=120)
    except KeyError as e:
        pytest.fail(f"EXTRACT_PROMPT 有未填充的占位符: {e}")


def test_prompt_says_one_fact_per_entry():
    """核心判据要写明:一条只讲一件事。"""
    rendered = memory.EXTRACT_PROMPT.format(existing="(无)", max_chars=120)
    assert "每条只讲一件事" in rendered
    assert "一条事实一件事" in rendered

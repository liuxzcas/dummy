"""
tests/test_memory_source.py — 记忆的来源标记(user_said / model_inferred)

============ 为什么要这个(2026-12-01 实测事故) ============
模型要给教案加「教学反思」栏,用户说的是"只需要写一个标题"。
模型自己脑补成"独立表格 + 20 行空白 + 强制另起一页",做完还被夸"版面正确"。

对话结束时抽取记忆,这条脑补的规格被存成:
    [偏好]  「教学反思」栏规格：独立表格…强制另起一页   conf=0.95
下次会话注入后,模型把它当用户偏好照做 —— 同一个错误固化了一整天,
最后用户发火才纠正。

根因:记忆只分 category,不区分"谁说的"。用户明说的要求和模型自己
主张的规格,在库里、在注入时长得一模一样。

============ 本文件锁的约束 ============
1. 抽取结果带上 source;没给或给错一律按 model_inferred(保守降级)
2. category=偏好 必须是 user_said —— "偏好"的本义就是用户说的
3. 攒入文本里角色要写成「用户:/模型:」,让抽取能看到谁说的
4. **注入时必须显示来源** —— 只存不显示等于没标
5. 老数据迁移成 unknown,不伪装成 user_said
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import core  # noqa: E402
import memory  # noqa: E402
from session_store import SessionStore  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini


@pytest.fixture()
def store(tmp_path):
    return SessionStore(db_path=str(tmp_path / "t.db"))


# ---------------------------------------------------------------
# source 归一化
# ---------------------------------------------------------------
def test_source_kept_when_valid():
    assert memory._norm_source("user_said", "项目") == "user_said"
    assert memory._norm_source("model_inferred", "技术") == "model_inferred"


def test_missing_source_downgrades_to_inferred():
    """没标 source → 按模型推断。宁可降级也不能升级成用户要求。"""
    assert memory._norm_source(None, "项目") == "model_inferred"
    assert memory._norm_source("", "技术") == "model_inferred"


def test_bogus_source_downgrades_to_inferred():
    assert memory._norm_source("用户说的", "项目") == "model_inferred"
    assert memory._norm_source("USER_SAID", "项目") == "model_inferred"


def test_preference_forced_to_user_said():
    """**核心约束**:偏好 = 用户说的。模型自己主张的喜好不是偏好。

    这条挡住事故里那一类:模型把自己的排版主张标成 category=偏好。
    """
    assert memory._norm_source("model_inferred", "偏好") == "user_said"
    assert memory._norm_source(None, "偏好") == "user_said"


def test_parse_carries_source():
    raw = '''[{"fact":"用户要求只写标题","category":"偏好","source":"user_said","confidence":0.95},
              {"fact":"模型自己加的留白","category":"项目","source":"model_inferred","confidence":0.9}]'''
    facts = memory.parse_facts_response(raw)
    assert facts[0]["source"] == "user_said"
    assert facts[1]["source"] == "model_inferred"


# ---------------------------------------------------------------
# 落库与读取
# ---------------------------------------------------------------
def test_store_roundtrip_source(store):
    sid = store.create_session()
    store.add_memory(sid, "用户明说的", "偏好", 0.9, source="user_said")
    store.add_memory(sid, "模型推断的", "项目", 0.6, source="model_inferred")
    got = {m["fact"]: m["source"] for m in store.list_memories()}
    assert got["用户明说的"] == "user_said"
    assert got["模型推断的"] == "model_inferred"


def test_replace_updates_source(store):
    """覆盖条目时 source 也要一起更新 —— 否则"模型推断"被订正成
    "用户明说"后,来源还停在旧值。"""
    sid = store.create_session()
    mid = store.add_memory(sid, "旧说法", "项目", 0.8, source="model_inferred")
    store.add_memory(sid, "新说法", "项目", 0.9, replace_id=mid, source="user_said")
    m = [x for x in store.list_memories() if x["id"] == mid][0]
    assert m["fact"] == "新说法"
    assert m["source"] == "user_said"


def test_old_rows_default_unknown(store):
    """不带 source 的写入(老调用路径)→ unknown,不伪装成 user_said。"""
    sid = store.create_session()
    store.add_memory(sid, "老数据", "技术", 0.9)
    assert store.list_memories()[0]["source"] == "unknown"


# ---------------------------------------------------------------
# 注入时显示来源
# ---------------------------------------------------------------
def test_injection_shows_source_tag(store):
    """**核心断言**:注入文本里必须能看出每条记忆的来源。

    只存不显示等于没标 —— 模型看不到「模型推断」就会照做。
    这里走**生产的 _inject_memories**,不是测试自己拼一遍:
    拼一遍的话生产代码退化(比如把 tag 去掉)测试照样绿。
    """
    sid = store.create_session()
    store.add_memory(sid, "反思栏要独立成页", "项目", 0.95, source="model_inferred")
    store.add_memory(sid, "只写标题不写内容", "偏好", 0.95, source="user_said")

    text = _inject(store)
    assert "模型推断" in text, text
    assert "用户明说" in text, text
    assert "反思栏要独立成页" in text


def test_injection_distinguishes_same_topic(store):
    """同一主题的两条记忆,一条用户明说、一条模型推断 —— 注入后必须看得出区别。

    这正是事故现场:两条内容冲突,但模型当时看不出哪条有约束力。
    """
    sid = store.create_session()
    store.add_memory(sid, "反思栏应为独立表格+强制另起一页", "项目", 0.95,
                     source="model_inferred")
    store.add_memory(sid, "反思栏只写标题不写内容", "偏好", 0.95, source="user_said")

    text = _inject(store)
    assert "项目·模型推断" in text, text
    assert "偏好·用户明说" in text, text


def test_injection_explains_labels(store):
    """注入块要有一句说明,告诉模型这两个标签意味着什么。

    ============ 为什么断言注入文本而不是常量(2026-12-01) ============
    变异测试发现:只断言 `SOURCE_HINT 里有'不能当验收标准'` 时,
    把 block_lines 里的 SOURCE_HINT 删掉,测试照样绿 ——
    常量还在,只是没被用上。要断言**注入结果**里有没有这句。
    """
    sid = store.create_session()
    # 记忆内容要能被 _inject 的查询("反思栏规格")命中 —— 2026-12-07 起注入是相关性驱动的
    store.add_memory(sid, "反思栏规格见模板末段", "项目", 0.9, source="user_said")
    text = _inject(store)
    assert "不能当验收标准" in text, f"说明没注入: {text}"
    assert "模型推断" in text


def test_label_map_covers_all_sources():
    for s in ("user_said", "model_inferred", "unknown"):
        assert s in core.SOURCE_LABEL


# ---------------------------------------------------------------
# 抽取时角色标注
# ---------------------------------------------------------------
class _FakeLLM:
    def __init__(self):
        self.seen = ""

    def chat(self, messages, **kw):
        self.seen = messages[-1]["content"]

        class R:
            content = "[]"
        return R()


def test_extraction_labels_speakers(store):
    """攒入文本必须写成「用户:/模型:」—— 这是抽取判断"谁说的"的唯一依据。

    原来写的是 user:/assistant:,模型容易把自己也当成"用户方的助手",
    或者干脆不区分。
    """
    llm = _FakeLLM()
    ex = memory.MemoryExtractor(llm, store)
    ex.extract_from_history([
        {"role": "user", "content": "只要标题"},
        {"role": "assistant", "content": "我做成独立表格了"},
    ], "s1")
    assert "用户: 只要标题" in llm.seen, llm.seen[:300]
    assert "模型: 我做成独立表格了" in llm.seen


def _inject(store) -> str:
    """调**生产的** _inject_memories,返回注入后的 system 内容。

    构造一个最小 agent 只为了让 _inject_memories 能跑 —— 它的全部依赖
    就是 session_store + history[0]。这样断言落在真代码上,而不是
    测试里另写一份拼装逻辑。
    """
    agent = core.DummyAgent.__new__(core.DummyAgent)
    agent.session_store = store
    agent.history = [{"role": "system", "content": "你是测试用 agent。"}]
    # 历史兜底通道返回空(它要 FTS 搜库,与本用例无关)
    agent._retrieve_history_evidence = lambda q: []
    # 查询必须能命中记忆内容 —— 2026-12-07 起注入是相关性驱动的,
    # 与记忆无关的问句(如旧版的"测试提问")一条都不会注入。
    core.DummyAgent._inject_memories(agent, "反思栏规格")
    return agent.history[0]["content"]


def test_memories_cli_shows_source_labels(store):
    """/memories 输出必须展示来源标签(用户明说 / 模型推断 / 来源不明)。"""
    import main as mm

    sid = store.create_session()
    store.add_memory(sid, "偏好简洁输出", "偏好", 0.9, source="user_said")
    store.add_memory(sid, "猜测需要表格", "项目", 0.7, source="model_inferred")
    store.add_memory(sid, "历史旧记忆", "技术", 0.8)  # source=None -> unknown

    text = "\n".join(mm.handle_memories_command("/memories", store))
    assert "偏好·用户明说" in text, text
    assert "项目·模型推断" in text, text
    assert "技术·来源不明" in text, text

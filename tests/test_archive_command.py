"""
tests/test_archive_command.py — /archive 命令(2026-12-13)

============ 为什么需要这个文件 ============
retention.py(211 行)与 legacy_images.py(184 行)早就写完,都带
apply=False 的 dry-run 设计,但**没有任何生产调用入口** —— 写了不接
等于白写。SRS FR-3.3 一直挂着"CLI 接入待排期"。

本文件锁三件事:
1. dry-run 真的不改数据(不能"说预览却动库")
2. apply 真的归档(过期会话从主库消失、归档库生成)
3. 边界:没有待办项时给出明确提示,而不是空列表或报错
"""

import os
import sqlite3
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import main as M  # noqa: E402
import retention  # noqa: E402
from session_store import SessionStore  # noqa: E402


@pytest.fixture
def store(tmp_path):
    """独立的临时库 —— 绝不碰真实的 session.db。"""
    return SessionStore(db_path=str(tmp_path / "session.db"))


def _add_session(store, sid: str, days_ago: int, n_msgs: int = 0):
    """造一个 N 天前的会话。"""
    ts = (datetime.utcnow() - timedelta(days=days_ago)).isoformat()
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute(
            "INSERT INTO sessions (id, created_at, updated_at) VALUES (?,?,?)",
            (sid, ts, ts))
        for i in range(n_msgs):
            conn.execute(
                "INSERT INTO messages (session_id, sequence, role, content, payload,"
                " created_at) VALUES (?,?,?,?,?,?)",
                (sid, i, "user", f"msg {i}", "{}", ts))
        conn.commit()
    finally:
        conn.close()


def _count_sessions(store) -> int:
    conn = sqlite3.connect(store.db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    finally:
        conn.close()


class TestDryRun:
    """/archive 不带 apply → 只出计划,一个字节都不改。"""

    def test_expired_session_listed(self, store):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        lines = M.handle_archive_command("/archive", store)
        text = "\n".join(lines)
        assert "old-0001" in text
        assert "待归档会话 1 个" in text

    def test_dry_run_does_not_touch_data(self, store):
        """**核心断言**:预览完数据库会话数不变。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        before = _count_sessions(store)
        M.handle_archive_command("/archive", store)
        assert _count_sessions(store) == before, "dry-run 改了数据"

    def test_says_it_is_preview(self, store):
        """必须明确告诉用户"什么都没改" —— 否则会以为已经执行了。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        text = "\n".join(M.handle_archive_command("/archive", store))
        assert "什么都没改" in text
        assert "/archive apply" in text

    def test_nothing_to_do_message(self, store):
        """没有待办项时给明确提示,不是空列表。"""
        lines = M.handle_archive_command("/archive", store)
        assert len(lines) >= 1
        assert "没有需要归档" in "\n".join(lines)


class TestApply:
    """/archive apply → 真的执行。"""

    def test_apply_removes_expired_session(self, store):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        assert _count_sessions(store) == 1

        lines = M.handle_archive_command("/archive apply", store, apply=True)
        assert _count_sessions(store) == 0, "过期会话没有被归档"
        assert any("已归档 1 个会话" in l for l in lines)

    def test_apply_creates_archive_db(self, store, tmp_path):
        """归档成独立库,不是直接删 —— 还能回查。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        M.handle_archive_command("/archive apply", store, apply=True)
        archives = list(tmp_path.glob("**/history_*.db"))
        assert archives, "没有生成归档库"

    def test_recent_session_kept(self, store):
        """**不能误删**:只归档过期会话,近期的必须留着。"""
        _add_session(store, "recent-01", days_ago=1)
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)

        M.handle_archive_command("/archive apply", store, apply=True)
        conn = sqlite3.connect(store.db_path)
        try:
            left = [r[0] for r in conn.execute("SELECT id FROM sessions")]
        finally:
            conn.close()
        assert "recent-01" in left, "近期会话被误归档"
        assert "old-0001" not in left

    def test_apply_after_apply_is_noop(self, store):
        """幂等:执行完再执行一次,应为空计划。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        M.handle_archive_command("/archive apply", store, apply=True)
        text = "\n".join(M.handle_archive_command("/archive apply", store, apply=True))
        assert "没有需要归档" in text


class TestCommandParsing:
    """命令解析:apply 由参数或调用方决定。"""

    def test_apply_flag_via_argument(self, store):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        assert _count_sessions(store) == 1
        M.handle_archive_command("/archive", store, apply=True)
        assert _count_sessions(store) == 0

    def test_apply_keyword_in_text_does_not_execute(self, store):
        """**这条锁的是修好之后才对的行为**（2026-12-14 修）。

        ============ 它原来是全项目最糟的一条测试 ============
        旧版本叫 test_apply_keyword_in_text，写的是：

            M.handle_archive_command("/archive apply", store)     # apply 默认 False
            assert _count_sessions(store) == 0                   # 断言已经执行了

        它把 bug 测成了规格 —— 主循环第一句正是这么调的（当时还没问 y/N），
        于是"确认前就执行"这个 bug 永远不会红。

        现在的契约：**文本里出现 apply 不构成执行理由**。
        执行只能由调用方传 apply=True。
        """
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        M.handle_archive_command("/archive apply", store)      # apply=False
        assert _count_sessions(store) == 1, "纯函数不该自己从文本里猜出要执行"

    def test_case_insensitive(self, store):
        """大小写不影响子命令识别 —— 但要走完整流程(确认之后才执行)。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        M.run_archive_command(_FakeAgent(store), "/ARCHIVE APPLY",
                              confirm=lambda: "y")
        assert _count_sessions(store) == 0


class TestRobustness:
    """出错不能让 REPL 崩。"""

    def test_plan_failure_returns_message(self, store, monkeypatch):
        monkeypatch.setattr(retention, "plan",
                            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
        lines = M.handle_archive_command("/archive", store)
        assert any("无法生成归档计划" in l for l in lines), lines

    def test_run_failure_returns_message(self, store, monkeypatch):
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        monkeypatch.setattr(retention, "run",
                            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
        lines = M.handle_archive_command("/archive apply", store, apply=True)
        assert any("归档执行失败" in l for l in lines), lines

# ============================================================
# 顺序契约:计划 → 确认 → 执行(2026-12-14)
# ============================================================
class _FakeAgent:
    def __init__(self, store):
        self.session_store = store


class TestCommandOrder:
    """**这组测的是"谁先谁后",不是纯函数返回值。**

    ============ 为什么必须单独一组 ============
    12-13 那版把"出计划 → 确认 → 执行"内联在 main() 的 REPL 里,
    纯函数的测试锁不住调用顺序。实测的 bug:

        main.py  第一句 handle_archive_command(user_input, store)  ← 本意是出计划
          └─ 函数内部从文本认出了 "apply" → 真的执行了
        main.py  然后才问 "确认执行归档? (y/N)"
          └─ 选 N → 输出「已取消,什么都没改」← 假话,数据早就改了

    提成 run_archive_command(agent, user_input, confirm) 之后,
    顺序成了被测对象:confirm 注入,数据状态可断言。
    """

    def test_confirm_no_keeps_data(self, store):
        """**核心断言**:选 N → 会话必须还在,且不能出现 ✅ 已归档。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        assert _count_sessions(store) == 1

        lines = M.run_archive_command(_FakeAgent(store), "/archive apply",
                                      confirm=lambda: "n")
        assert _count_sessions(store) == 1, "用户选了 N,数据却被改了"
        text = "\n".join(lines)
        assert "✅ 已归档" not in text, "选了 N 却报告已归档"
        assert "已取消,什么都没改" in text

    def test_confirm_no_message_is_truthful(self, store):
        """「什么都没改」这句话必须与事实一致 —— 这正是 bug 1 骗人的地方。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        before = _count_sessions(store)
        M.run_archive_command(_FakeAgent(store), "/archive apply",
                              confirm=lambda: "n")
        assert _count_sessions(store) == before, \
            "提示说『什么都没改』,但数据变了"

    def test_confirm_yes_executes(self, store):
        """选 y → 数据从 1 变 0。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        assert _count_sessions(store) == 1

        lines = M.run_archive_command(_FakeAgent(store), "/archive apply",
                                      confirm=lambda: "y")
        assert _count_sessions(store) == 0
        assert any("✅ 已归档" in l for l in lines)

    def test_confirm_not_called_without_apply(self, store):
        """/archive（不带 apply）不该问确认 —— 没有要执行的东西。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        asked = {"n": 0}

        def _confirm():
            asked["n"] += 1
            return "y"

        M.run_archive_command(_FakeAgent(store), "/archive", confirm=_confirm)
        assert asked["n"] == 0, "只是预览却问了确认"
        assert _count_sessions(store) == 1

    def test_confirm_not_called_when_nothing_to_do(self, store):
        """计划为空时不问确认 —— 别让人确认一件无事可做的事。"""
        asked = {"n": 0}

        def _confirm():
            asked["n"] += 1
            return "y"

        lines = M.run_archive_command(_FakeAgent(store), "/archive apply",
                                      confirm=_confirm)
        assert asked["n"] == 0, "没有待归档项却问了确认"
        assert any("没有需要归档" in l for l in lines)

    def test_confirm_variants(self, store):
        """只有 'y' 算同意;空回车、'yes'、'Y!' 一律当拒绝(保守)。"""
        for answer in ("", "n", "no", "随便", "yes"):
            _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
            M.run_archive_command(_FakeAgent(store), "/archive apply",
                                  confirm=lambda a=answer: a)
            assert _count_sessions(store) == 1, f"{answer!r} 被当成了同意"
            # 清理,给下一轮
            import sqlite3 as _s
            c = _s.connect(store.db_path)
            c.execute("DELETE FROM sessions")
            c.commit()
            c.close()

    def test_plan_shown_before_confirm(self, store):
        """计划必须先于确认输出 —— 用户得先看见要删什么才能决定。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        order = []

        def _confirm():
            order.append("confirm")
            return "n"

        lines = M.run_archive_command(_FakeAgent(store), "/archive apply",
                                      confirm=_confirm)
        # 计划行在返回列表里,且确认被调用过
        assert order == ["confirm"]
        text = "\n".join(lines)
        assert "归档计划" in text
        assert text.index("归档计划") < text.index("已取消")

class TestPlanComputedOnce:
    """`/archive apply` 的 plan() 只算 2 次(原来 3 次)—— 2026-12-14 修。

    ============ 为什么值得测 ============
    `retention.plan()` 里有两次全表扫描(sessions 的 COUNT + SUM)。
    原链路:
        ① run_archive_command 出计划   → plan()
        ② handle_archive_command(apply=True) 里又跑一次 → plan()
        ③ retention.run() 内部再 1 次  → plan()
    同一份数据扫了三遍。

    现在 ①② 共用同一个 p,只剩 ②(handle 内)和 ③(retention.run 内)。
    ③ 在 retention 里改不动 —— 那是它的职责(执行前自己确认一次)。
    """

    def test_plan_called_twice_not_three_times(self, store, monkeypatch):
        """**核心断言**:plan() 次数从 3 降到 2。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        calls = {"n": 0}
        real = retention.plan

        def spy(*a, **kw):
            calls["n"] += 1
            return real(*a, **kw)

        monkeypatch.setattr(retention, "plan", spy)
        M.run_archive_command(_FakeAgent(store), "/archive apply",
                              confirm=lambda: "y")
        assert calls["n"] == 2, f"plan() 调了 {calls['n']} 次,应为 2"

    def test_plan_block_printed_once(self, store):
        """计划块只打印一次(原来 apply 时又打了一遍)。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        lines = M.run_archive_command(_FakeAgent(store), "/archive apply",
                                      confirm=lambda: "y")
        n = sum(1 for l in lines if "归档计划" in l)
        assert n == 1, f"'归档计划' 出现 {n} 次,应为 1"

    def test_no_preview_note_when_applying(self, store):
        """用户敲的是 /archive apply —— 不该再说「确认无误后执行」"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        lines = M.run_archive_command(_FakeAgent(store), "/archive apply",
                                      confirm=lambda: "y")
        text = "\n".join(lines)
        assert "这是预览" not in text
        assert "确认无误后执行" not in text

    def test_preview_note_present_for_plain_archive(self, store):
        """但 /archive(不带 apply) 是预览,提示要留着 —— 它是给用户的下一步指令。"""
        _add_session(store, "old-0001", days_ago=retention.RETENTION_DAYS + 10)
        lines = M.run_archive_command(_FakeAgent(store), "/archive",
                                      confirm=lambda: "y")
        text = "\n".join(lines)
        assert "这是预览" in text
        assert "/archive apply" in text

    def test_plan_passed_explicitly_skips_recompute(self, store, monkeypatch):
        """传入 plan= 时不再调 retention.plan()。"""
        calls = {"n": 0}
        real = retention.plan
        monkeypatch.setattr(retention, "plan",
                            lambda *a, **kw: calls.__setitem__("n", calls["n"] + 1) or real(*a, **kw))
        p = real(store)
        M.handle_archive_command("/archive", store, apply=False, plan=p)
        assert calls["n"] == 0, "传了 plan= 却还重新算了"


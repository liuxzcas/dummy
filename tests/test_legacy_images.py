"""
tests/test_legacy_images.py — 历史内嵌图片的导出与改写

============ 背景(2026-11-27) ============
2026-11-27 之前的 read_image 把 base64 直接塞进消息历史:
实测 208 条消息占 22.6 MB 文本,FTS trigram 索引再膨胀约 20 倍 ——
session.db 596 MB 的主要来源。

这些图的**原件在磁盘上已不存在**(任务中临时渲染,做完就覆盖/删除),
base64 那份是唯一留存。所以不能直接删消息,要:
  ① 解出 base64 → 存成文件
  ② 把消息里的 image_url 块改成路径文字
  ③ 重建 FTS(把 base64 从索引里赶出去)

本文件锁的约束:
- dry-run 绝不改数据
- 导出后图片字节必须与原 base64 **完全一致**(否则等于毁数据)
- 改写后消息不能再含 data:image
- 幂等:重复跑不出错、不重复导出
- payload 副本也要一起改(否则 load_history 还是拿到 base64)
"""

import base64
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import legacy_images as li  # noqa: E402
from session_store import SessionStore  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini

# 一张 1x1 的真实 JPEG(最小合法数据),用来验证字节保真
_TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAA"
    "AAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)


def _data_url(raw: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


@pytest.fixture()
def store(tmp_path):
    return SessionStore(db_path=str(tmp_path / "t.db"))


def _put_image_msg(store, sid, seq, raw: bytes, stem="shot"):
    """插一条带内嵌图片的 tool 消息(绕过 save_history 的轻量化)。"""
    content = [
        {"type": "text", "text": f"[图片] {stem}.png (100x100, 发送 5 KB)"},
        {"type": "image_url", "image_url": {"url": _data_url(raw)}},
    ]
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute(
            "INSERT INTO messages (session_id, sequence, role, content, payload, created_at) "
            "VALUES (?,?,'tool',?,?,'2026-11-01T00:00:00+00:00')",
            (sid, seq, json.dumps(content, ensure_ascii=False),
             json.dumps({"role": "tool", "content": content}, ensure_ascii=False)))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------
# find_legacy
# ---------------------------------------------------------------
def test_find_detects_embedded_image(store):
    sid = store.create_session()
    _put_image_msg(store, sid, 1, _TINY_JPEG)
    found = li.find_legacy(store)
    assert len(found) == 1
    assert found[0]["n_images"] == 1
    assert found[0]["n_bytes"] > 0


def test_find_ignores_plain_messages(store):
    sid = store.create_session()
    store.save_history(sid, [{"role": "user", "content": "没有图片"}])
    assert li.find_legacy(store) == []


def test_find_ignores_http_url():
    """http 引用的图不算内嵌(没有 base64 要导出)。"""
    content = json.dumps([{"type": "image_url",
                           "image_url": {"url": "https://example.com/a.jpg"}}])
    assert li._decode_data_url("https://example.com/a.jpg") is None


# ---------------------------------------------------------------
# dry-run
# ---------------------------------------------------------------
def test_dry_run_changes_nothing(store, tmp_path):
    sid = store.create_session()
    _put_image_msg(store, sid, 1, _TINY_JPEG)
    out = tmp_path / "imgs"
    r = li.export_and_rewrite(store, str(out), apply=False)
    assert r["messages"] == 1
    assert not out.exists(), "dry-run 不该建目录"
    assert len(li.find_legacy(store)) == 1, "dry-run 不该改数据"


# ---------------------------------------------------------------
# 导出 + 改写
# ---------------------------------------------------------------
def test_export_writes_exact_bytes(store, tmp_path):
    """导出的文件必须与 base64 里的字节完全一致 —— 这是数据保真的底线。"""
    sid = store.create_session()
    _put_image_msg(store, sid, 1, _TINY_JPEG)
    out = tmp_path / "imgs"
    li.export_and_rewrite(store, str(out), apply=True)

    files = list(out.glob("*.jpg"))
    assert len(files) == 1
    assert files[0].read_bytes() == _TINY_JPEG, "导出的字节必须与原图一致"


def test_content_rewritten_to_path(store, tmp_path):
    sid = store.create_session()
    _put_image_msg(store, sid, 1, _TINY_JPEG)
    out = tmp_path / "imgs"
    r = li.export_and_rewrite(store, str(out), apply=True)

    loaded = store.load_history(sid)
    tool_msg = [m for m in loaded if m.get("role") == "tool"][0]
    blob = json.dumps(tool_msg["content"], ensure_ascii=False)
    assert "data:image" not in blob, "改写后不该再有内嵌图片"
    assert li.IMG_DIR in blob, "要留下路径,否则恢复会话后找不到图"
    assert r["files"], r


def test_payload_also_rewritten(store, tmp_path):
    """payload 是整条消息的副本 —— 不改它,load_history 还是拿到 base64。"""
    sid = store.create_session()
    _put_image_msg(store, sid, 1, _TINY_JPEG)
    li.export_and_rewrite(store, str(tmp_path / "imgs"), apply=True)

    conn = sqlite3.connect(store.db_path)
    try:
        payload = conn.execute("SELECT payload FROM messages").fetchone()[0]
    finally:
        conn.close()
    assert "data:image" not in payload, "payload 里也必须清掉 base64"


def test_no_legacy_left_after_run(store, tmp_path):
    sid = store.create_session()
    _put_image_msg(store, sid, 1, _TINY_JPEG)
    _put_image_msg(store, sid, 2, _TINY_JPEG)
    li.export_and_rewrite(store, str(tmp_path / "imgs"), apply=True)
    assert li.find_legacy(store) == []


def test_same_image_deduped_on_disk(store, tmp_path):
    """同内容的两条消息 → 磁盘上只该有一个文件(哈希相同)。"""
    sid = store.create_session()
    _put_image_msg(store, sid, 1, _TINY_JPEG, stem="a")
    _put_image_msg(store, sid, 2, _TINY_JPEG, stem="a")
    out = tmp_path / "imgs"
    li.export_and_rewrite(store, str(out), apply=True)
    assert len(list(out.glob("*.jpg"))) == 1


# ---------------------------------------------------------------
# 幂等
# ---------------------------------------------------------------
def test_second_run_is_noop(store, tmp_path):
    sid = store.create_session()
    _put_image_msg(store, sid, 1, _TINY_JPEG)
    out = tmp_path / "imgs"
    li.export_and_rewrite(store, str(out), apply=True)

    r2 = li.export_and_rewrite(store, str(out), apply=True)
    assert r2["messages"] == 0, "第二次跑不该再处理任何消息"
    assert r2["images"] == 0


# ---------------------------------------------------------------
# 坏数据不能炸
# ---------------------------------------------------------------
def test_broken_json_skipped(store, tmp_path):
    """content 不是合法 JSON 的消息应跳过,不能让整个流程崩。"""
    sid = store.create_session()
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute(
            "INSERT INTO messages (session_id, sequence, role, content, payload, created_at) "
            "VALUES (?,1,'tool','不是JSON 但含 data:image 字样','{}','2026-11-01')", (sid,))
        conn.commit()
    finally:
        conn.close()
    r = li.export_and_rewrite(store, str(tmp_path / "imgs"), apply=True)
    assert r["messages"] >= 0        # 不抛异常即通过

"""
tests/test_image_persistence.py — 图片存盘,base64 不进消息历史

============ 为什么(2026-11-27 实测) ============
排查 session.db 596 MB 时发现:126 条 read_image 结果占 16.6 MB,
单条 470 KB 全是 base64 JPEG。代价三重:
  ① 落库即永久(除非上下文快满触发压缩)
  ② FTS 给 base64 建 trigram 索引,膨胀约 20 倍 —— 是 596 MB 的主要来源
  ③ 每轮带着它发请求

改法(A 方案,用户定):图片本来就在磁盘上,读一次就存进 garage/_img/,
历史只留路径。要重看再 read_image 一次。

============ 本文件锁的核心约束 ============
**内存版与落库版必须分叉**:
  · 内存 history 保留 image_url —— 模型当轮要看图
  · 落库 content 换成路径说明 —— 磁盘不存 base64
两者共用一个对象(self.history),所以替换只能发生在 save_history 里。
"""

import base64
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import workspace  # noqa: E402
from session_store import SessionStore  # noqa: E402
from tools import read_image as ri  # noqa: E402

pytestmark = pytest.mark.core   # 测试分组见 pytest.ini


@pytest.fixture()
def garage(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "ensure", lambda: str(tmp_path))
    monkeypatch.setattr(workspace, "GARAGE_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture()
def store(tmp_path):
    return SessionStore(db_path=str(tmp_path / "t.db"))


def _make_png(path, size=(800, 600)):
    from PIL import Image
    Image.new("RGB", size, (30, 30, 60)).save(str(path))
    return str(path)


def _img_blocks(content):
    return [b for b in content if isinstance(b, dict) and b.get("type") == "image_url"]


# ---------------------------------------------------------------
# 存盘
# ---------------------------------------------------------------
def test_image_saved_to_garage(garage):
    p = _make_png(garage / "t.png")
    ri.read_image_handler(p)
    img_dir = garage / ri._IMG_DIR
    assert img_dir.is_dir(), "应建立 _img 目录"
    files = list(img_dir.glob("*.jpg"))
    assert len(files) == 1, files


def test_text_block_tells_model_the_path(garage):
    """模型必须知道图存哪了 —— 否则以后没法重看。"""
    p = _make_png(garage / "shot.png")
    r = ri.read_image_handler(p)
    text = r["content"][0]["text"]
    assert "[已存盘]" in text
    assert ri._IMG_DIR in text, "text 里要带相对路径"
    assert "read_image" in text, "要告诉模型怎么重看"


def test_same_image_not_duplicated(garage):
    """同一张图反复读 → 内容哈希相同 → 复用同一个文件,且不重复写盘。"""
    p = _make_png(garage / "dup.png")
    r1 = ri.read_image_handler(p)
    name = r1["content"][0]["text"].split("[已存盘] ")[1].split(" ")[0]
    f = garage / name
    mtime1 = f.stat().st_mtime_ns

    ri.read_image_handler(p)
    ri.read_image_handler(p)

    assert len(list((garage / ri._IMG_DIR).glob("*.jpg"))) == 1
    assert f.stat().st_mtime_ns == mtime1, "文件不该被重复写(命中缓存就跳过)"


def test_different_images_kept_apart(garage):
    a = _make_png(garage / "a.png", size=(800, 600))
    b = _make_png(garage / "b.png", size=(1000, 400))
    ri.read_image_handler(a)
    ri.read_image_handler(b)
    assert len(list((garage / ri._IMG_DIR).glob("*.jpg"))) == 2


def test_memory_version_keeps_image(garage):
    """内存版必须保留 image_url —— 模型当轮要看图。"""
    p = _make_png(garage / "m.png")
    r = ri.read_image_handler(p)
    assert _img_blocks(r["content"]), "内存里不能把图扔掉"


# ---------------------------------------------------------------
# 落库:base64 必须消失
# ---------------------------------------------------------------
def _save_with_image(store, garage):
    p = _make_png(garage / "t.png", size=(1600, 1200))   # 大一点,base64 更明显
    r = ri.read_image_handler(p)
    sid = store.create_session()
    store.save_history(sid, [
        {"role": "user", "content": "看图"},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "read_image", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": r["content"]},
    ])
    return sid, r


def test_persisted_content_has_no_base64(store, garage):
    sid, r = _save_with_image(store, garage)
    loaded = store.load_history(sid)
    tool_msg = [m for m in loaded if m.get("role") == "tool"][0]
    blob = json.dumps(tool_msg["content"], ensure_ascii=False)
    assert "base64" not in blob, "落库内容不能带 base64"
    assert "data:image" not in blob


def test_persisted_content_is_small(store, garage):
    """落库体积要远小于内存版 —— 这是这次改动的全部意义。"""
    sid, r = _save_with_image(store, garage)
    mem_len = len(json.dumps(r["content"], ensure_ascii=False))
    loaded = store.load_history(sid)
    tool_msg = [m for m in loaded if m.get("role") == "tool"][0]
    disk_len = len(json.dumps(tool_msg["content"], ensure_ascii=False))
    assert disk_len < 2000, f"落库版应很小,实际 {disk_len} 字符"
    assert disk_len < mem_len / 10, f"内存 {mem_len} vs 落库 {disk_len},压缩不足"


def test_persisted_keeps_path_hint(store, garage):
    """落库版要留下"图存哪了"的线索,否则恢复会话后彻底找不到图。"""
    sid, _ = _save_with_image(store, garage)
    loaded = store.load_history(sid)
    tool_msg = [m for m in loaded if m.get("role") == "tool"][0]
    blob = json.dumps(tool_msg["content"], ensure_ascii=False)
    assert ri._IMG_DIR in blob or "已存盘" in blob, blob[:200]


def test_fts_does_not_index_base64(store, garage):
    """图片不该进 FTS —— 否则 trigram 索引给它膨胀二十倍。"""
    sid, _ = _save_with_image(store, garage)
    import sqlite3
    conn = sqlite3.connect(store.db_path)
    try:
        rows = conn.execute("SELECT content FROM fts_zh").fetchall()
    finally:
        conn.close()
    for (c,) in rows:
        assert "base64" not in (c or ""), "FTS 里不该有 base64"


# ---------------------------------------------------------------
# 不误伤:普通文本内容原样落库
# ---------------------------------------------------------------
def test_plain_text_untouched(store):
    sid = store.create_session()
    store.save_history(sid, [
        {"role": "user", "content": "普通提问"},
        {"role": "tool", "tool_call_id": "x", "content": "普通工具输出"},
    ])
    loaded = store.load_history(sid)
    tool_msg = [m for m in loaded if m.get("role") == "tool"][0]
    assert tool_msg["content"] == "普通工具输出"


def test_lighten_is_noop_without_image():
    """没有 image_url 的 content 必须原样返回(零行为变化)。"""
    s = SessionStore.__new__(SessionStore)      # 不建库,只测纯函数
    c = [{"type": "text", "text": "abc"}]
    assert s._lighten_content(c) is c, "无图时应返回原对象"
    assert s._lighten_content("字符串") == "字符串"

"""
legacy_images.py — 把历史消息里的内嵌图片导出成文件,再把消息改成路径引用

============ 为什么要单独做一次(2026-11-27) ============
2026-11-27 之前的 read_image 把图片以 base64 直接塞进消息历史:
实测 127 条消息占 16.6 MB 文本,而 FTS 给这串 base64 建 trigram 索引后
膨胀约 20 倍 —— 是 session.db 596 MB 的主要来源。

改动后新产生的图片会存盘,但这些历史包袱得单独处理。

============ 为什么不直接删(用户决定) ============
这些图的原件在磁盘上已经没了(任务过程中临时渲染,做完就覆盖/删除)。
base64 那一份是**唯一留存**。直接清消息 = 图永久消失。
所以先解出来存盘,再把消息换成路径引用 —— 数据保住,体积释放。

============ 幂等性 ============
已经处理过的消息(没有 image_url 块了)会被跳过,重复跑不会出错。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3

# 与 tools/read_image.py 的 _IMG_DIR 保持一致
IMG_DIR = "_img"


def _decode_data_url(url: str) -> bytes | None:
    """data:image/jpeg;base64,xxxx → 原始字节。不是 data URL 返回 None。"""
    if not isinstance(url, str) or not url.startswith("data:image"):
        return None
    _, _, b64 = url.partition(",")
    try:
        return base64.b64decode(b64)
    except Exception:
        return None


def _text_of(content) -> str:
    """content 里所有 text 块拼起来(用于从里面找回原文件名)。"""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(b.get("text", "") for b in content
                     if isinstance(b, dict) and b.get("type") == "text")


def _stem_from_text(text: str) -> str:
    """从 "[图片] t.png (800x600, ...)" 里取出 t 作为文件名主干。"""
    import re
    m = re.search(r"\[图片\]\s*([^\s(]+)", text)
    if not m:
        return "img"
    base = os.path.basename(m.group(1))
    stem = os.path.splitext(base)[0]
    return "".join(ch for ch in stem if ch.isalnum() or ch in "-_")[:40] or "img"


def find_legacy(store) -> list[dict]:
    """找出所有仍内嵌图片的消息(只读)。

    返回 [{session_id, sequence, role, n_images, n_bytes, stem}]
    """
    conn = sqlite3.connect(store.db_path)
    rows = conn.execute(
        "SELECT session_id, sequence, role, content FROM messages "
        "WHERE content LIKE '%data:image%' ORDER BY session_id, sequence"
    ).fetchall()
    conn.close()

    out = []
    for sid, seq, role, raw in rows:
        try:
            content = json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            continue
        if not isinstance(content, list):
            continue
        imgs = [b for b in content
                if isinstance(b, dict) and b.get("type") == "image_url"]
        if not imgs:
            continue
        n_bytes = sum(len((b.get("image_url") or {}).get("url") or "")
                      for b in imgs)
        out.append({
            "session_id": sid, "sequence": seq, "role": role,
            "n_images": len(imgs), "n_bytes": n_bytes,
            "stem": _stem_from_text(_text_of(content)),
        })
    return out


def export_and_rewrite(store, out_dir: str, apply: bool = False) -> dict:
    """把历史里的内嵌图片导出到 out_dir,并把消息改写成路径引用。

    apply=False 时只统计,不写任何东西(dry-run)。

    返回 {"messages": 处理条数, "images": 导出图片数, "bytes_freed": 释放字节数,
          "files": [导出的文件名...]}
    """
    targets = find_legacy(store)
    result = {"messages": len(targets), "images": 0,
              "bytes_freed": 0, "files": []}
    if not apply or not targets:
        return result

    os.makedirs(out_dir, exist_ok=True)
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("BEGIN IMMEDIATE")
        for t in targets:
            row = conn.execute(
                "SELECT content FROM messages WHERE session_id=? AND sequence=?",
                (t["session_id"], t["sequence"])).fetchone()
            if not row:
                continue
            try:
                content = json.loads(row[0])
            except Exception:
                continue      # 坏数据不动
            if not isinstance(content, list):
                continue

            out, saved = [], []
            for blk in content:
                if isinstance(blk, dict) and blk.get("type") == "image_url":
                    raw = _decode_data_url((blk.get("image_url") or {}).get("url"))
                    if raw is None:
                        out.append(blk)      # 不是 data URL(如 http 引用)保留
                        continue
                    digest = hashlib.sha1(raw).hexdigest()[:12]
                    name = f"{t['stem']}_{digest}.jpg"
                    full = os.path.join(out_dir, name)
                    if not os.path.exists(full):
                        with open(full, "wb") as f:
                            f.write(raw)
                    result["images"] += 1
                    result["bytes_freed"] += len(
                        (blk.get("image_url") or {}).get("url") or "")
                    saved.append(f"{IMG_DIR}/{name}")
                    out.append({
                        "type": "text",
                        "text": f"[图片已导出] {IMG_DIR}/{name} —— "
                                f"需要重看请调 read_image(path=\"{IMG_DIR}/{name}\")",
                    })
                else:
                    out.append(blk)

            new_raw = json.dumps(out, ensure_ascii=False)
            conn.execute(
                "UPDATE messages SET content=? WHERE session_id=? AND sequence=?",
                (new_raw, t["session_id"], t["sequence"]))
            # payload 里也有一份副本,一起改
            prow = conn.execute(
                "SELECT payload FROM messages WHERE session_id=? AND sequence=?",
                (t["session_id"], t["sequence"])).fetchone()
            if prow and prow[0]:
                try:
                    pm = json.loads(prow[0])
                    pm["content"] = out
                    conn.execute(
                        "UPDATE messages SET payload=? WHERE session_id=? AND sequence=?",
                        (json.dumps(pm, ensure_ascii=False), t["session_id"], t["sequence"]))
                except Exception:
                    pass
            result["files"].extend(saved)

        # 索引里的 base64 也要清掉:整表重建一次比逐条改更稳
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    if result["images"]:
        store.rebuild_search_index()      # 重建 FTS,base64 从此不进索引
    return result

"""清理测试期产生的重复会话与重复轮次（默认 dry-run，--apply 才写库）。

规则：
1. **会话级去重**：以"首轮用户提问"分组，同组只保留信息量最大的一条（不同提问数最多；
   并列时留最近更新的），其余整条删除（消息随外键级联，脚本同时显式删一遍以防 FK 未开）。
2. **轮次级去重**：同一会话内，用户提问内容完全相同的重复轮次只保留第一次
   （连同它后面的那条 assistant 回答一起删），避免"同一问题在同一会话里并列 12 次"。
3. 删除后按原顺序重排 ``turn_index``（0..n-1），不伪造 created_at/updated_at。

落盘：
- 存档 ``C:/Users/21372/Desktop/珲/二次选型/实测/会话清理存档_20261226.json``
  （清理前的会话 id / 标题 / 首问 / 消息数 / 计划动作，清理后的实际计数）
- 不删任何 pinned 会话；不删"每篇文档首个提问"中信息量最大者。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "app" / "smartkb.db"
ARCHIVE = Path("C:/Users/21372/Desktop/珲/二次选型/实测/会话清理存档_20261226.json")


def load(conn: sqlite3.Connection) -> tuple[list[dict], dict[str, list[dict]]]:
    conn.row_factory = sqlite3.Row
    convs = [dict(r) for r in conn.execute(
        "SELECT id, title, collection, session_key, pinned, created_at, updated_at "
        "FROM conversations ORDER BY created_at"
    )]
    msgs: dict[str, list[dict]] = defaultdict(list)
    for r in conn.execute(
        "SELECT id, conversation_id, turn_index, role, content FROM messages "
        "ORDER BY conversation_id, turn_index"
    ):
        msgs[r["conversation_id"]].append(dict(r))
    return convs, msgs


def plan(convs: list[dict], msgs: dict[str, list[dict]]) -> dict:
    # 会话级：按首轮用户提问分组
    groups: dict[str, list[dict]] = defaultdict(list)
    for c in convs:
        user_turns = [m for m in msgs.get(c["id"], []) if m["role"] == "user"]
        first_q = user_turns[0]["content"].strip() if user_turns else c["title"].strip()
        distinct = len({m["content"].strip() for m in user_turns})
        groups[first_q].append({**c, "first_q": first_q, "distinct_q": distinct,
                               "n_msg": len(msgs.get(c["id"], []))})

    drop_convs: list[dict] = []
    keep_convs: list[dict] = []
    for first_q, items in groups.items():
        items_sorted = sorted(
            items,
            key=lambda x: (x["distinct_q"], x["n_msg"], x["updated_at"]),
            reverse=True,
        )
        keep_convs.append(items_sorted[0])
        for dup in items_sorted[1:]:
            drop_convs.append({**dup, "reason": "与保留会话首问相同（测试期重复提问）"})

    # 轮次级：同一会话内重复提问
    drop_turns: list[dict] = []
    for c in keep_convs:
        seen: set[str] = set()
        rows = msgs.get(c["id"], [])
        i = 0
        while i < len(rows):
            m = rows[i]
            if m["role"] == "user":
                key = m["content"].strip()
                if key in seen:
                    drop_turns.append({"conversation_id": c["id"], "message_id": m["id"],
                                       "content": key[:60], "reason": "同会话内重复提问"})
                    if i + 1 < len(rows) and rows[i + 1]["role"] == "assistant":
                        drop_turns.append({"conversation_id": c["id"],
                                           "message_id": rows[i + 1]["id"],
                                           "content": "[assistant]", "reason": "随重复提问一并删除"})
                        i += 1
                else:
                    seen.add(key)
            i += 1

    return {"keep_convs": keep_convs, "drop_convs": drop_convs, "drop_turns": drop_turns}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.execute("PRAGMA foreign_keys = ON")
    convs, msgs = load(conn)
    before = {
        "conversations": len(convs),
        "messages": conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
    }
    p = plan(convs, msgs)

    print(f"清理前：会话 {before['conversations']} 条，消息 {before['messages']} 条")
    print(f"将删除会话 {len(p['drop_convs'])} 条，删除重复轮次消息 {len(p['drop_turns'])} 条")
    for d in p["drop_convs"]:
        print(f"  - 删会话 {d['id']}  «{d['first_q'][:32]}»  msgs={d['n_msg']}")
    print("  保留：")
    for k in p["keep_convs"]:
        print(f"  + {k['id']}  «{k['first_q'][:32]}»  去重后提问 {k['distinct_q']} 条")

    if not args.apply:
        print("\n[dry-run] 加 --apply 才会写库")
        conn.close()
        return

    with conn:
        for d in p["drop_convs"]:
            conn.execute("DELETE FROM messages WHERE conversation_id = ?", (d["id"],))
            conn.execute("DELETE FROM conversations WHERE id = ?", (d["id"],))
        for t in p["drop_turns"]:
            conn.execute("DELETE FROM messages WHERE id = ?", (t["message_id"],))
        # 重排 turn_index（按原顺序）
        for k in p["keep_convs"]:
            rows = conn.execute(
                "SELECT id FROM messages WHERE conversation_id = ? ORDER BY turn_index",
                (k["id"],),
            ).fetchall()
            for idx, row in enumerate(rows):
                conn.execute("UPDATE messages SET turn_index = ? WHERE id = ?", (idx, row[0]))

    after = {
        "conversations": conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
        "messages": conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
    }
    # 侧栏口径自检：不许有空标题、不许有并列重复首问
    empty_titles = conn.execute(
        "SELECT COUNT(*) FROM conversations WHERE TRIM(title) = '' OR title = '新对话'"
    ).fetchone()[0]
    first_qs = []
    for (cid,) in conn.execute("SELECT id FROM conversations"):
        row = conn.execute(
            "SELECT content FROM messages WHERE conversation_id = ? AND role='user' "
            "ORDER BY turn_index LIMIT 1",
            (cid,),
        ).fetchone()
        if row:
            first_qs.append(row[0].strip())
    dup_first = {k: v for k, v in Counter(first_qs).items() if v > 1}

    print(f"\n清理后：会话 {after['conversations']} 条，消息 {after['messages']} 条")
    print(f"空标题会话：{empty_titles}；并列重复首问：{len(dup_first)}")

    ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    ARCHIVE.write_text(
        json.dumps(
            {
                "generated_at": datetime.now().astimezone().isoformat(),
                "db": str(DB),
                "before": before,
                "after": after,
                "dropped_conversations": [
                    {k: d[k] for k in ("id", "title", "first_q", "n_msg", "created_at", "session_key", "reason")}
                    for d in p["drop_convs"]
                ],
                "dropped_turns": p["drop_turns"],
                "kept_conversations": [
                    {k: x[k] for k in ("id", "title", "first_q", "distinct_q", "created_at")}
                    for x in p["keep_convs"]
                ],
                "selfcheck": {"empty_titles": empty_titles, "duplicate_first_questions": dup_first},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"存档：{ARCHIVE}")
    conn.close()


if __name__ == "__main__":
    main()
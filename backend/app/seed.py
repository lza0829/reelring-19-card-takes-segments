from __future__ import annotations
from app.db import connect, init_schema


def seed_if_empty() -> None:
    conn = connect()
    try:
        init_schema(conn)
        n = conn.execute("SELECT COUNT(*) AS c FROM cameras").fetchone()["c"]
        if n:
            conn.commit()
            return
        conn.execute("INSERT INTO ring_rules(id, frames_per_seg, full_policy) VALUES (1, 4, '覆盖最旧')")
        conn.execute(
            "INSERT INTO cameras(id, name, mount, rec_state, disc_slots) VALUES (1,'前挡','前风挡','停录',6)"
        )
        conn.execute(
            "INSERT INTO cameras(id, name, mount, rec_state, disc_slots) VALUES (2,'后挡','后风挡','停录',4)"
        )
        conn.execute("INSERT INTO media_cards(id, camera_id, label, slot_count) VALUES (1, 1, '前卡', 6)")
        conn.execute("INSERT INTO media_cards(id, camera_id, label, slot_count) VALUES (2, 2, '后卡', 4)")
        conn.execute(
            """INSERT INTO segments(camera_id, card_id, slot_no, seq, state, frames, index_state, opened_at, sealed_at)
               VALUES (1, 1, 0, 1, '已封口', 4, '已提交', '2026-12-01T01:00:00Z', '2026-12-01T01:04:00Z')"""
        )
        conn.execute(
            "INSERT INTO index_lines(segment_id, camera_id, state, at) VALUES (1, 1, '已提交', '2026-12-01T01:04:00Z')"
        )
        conn.execute(
            """INSERT INTO segments(camera_id, card_id, slot_no, seq, state, frames, index_state, opened_at, sealed_at)
               VALUES (1, 1, 1, 2, '已封口', 4, '已提交', '2026-12-01T01:04:00Z', '2026-12-01T01:08:00Z')"""
        )
        conn.execute(
            "INSERT INTO index_lines(segment_id, camera_id, state, at) VALUES (2, 1, '已提交', '2026-12-01T01:08:00Z')"
        )
        conn.commit()
    finally:
        conn.close()

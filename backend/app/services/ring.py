from __future__ import annotations
import json
import os
from fastapi import HTTPException
from app.services.common import now_iso, row_dict

# 本单（reelring-19-card-takes-segments）只贯彻一种归属：
#   **段跟着卡走**。整张卡从一台机位改到另一台时，卡上的段（以及它们的索引行）
#   一起改到新机位名下；原机位圆盘不再画出这些段，新机位圆盘把它们画出来。
# 另一种候选「段留在原机位、前挡拿到空卡」只作为改挂对拍的相反参照存在，
# 不进入本服务的实际行为。
MOVE_POLICY = "跟着卡走"

# 改挂半截故障注入点（仅供走查/测试）。置成阶段名，可在指定步骤后让整笔回退：
#   after_card      —— 卡面归属已改，段还没跟过去；
#   after_segments  —— 卡面与段的机位都改了，索引还留在原说法；
#   after_index     —— 索引也改了，账本还没落。
CARD_MOVE_FAULT_ENV = "REELRING_CARD_MOVE_FAULT"


def _move_fault(stage: str) -> None:
    if os.environ.get(CARD_MOVE_FAULT_ENV) == stage:
        raise HTTPException(
            500, f"改挂中途失败（{stage}）：机位归属与两台圆盘必须回到改前"
        )


def rules(conn):
    return conn.execute("SELECT * FROM ring_rules WHERE id=1").fetchone()


def camera(conn, camera_id: int):
    row = conn.execute("SELECT * FROM cameras WHERE id=?", (camera_id,)).fetchone()
    if not row:
        raise HTTPException(404, "机位不存在")
    return row


def cards_for(conn, camera_id: int):
    """这台机位名下登记着的卡。改挂过来的卡会和它自己原来的卡并排在这里。"""
    return conn.execute(
        "SELECT * FROM media_cards WHERE camera_id=? ORDER BY id", (camera_id,)
    ).fetchall()


def card_for(conn, camera_id: int):
    rows = cards_for(conn, camera_id)
    if not rows:
        raise HTTPException(404, "这台机位没有卡")
    return rows[0]


def open_segment(conn, camera_id: int):
    return conn.execute(
        "SELECT * FROM segments WHERE camera_id=? AND state='写入中' ORDER BY id DESC LIMIT 1",
        (camera_id,),
    ).fetchone()


def _next_seq(conn, camera_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(seq),0)+1 AS n FROM segments WHERE camera_id=?",
        (camera_id,),
    ).fetchone()
    return int(row["n"])


def _used_slots(conn, card_id: int) -> set[int]:
    rows = conn.execute(
        "SELECT slot_no FROM segments WHERE card_id=? AND state IN ('写入中','已封口')",
        (card_id,),
    ).fetchall()
    return {int(r["slot_no"]) for r in rows}


def alloc_slot(conn, camera_id: int):
    """在这台机位自己名下的卡里挑一个槽。绝不向别的机位借槽（那是另一张单）。"""
    cards = cards_for(conn, camera_id)
    if not cards:
        raise HTTPException(409, "这台机位没有卡，不能开段")
    for card in cards:
        used = _used_slots(conn, int(card["id"]))
        for n in range(int(card["slot_count"])):
            if n not in used:
                return int(card["id"]), n
    rule = rules(conn)
    if rule["full_policy"] != "覆盖最旧":
        raise HTTPException(409, "卡满，按停录停下")
    oldest = conn.execute(
        """SELECT s.* FROM segments s
           JOIN media_cards m ON m.id=s.card_id
           WHERE m.camera_id=? AND s.state='已封口'
           ORDER BY s.seq ASC, s.id ASC LIMIT 1""",
        (camera_id,),
    ).fetchone()
    if not oldest:
        old_by_owner = conn.execute(
            "SELECT * FROM segments WHERE camera_id=? AND state='已封口' ORDER BY seq ASC LIMIT 1",
            (camera_id,),
        ).fetchone()
        oldest = old_by_owner
    if not oldest:
        raise HTTPException(409, "没有可覆盖的封口片段")
    conn.execute("UPDATE segments SET state='已覆盖', index_state='作废' WHERE id=?", (oldest["id"],))
    conn.execute(
        "UPDATE index_lines SET state='作废', at=? WHERE segment_id=? AND state='已提交'",
        (now_iso(), oldest["id"]),
    )
    return int(oldest["card_id"]), int(oldest["slot_no"])


def start_rec(conn, camera_id: int):
    camera(conn, camera_id)
    conn.execute("UPDATE cameras SET rec_state='录制中' WHERE id=?", (camera_id,))
    return row_dict(camera(conn, camera_id))


def stop_rec(conn, camera_id: int):
    camera(conn, camera_id)
    conn.execute("UPDATE cameras SET rec_state='停录' WHERE id=?", (camera_id,))
    return row_dict(camera(conn, camera_id))


def _receipt(conn, segment_id: int):
    """采集回执：这段的文件在哪张卡、归哪台机位。"""
    row = conn.execute(
        """SELECT s.*, c.name AS camera_name, m.label AS card_label,
                  mc.name AS card_camera_name
           FROM segments s
           JOIN cameras c ON c.id=s.camera_id
           LEFT JOIN media_cards m ON m.id=s.card_id
           LEFT JOIN cameras mc ON mc.id=m.camera_id
           WHERE s.id=?""",
        (segment_id,),
    ).fetchone()
    return row_dict(row)


def push_frame(conn, camera_id: int):
    cam = camera(conn, camera_id)
    if cam["rec_state"] != "录制中":
        raise HTTPException(409, "机位未在录制")
    rule = rules(conn)
    seg = open_segment(conn, camera_id)
    if not seg:
        card_id, slot = alloc_slot(conn, camera_id)
        cur = conn.execute(
            """INSERT INTO segments(camera_id, card_id, slot_no, seq, state, frames, index_state, opened_at)
               VALUES (?,?,?,?,'写入中',0,'未提交',?)""",
            (camera_id, card_id, slot, _next_seq(conn, camera_id), now_iso()),
        )
        conn.execute(
            "INSERT INTO index_lines(segment_id, camera_id, state, at) VALUES (?,?,?,?)",
            (cur.lastrowid, camera_id, "未提交", now_iso()),
        )
        seg = conn.execute("SELECT * FROM segments WHERE id=?", (cur.lastrowid,)).fetchone()
    frames = int(seg["frames"]) + 1
    if frames >= int(rule["frames_per_seg"]):
        conn.execute(
            """UPDATE segments
               SET frames=?, state='已封口', index_state='已提交', sealed_at=?
               WHERE id=?""",
            (frames, now_iso(), seg["id"]),
        )
        conn.execute(
            "UPDATE index_lines SET state='已提交', at=? WHERE segment_id=? AND state='未提交'",
            (now_iso(), seg["id"]),
        )
    else:
        conn.execute("UPDATE segments SET frames=? WHERE id=?", (frames, seg["id"]))
    return _receipt(conn, seg["id"])


def power_cut(conn, camera_id: int):
    camera(conn, camera_id)
    seg = open_segment(conn, camera_id)
    if seg:
        conn.execute("UPDATE segments SET state='空洞' WHERE id=?", (seg["id"],))
        conn.execute("UPDATE cameras SET rec_state='停录' WHERE id=?", (camera_id,))
        result = "在写片段变成空洞，索引仍未提交"
        seg_id = seg["id"]
    else:
        result = "没有在写片段"
        seg_id = None
    cur = conn.execute(
        "INSERT INTO power_cuts(camera_id, segment_id, result, at) VALUES (?,?,?,?)",
        (camera_id, seg_id, result, now_iso()),
    )
    return row_dict(conn.execute("SELECT * FROM power_cuts WHERE id=?", (cur.lastrowid,)).fetchone())


def _slot_entry(seg, card, n: int) -> dict:
    return {
        "slot_no": n,
        "card_id": int(card["id"]),
        "card_label": card["label"],
        "state": seg["state"] if seg else "空",
        "seq": seg["seq"] if seg else None,
        "frames": seg["frames"] if seg else 0,
        "index_state": seg["index_state"] if seg else None,
        "segment_id": seg["id"] if seg else None,
        "segment_camera_id": seg["camera_id"] if seg else None,
        "segment_camera_name": seg["segment_camera_name"] if seg else None,
    }


def _empty_slot_entry(n: int) -> dict:
    return {
        "slot_no": n,
        "card_id": None,
        "card_label": None,
        "state": "空",
        "seq": None,
        "frames": 0,
        "index_state": None,
        "segment_id": None,
        "segment_camera_id": None,
        "segment_camera_name": None,
    }


def ring_face(conn, camera_id: int):
    """一台机位的圆盘。

    圆盘画哪些段，只听**段自己归属的机位**（segments.camera_id），不按卡面名皮画。
    卡改挂「跟着卡走」时段的机位一起改到新机位，于是段只在新机位圆盘上出现；
    若卡面改了而段留在原机位，段仍只在原机位圆盘上，绝不会两台都画。
    圆盘上出现哪些卡：登记在这台机位名下的卡，以及这台机位下设在该卡上的段
    （卡面若落后于段，圆盘仍按段画，不凭空丢掉）。槽位数取卡自己的。
    """
    cam = camera(conn, camera_id)
    held_cards = cards_for(conn, camera_id)
    seg_cards = conn.execute(
        """SELECT DISTINCT m.* FROM segments s
           JOIN media_cards m ON m.id=s.card_id
           WHERE s.camera_id=? AND s.card_id IS NOT NULL""",
        (camera_id,),
    ).fetchall()
    cards = list(held_cards)
    seen = {int(c["id"]) for c in cards}
    for c in seg_cards:
        if int(c["id"]) not in seen:
            cards.append(c)
            seen.add(int(c["id"]))

    slots = []
    card_groups = []
    if cards:
        for card in cards:
            segs = conn.execute(
                """SELECT s.*, c.name AS segment_camera_name
                   FROM segments s
                   JOIN cameras c ON c.id=s.camera_id
                   WHERE s.card_id=? AND s.camera_id=?
                     AND s.state IN ('写入中','已封口','空洞')
                   ORDER BY s.id DESC""",
                (int(card["id"]), int(camera_id)),
            ).fetchall()
            by_slot = {}
            for s in segs:
                by_slot.setdefault(int(s["slot_no"]), s)
            group_slots = [
                _slot_entry(by_slot.get(n), card, n) for n in range(int(card["slot_count"]))
            ]
            slots.extend(group_slots)
            card_groups.append({"card": row_dict(card), "slots": group_slots})
    else:
        # 这张机位名下没有卡：圆盘还在，位置留空，但不画任何段。
        # （段的机位若还留在别处，段只在别处圆盘上出现，不会两台都画。）
        frame = int(cam["disc_slots"] or 4)
        slots = [_empty_slot_entry(n) for n in range(frame)]
    return {
        "camera": row_dict(cam),
        "card": row_dict(cards[0]) if cards else None,
        "cards": [row_dict(c) for c in cards],
        "disc_slots": int(cam["disc_slots"] or 4),
        "card_groups": card_groups,
        "rules": row_dict(rules(conn)),
        "slots": slots,
    }


def move_card(conn, card_id: int, to_camera_id: int):
    """把整张卡从一台机位改到另一台名下，一次裁决、整笔落账。

    本单只听「跟着卡走」：
      * 卡面机位归属改到新机位；
      * 卡上的段（文件）机位归属一起改到新机位；
      * 这些段的索引行也改到新机位，索引状态原样保留（已提交仍是已提交）；
      * 卡上只要还有「写入中」的段就拒绝，帧数、状态、两台圆盘都不动；
      * 卡面与索引任何一处落在半截，整笔事务回退，机位归属和两台圆盘回到改前。
    """
    card = conn.execute("SELECT * FROM media_cards WHERE id=?", (int(card_id),)).fetchone()
    if not card:
        raise HTTPException(404, "卡不存在")
    target = camera(conn, to_camera_id)
    from_camera_id = int(card["camera_id"])
    if from_camera_id == int(to_camera_id):
        raise HTTPException(409, f"这张卡已经登记在「{target['name']}」名下")

    writing = conn.execute(
        "SELECT id, frames FROM segments WHERE card_id=? AND state='写入中' ORDER BY id",
        (int(card_id),),
    ).fetchall()
    if writing:
        raise HTTPException(
            409,
            "卡上还有写入中的段，不能改挂：段不动，写入中的帧数也不变",
        )

    segs = conn.execute(
        "SELECT id, state FROM segments WHERE card_id=? ORDER BY id", (int(card_id),)
    ).fetchall()
    seg_ids = [int(s["id"]) for s in segs]
    moved_sealed = sum(1 for s in segs if s["state"] == "已封口")

    # 第一步：卡面的机位归属改了。
    conn.execute("UPDATE media_cards SET camera_id=? WHERE id=?", (int(to_camera_id), int(card_id)))
    _move_fault("after_card")

    # 第二步：卡上的段（文件）跟卡走。
    conn.execute(
        "UPDATE segments SET camera_id=? WHERE card_id=?", (int(to_camera_id), int(card_id))
    )
    _move_fault("after_segments")

    # 第三步：索引不能还留在原机位的说法里。
    if seg_ids:
        conn.execute(
            "UPDATE index_lines SET camera_id=? WHERE segment_id IN ({})".format(
                ",".join("?" for _ in seg_ids)
            ),
            (int(to_camera_id), *seg_ids),
        )
    _move_fault("after_index")

    conn.execute(
        """INSERT INTO card_moves
               (card_id, from_camera_id, to_camera_id, verdict, reason,
                moved_segment_ids, moved_sealed, at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (
            int(card_id),
            from_camera_id,
            int(to_camera_id),
            MOVE_POLICY,
            "整张卡改到新机位，卡上的段与索引一起跟着卡走",
            json.dumps(seg_ids, ensure_ascii=False),
            moved_sealed,
            now_iso(),
        ),
    )

    moved = conn.execute("SELECT * FROM media_cards WHERE id=?", (int(card_id),)).fetchone()
    return {
        "policy": MOVE_POLICY,
        "card": row_dict(moved),
        "from_camera_id": from_camera_id,
        "to_camera_id": int(to_camera_id),
        "from_camera": row_dict(camera(conn, from_camera_id)),
        "to_camera": row_dict(target),
        "moved_segments": seg_ids,
        "moved_sealed": moved_sealed,
        # 改挂后两台圆盘各刷新一次，返回的就是它们此刻的画法。
        "from_face": ring_face(conn, from_camera_id),
        "to_face": ring_face(conn, int(to_camera_id)),
    }


def list_card_moves(conn):
    rows = conn.execute(
        """SELECT cm.*, c.label AS card_label
           FROM card_moves cm LEFT JOIN media_cards c ON c.id=cm.card_id
           ORDER BY cm.id DESC"""
    ).fetchall()
    return [row_dict(r) for r in rows]

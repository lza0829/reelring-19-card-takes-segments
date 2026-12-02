from __future__ import annotations
import os
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("REELRING_DB", "/tmp/rr19-pytest-bootstrap.db")

import app.config as cfg  # noqa: E402
import app.db as dbmod  # noqa: E402
from app.seed import seed_if_empty  # noqa: E402
from app.services import ring  # noqa: E402


@pytest.fixture()
def fresh_db(tmp_path):
    path = tmp_path / "reelring.db"
    dbmod.DB_PATH = path
    cfg.DB_PATH = path
    seed_if_empty()
    os.environ.pop(ring.CARD_MOVE_FAULT_ENV, None)
    yield path
    os.environ.pop(ring.CARD_MOVE_FAULT_ENV, None)


def _segs():
    with dbmod.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM segments ORDER BY id")]


def _idx():
    with dbmod.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM index_lines ORDER BY id")]


def _cards():
    with dbmod.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM media_cards ORDER BY id")]


def _face(camera_id):
    with dbmod.db() as conn:
        return ring.ring_face(conn, camera_id)


def _record(camera_id, n):
    with dbmod.db() as conn:
        per = int(conn.execute("SELECT frames_per_seg FROM ring_rules WHERE id=1").fetchone()["frames_per_seg"])
        conn.execute("UPDATE cameras SET rec_state='录制中' WHERE id=?", (camera_id,))
        for _ in range(n * per):
            ring.push_frame(conn, camera_id)


def _move(card_id, to_camera_id, fault=None):
    old = os.environ.pop(ring.CARD_MOVE_FAULT_ENV, None)
    if fault:
        os.environ[ring.CARD_MOVE_FAULT_ENV] = fault
    try:
        with dbmod.db() as conn:
            return ring.move_card(conn, card_id, to_camera_id)
    finally:
        os.environ.pop(ring.CARD_MOVE_FAULT_ENV, None)
        if old:
            os.environ[ring.CARD_MOVE_FAULT_ENV] = old


def _slots(camera_id):
    return [(s["card_label"], s["slot_no"], s["state"], s["segment_camera_id"]) for s in _face(camera_id)["slots"]]


def _seg_by_card_slot(card_id, slot_no):
    for s in _segs():
        if s["card_id"] == card_id and s["slot_no"] == slot_no:
            return s
    return None


def test_move_follow_card_moves_segments_and_index(fresh_db):
    _record(2, 2)  # 后卡槽 0、1 各录满一段
    result = _move(2, 1)
    assert result["moved_sealed"] == 2
    moved = [s for s in _segs() if s["card_id"] == 2]
    assert {s["camera_id"] for s in moved} == {1}
    assert {s["state"] for s in moved} == {"已封口"}
    assert {s["index_state"] for s in moved} == {"已提交"}
    for s in moved:
        line = next(i for i in _idx() if i["segment_id"] == s["id"])
        assert line["camera_id"] == 1
        assert line["state"] == "已提交"


def test_move_face_front_shows_rear_empties(fresh_db):
    _record(2, 2)
    _move(2, 1)
    front = {(s["card_label"], s["slot_no"]): s["state"] for s in _face(1)["slots"]}
    rear = {(s["card_label"], s["slot_no"]): s["state"] for s in _face(2)["slots"]}
    assert front[("后卡", 0)] == "已封口"
    assert front[("后卡", 1)] == "已封口"
    assert rear.get(("后卡", 0), "空") == "空"
    assert rear.get(("后卡", 1), "空") == "空"


def test_never_drawn_sealed_on_both_faces(fresh_db):
    _record(2, 2)
    _move(2, 1)
    for s in [x for x in _segs() if x["card_id"] == 2]:
        drawn = [
            cid
            for cid in (1, 2)
            for sl in _face(cid)["slots"]
            if sl["segment_id"] == s["id"] and sl["state"] == "已封口"
        ]
        assert drawn == [1]


def test_front_own_seals_preserved(fresh_db):
    _record(2, 2)
    before = {(s["camera_id"], s["card_id"], s["slot_no"], s["id"]) for s in _segs()}
    _move(2, 1)
    front_own = [s for s in _segs() if s["card_id"] == 1 and s["state"] == "已封口"]
    assert len(front_own) == 2
    assert {s["id"] for s in front_own} == {1, 2}


def test_writing_blocks_move_frames_unchanged(fresh_db):
    _record(2, 2)
    with dbmod.db() as conn:
        conn.execute("UPDATE cameras SET rec_state='录制中' WHERE id=2")
        ring.push_frame(conn, 2)
        ring.push_frame(conn, 2)
    writing = [s for s in _segs() if s["card_id"] == 2 and s["state"] == "写入中"]
    assert len(writing) == 1 and writing[0]["frames"] == 2
    with pytest.raises(HTTPException) as ei:
        _move(2, 1)
    assert ei.value.status_code == 409
    assert "写入中" in ei.value.detail
    still = [s for s in _segs() if s["card_id"] == 2 and s["state"] == "写入中"][0]
    assert still["frames"] == 2
    assert next(c for c in _cards() if c["id"] == 2)["camera_id"] == 2


def test_fault_after_segments_rolls_back(fresh_db):
    _record(2, 2)
    before = {
        "cards": _cards(),
        "segments": _segs(),
        "index": _idx(),
        "front": _face(1),
        "rear": _face(2),
    }
    with pytest.raises(HTTPException) as ei:
        _move(2, 1, fault="after_segments")
    assert ei.value.status_code == 500
    assert _cards() == before["cards"]
    assert _segs() == before["segments"]
    assert _idx() == before["index"]
    assert _face(1) == before["front"]
    assert _face(2) == before["rear"]


def test_other_card_segments_stay_rear(fresh_db):
    # 夹具里另给后挡一张旁卡，槽 0 放一段已封口。
    with dbmod.db() as conn:
        cur = conn.execute(
            "INSERT INTO media_cards(camera_id, label, slot_count) VALUES (2, '后旁卡', 2)"
        )
        side = cur.lastrowid
        s = conn.execute(
            """INSERT INTO segments(camera_id, card_id, slot_no, seq, state, frames, index_state, opened_at, sealed_at)
               VALUES (2, ?, 0, 1, '已封口', 4, '已提交', '2026-12-01T01:12:00Z', '2026-12-01T01:16:00Z')""",
            (side,),
        )
        conn.execute(
            "INSERT INTO index_lines(segment_id, camera_id, state, at) VALUES (?, 2, '已提交', '2026-12-01T01:16:00Z')",
            (s.lastrowid,),
        )
    _record(2, 1)
    _move(2, 1)
    others = [s for s in _segs() if s["card_id"] == side]
    assert others and {s["camera_id"] for s in others} == {2}
    for s in others:
        line = next(i for i in _idx() if i["segment_id"] == s["id"])
        assert line["camera_id"] == 2
    assert {(s["card_label"], s["slot_no"]) for s in _face(2)["slots"] if s["card_label"] == "后旁卡"}


def test_persistence_after_reboot(fresh_db):
    _record(2, 2)
    _move(2, 1)
    before = _face(1)
    seed_if_empty()  # 幂等：机位已存在，不重种
    assert _face(1) == before
    assert next(c for c in _cards() if c["id"] == 2)["camera_id"] == 1


def test_post_move_ingest_uses_moved_card(fresh_db):
    _record(2, 2)
    _move(2, 1)
    with dbmod.db() as conn:
        conn.execute("UPDATE cameras SET rec_state='录制中' WHERE id=1")
        receipt = ring.push_frame(conn, 1)
    # 新段可以落在前挡自己名下的任意一张卡的空槽上；关键是归属仍是前挡，
    # 且两张卡现在都登记在前挡名下。
    assert receipt["camera_id"] == 1
    assert receipt["card_id"] in {1, 2}
    line = next(i for i in _idx() if i["segment_id"] == receipt["id"])
    assert line["camera_id"] == 1
    drawn_on = [
        cid
        for cid in (1, 2)
        for sl in _face(cid)["slots"]
        if sl["segment_id"] == receipt["id"]
    ]
    assert drawn_on == [1]


def test_stay_on_old_card_reference_is_opposite(fresh_db):
    _record(2, 2)
    _move(2, 1)
    assert {s["camera_id"] for s in _segs() if s["card_id"] == 2} == {1}
    # 参照「留在原机位」：只改卡面、段不动，前挡拿到空卡——圆盘画法必须相反。
    with dbmod.db() as conn:
        conn.execute("UPDATE media_cards SET camera_id=2 WHERE id=2")
        conn.execute("UPDATE segments SET camera_id=2 WHERE card_id=2")
    front = {(s["card_label"], s["slot_no"]): s["state"] for s in _face(1)["slots"]}
    rear = {(s["card_label"], s["slot_no"]): s["state"] for s in _face(2)["slots"]}
    # 前挡已不画后卡（卡片不在前挡名下），后挡仍画着已封口。
    assert ("后卡", 0) not in front
    assert rear.get(("后卡", 0)) == "已封口"


def test_http_route_move(fresh_db):
    client = TestClient(__import__("app.main", fromlist=["app"]).app)
    _record(2, 2)
    res = client.post("/api/卡面/2/改挂", json={"to_camera_id": 1})
    assert res.status_code == 200
    body = res.json()
    assert body["policy"] == "跟着卡走"
    assert body["moved_sealed"] == 2
    card = next(c for c in client.get("/api/卡面").json() if c["id"] == 2)
    assert card["camera_name"] == "前挡"
    assert card["sealed"] == 2
    assert card["stranded"] == 0


def test_http_reject_writing(fresh_db):
    client = TestClient(__import__("app.main", fromlist=["app"]).app)
    _record(2, 2)
    with dbmod.db() as conn:
        conn.execute("UPDATE cameras SET rec_state='录制中' WHERE id=2")
        ring.push_frame(conn, 2)
    res = client.post("/api/卡面/2/改挂", json={"to_camera_id": 1})
    assert res.status_code == 409


def test_move_ledger_view(fresh_db):
    client = TestClient(__import__("app.main", fromlist=["app"]).app)
    _record(2, 2)
    client.post("/api/卡面/2/改挂", json={"to_camera_id": 1})
    rows = client.get("/api/改挂账本").json()
    assert rows and rows[0]["verdict"] == "跟着卡走"
    assert rows[0]["from_camera_id"] == 2 and rows[0]["to_camera_id"] == 1

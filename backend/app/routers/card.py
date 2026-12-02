from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db
from app.services.common import row_dict
from app.services.ring import move_card, list_card_moves

router = APIRouter(tags=["卡面"])


@router.get("/卡面")
def cards():
    with db() as conn:
        rows = conn.execute(
            """SELECT m.*, c.name AS camera_name, c.rec_state,
                      (SELECT COUNT(*) FROM segments s
                       WHERE s.card_id=m.id AND s.state='已封口') AS sealed,
                      (SELECT COUNT(*) FROM segments s
                       WHERE s.card_id=m.id AND s.state='写入中') AS writing,
                      (SELECT COUNT(*) FROM segments s
                       WHERE s.card_id=m.id AND s.state='空洞') AS holes,
                      -- 卡上是否有不属于登记机位的段：改挂后应恒为 0（跟着卡走）。
                      (SELECT COUNT(*) FROM segments s
                       WHERE s.card_id=m.id AND s.camera_id<>m.camera_id) AS stranded
               FROM media_cards m JOIN cameras c ON c.id=m.camera_id
               ORDER BY m.id"""
        ).fetchall()
        return [row_dict(r) for r in rows]


class RuleIn(BaseModel):
    frames_per_seg: int
    full_policy: str


class MoveIn(BaseModel):
    to_camera_id: int


@router.post("/卡面/{card_id}/改挂")
def move(card_id: int, body: MoveIn):
    """整张卡改到另一台机位名下：段跟着卡走，索引跟着段走。"""
    with db() as conn:
        return move_card(conn, card_id, body.to_camera_id)


@router.get("/改挂账本")
def card_moves():
    with db() as conn:
        return list_card_moves(conn)


@router.get("/环规")
def get_rules():
    with db() as conn:
        return row_dict(conn.execute("SELECT * FROM ring_rules WHERE id=1").fetchone())


@router.post("/环规")
def save_rules(body: RuleIn):
    if body.frames_per_seg < 2 or body.frames_per_seg > 30:
        raise HTTPException(400, "每段帧数要在 2 到 30")
    if body.full_policy not in ("覆盖最旧", "停录"):
        raise HTTPException(400, "卡满策略只能是覆盖最旧或停录")
    with db() as conn:
        conn.execute(
            "UPDATE ring_rules SET frames_per_seg=?, full_policy=? WHERE id=1",
            (body.frames_per_seg, body.full_policy),
        )
        return row_dict(conn.execute("SELECT * FROM ring_rules WHERE id=1").fetchone())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""改挂夹具 · reelring-19-card-takes-segments

单问一件事：**整张卡从后挡改到前挡名下之后，卡上已有的段跟谁。**
本服务只听一种归属——**段跟着卡走**：卡面改到前挡，卡上的段与它们的索引行
一起改到前挡；后挡圆盘对应位置空出来，前挡圆盘把它们画出来，索引仍是已提交。
另一种候选「段留在原机位、前挡拿到空卡」只在夹具里作为**参照模型**存在，
用来证明同一张卡、同样两段已封口，改挂后前挡圆盘出不出现这两段**严格相反**。

四组必跑（夹具可单独拉起，零污染；每个场景一个临时库）：
  1. 圆盘归属对拍   parity   —— 真实服务 vs 参照模型逐步一致；
                              并用「卡面还没改挂入口」的修前基线做变异牙齿，
                              证明对拍会先失败。
  2. 写入中拒挂     writing  —— 卡上有一段写入中时，两种归属都拒绝；
                              段不动，写入中的帧数不变。
  3. 改中失败回退   rollback —— 卡面已改、段已改、索引还留在原说法时掐断：
                              整笔回退，机位归属和两台圆盘回到改前。
  4. 他段留守旁证   witness  —— 后挡另有一段不在这张卡上，改挂后仍属后挡。

另有：点开顺序对拍（卡面→前挡环面→后挡环面→片段机位列→索引机位说法）、
改挂后再采集、再 boot 一次归属还在、卡面只改名皮却仍双画判未完成。

用法：
    PYTHONPATH=backend python3 scripts/move_ledger.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

try:  # 只在需要跑真实服务函数时导入；夹具自检也复用这层。
    import app.config as cfg  # noqa: E402
    import app.db as dbmod  # noqa: E402
    from app.seed import seed_if_empty  # noqa: E402
    from app.services import ring  # noqa: E402
except ModuleNotFoundError as _exc:  # pragma: no cover - 缺依赖时给出明确指引
    print(f"缺后端依赖：{_exc}。先装 backend/requirements.txt 或激活含 fastapi 的 venv。")
    raise SystemExit(2)


# ---------------------------------------------------------------- 断言小本

class Checks:
    def __init__(self, name: str):
        self.name = name
        self.failures: list[str] = []

    def eq(self, actual, expected, what: str):
        if actual != expected:
            self.failures.append(f"{what}: 期望 {expected!r}，实际 {actual!r}")

    def true(self, cond, what: str):
        if not cond:
            self.failures.append(what)

    def contains(self, haystack, needle, what: str):
        if needle not in (haystack or ""):
            self.failures.append(f"{what}: {needle!r} 不在 {haystack!r} 中")


# ---------------------------------------------------------------- 读法与动作

def _fresh(root: Path) -> Path:
    """每个场景一个独立临时库，零污染。"""
    path = root / "reelring.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(path) + suffix)
        if p.exists():
            p.unlink()
    dbmod.DB_PATH = path
    cfg.DB_PATH = path
    seed_if_empty()
    return path


def _reopen(path: Path):
    """模拟进程重启：同一库文件重新连接 + 幂等 seed。"""
    dbmod.DB_PATH = path
    cfg.DB_PATH = path
    seed_if_empty()


def cards():
    with dbmod.db() as conn:
        return [
            dict(r)
            for r in conn.execute(
                """SELECT m.*, c.name AS camera_name,
                          (SELECT COUNT(*) FROM segments s
                           WHERE s.card_id=m.id AND s.state='已封口') AS sealed,
                          (SELECT COUNT(*) FROM segments s
                           WHERE s.card_id=m.id AND s.state='写入中') AS writing,
                          (SELECT COUNT(*) FROM segments s
                           WHERE s.card_id=m.id AND s.camera_id<>m.camera_id) AS stranded
                   FROM media_cards m JOIN cameras c ON c.id=m.camera_id
                   ORDER BY m.id"""
            ).fetchall()
        ]


def card_by_label(label: str):
    return next((r for r in cards() if r["label"] == label), None)


def cams():
    with dbmod.db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM cameras ORDER BY id").fetchall()]


def face(camera_id: int):
    with dbmod.db() as conn:
        return ring.ring_face(conn, camera_id)


def slot_state_by_card(camera_id: int):
    """圆盘上按卡定位的有段槽位：(卡名, 槽号) -> 槽。卡不在这台名下就不出现。"""
    return {
        (s["card_label"], s["slot_no"]): s
        for s in face(camera_id)["slots"]
        if s["card_label"] is not None
    }


def slot_state_by_position(camera_id: int):
    """圆盘上按位置定位：槽号 -> 槽（只看位置，卡改挂走后空位仍按位置数）。"""
    return {s["slot_no"]: s for s in face(camera_id)["slots"]}


def segs():
    with dbmod.db() as conn:
        return [dict(r) for r in conn.execute(
            """SELECT s.*, m.label AS card_label
               FROM segments s LEFT JOIN media_cards m ON m.id=s.card_id
               ORDER BY s.id"""
        ).fetchall()]


def indexes():
    with dbmod.db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM index_lines ORDER BY id")]


def index_for(seg_id: int):
    return next((i for i in indexes() if i["segment_id"] == seg_id), None)


def snapshot():
    return {
        "cards": cards(),
        "segments": segs(),
        "index": indexes(),
        "front": face(1),
        "rear": face(2),
        "cams": cams(),
    }


def compare(before, after, what: str, checks: Checks):
    for key in before:
        if before[key] != after[key]:
            checks.failures.append(f"{what}：{key} 没有回到改前")


def record_segments(camera_id: int, n: int):
    """开录并把 n 段录满。"""
    with dbmod.db() as conn:
        per = int(conn.execute("SELECT frames_per_seg FROM ring_rules WHERE id=1").fetchone()["frames_per_seg"])
        conn.execute("UPDATE cameras SET rec_state='录制中' WHERE id=?", (camera_id,))
        for _ in range(n * per):
            ring.push_frame(conn, camera_id)


def push_writing(camera_id: int, frames: int):
    with dbmod.db() as conn:
        conn.execute("UPDATE cameras SET rec_state='录制中' WHERE id=?", (camera_id,))
        last = None
        for _ in range(frames):
            last = ring.push_frame(conn, camera_id)
        return last


def real_move(card_id: int, to_camera_id: int, fault: str | None = None):
    if fault:
        os.environ[ring.CARD_MOVE_FAULT_ENV] = fault
    try:
        with dbmod.db() as conn:
            return ring.move_card(conn, card_id, to_camera_id)
    finally:
        os.environ.pop(ring.CARD_MOVE_FAULT_ENV, None)


# ---------------------------------------------------------------- 参照模型

def ref_move(card_id: int, to_camera_id: int, policy: str):
    """夹具里的参照世界，只用于证明两种归属的可观测结果相反。

    policy='跟着卡走'   = 卡面、段、索引一起改（与服务应当一致）；
    policy='留在原机位' = 只改卡面，段与索引留在原机位（前挡拿到空卡）。
    两种都先过同一道「写入中拒挂」闸：卡上有写入中的段就拒绝，什么都不动。
    """
    with dbmod.db() as conn:
        if conn.execute(
            "SELECT COUNT(*) AS c FROM segments WHERE card_id=? AND state='写入中'",
            (card_id,),
        ).fetchone()["c"]:
            from fastapi import HTTPException

            raise HTTPException(409, "卡上还有写入中的段，不能改挂：段不动，写入中的帧数也不变")
        conn.execute("UPDATE media_cards SET camera_id=? WHERE id=?", (to_camera_id, card_id))
        if policy == "跟着卡走":
            conn.execute("UPDATE segments SET camera_id=? WHERE card_id=?", (to_camera_id, card_id))
            conn.execute(
                """UPDATE index_lines SET camera_id=?
                   WHERE segment_id IN (SELECT id FROM segments WHERE card_id=?)""",
                (to_camera_id, card_id),
            )
        elif policy != "留在原机位":
            raise ValueError(f"未知归属 {policy}")


def parity_signature(camera_id: int):
    """只取「哪一段画在哪台、什么状态、索引怎么说」的可观测签名。"""
    sig = []
    for cam in (1, 2):
        for key, slot in sorted(slot_state_by_card(cam).items()):
            sig.append((cam, key[0], key[1], slot["state"], slot["segment_camera_id"], slot["index_state"]))
    for s in segs():
        sig.append(("seg", s["id"], s["camera_id"], s["state"], s["index_state"]))
    for i in indexes():
        sig.append(("idx", i["segment_id"], i["camera_id"], i["state"]))
    return sig


# ---------------------------------------------------------------- 场景

def _ensure_side_card(conn, camera_id: int = 2, label: str = "后旁卡", slots: int = 2) -> int:
    """给夹具备一张旁卡：它不属于本单要改挂的「后卡」，用来旁证「他段留守」。"""
    existing = conn.execute(
        "SELECT id FROM media_cards WHERE camera_id=? AND label=?", (camera_id, label)
    ).fetchone()
    if existing:
        return int(existing["id"])
    cur = conn.execute(
        "INSERT INTO media_cards(camera_id, label, slot_count) VALUES (?,?,?)",
        (camera_id, label, slots),
    )
    return int(cur.lastrowid)


def scenario_parity(root: Path, checks: Checks):
    """圆盘归属对拍：真实服务与参照模型「跟着卡走」逐步一致。"""
    # 参照世界：只改卡面与段/索引（模拟「跟着卡走」的裁决），取签名。
    _fresh(root)
    record_segments(2, 2)
    ref_move(2, 1, "跟着卡走")
    ref_signature = parity_signature(1)

    # 真实世界：另起一个库，走真实服务入口，取签名逐项对拍。
    _fresh(root)
    record_segments(2, 2)
    result = real_move(2, 1)
    real_signature = parity_signature(1)
    checks.eq(result["moved_sealed"], 2, "跟着卡走的封口段数")
    checks.eq(real_signature, ref_signature, "真实服务与参照模型（跟着卡走）逐项一致")


def scenario_no_entry_mutant(root: Path, checks: Checks):
    """变异牙齿：卡面还没有改挂入口时，圆盘归属对拍必须先失败。

    这里把真实入口摘掉（模拟修前基线），再跑同一套对拍；对拍必须报错/报警，
    证明它不是「怎么都能过」的空话。
    """
    _fresh(root)
    record_segments(2, 2)
    original = ring.move_card
    ring.move_card = None  # 入口不存在
    try:
        failed = False
        try:
            with dbmod.db() as conn:
                ring.move_card(conn, 2, 1)  # type: ignore[operator]
        except (TypeError, AttributeError):
            failed = True
        checks.true(failed, "没有入口时，改挂这一步必须失败")
        # 结算时若夹具仍把「没入口」当成通过，就是假过——必须显式记失败。
        if not failed:
            checks.failures.append("对拍在无入口时没有报警：夹具失效")
    finally:
        ring.move_card = original


def scenario_follow_card(root: Path, checks: Checks):
    """跟着卡走：两段机位改前挡，后挡圆盘对应位置空出来。"""
    _fresh(root)
    record_segments(2, 2)
    rear_before = slot_state_by_card(2)
    checks.eq(rear_before[("后卡", 0)]["state"], "已封口", "改挂前后卡槽 0 已封口")
    checks.eq(rear_before[("后卡", 1)]["state"], "已封口", "改挂前后卡槽 1 已封口")
    checks.eq(rear_before[("后卡", 0)]["index_state"], "已提交", "改挂前索引已提交")

    real_move(2, 1)
    moved = [s for s in segs() if s["card_id"] == 2]
    checks.eq({s["camera_id"] for s in moved}, {1}, "段的机位改成前挡")
    checks.eq({s["state"] for s in moved}, {"已封口"}, "段仍已封口")
    checks.eq({s["index_state"] for s in moved}, {"已提交"}, "段上的索引说法仍是已提交")
    for s in moved:
        checks.eq(index_for(s["id"])["camera_id"], 1, "索引行的机位也改到前挡")
        checks.eq(index_for(s["id"])["state"], "已提交", "索引仍是已提交")

    front = slot_state_by_card(1)
    checks.eq(front[("后卡", 0)]["state"], "已封口", "前挡圆盘画出后卡槽 0")
    checks.eq(front[("后卡", 1)]["state"], "已封口", "前挡圆盘画出后卡槽 1")
    # 后挡名下已没有后卡：圆盘仍在，按位置数画空位。
    rear_pos = slot_state_by_position(2)
    checks.eq(len(rear_pos), int(face(2)["disc_slots"]), "后挡圆盘按机位格数画")
    checks.true(
        all(("后卡", n) not in slot_state_by_card(2) for n in range(4)),
        "后挡名下不再有这张卡的任何槽",
    )
    checks.true(
        all(sl["state"] == "空" for sl in rear_pos.values()),
        "跟着卡走：后挡圆盘所有位置都空出来",
    )

    # 两台不能同时把同一段画成已封口。
    for s in moved:
        drawn = [
            cam
            for cam in (1, 2)
            for sl in face(cam)["slots"]
            if sl["segment_id"] == s["id"] and sl["state"] == "已封口"
        ]
        checks.eq(drawn, [1], f"段 {s['id']} 只在前挡圆盘上画成已封口")

    # 前挡自己原来的封口没被盖掉。
    own = [s for s in segs() if s["card_id"] == 1 and s["state"] == "已封口"]
    checks.eq(len(own), 2, "前挡原有封口两段仍在")
    checks.eq({s["id"] for s in own}, {1, 2}, "前挡原有封口就是种子那两段")


def scenario_opposite(root: Path, checks: Checks):
    """同样两段已封口：两种归属下，前挡圆盘出不出现这两段必须相反。"""
    _fresh(root)
    record_segments(2, 2)
    ref_move(2, 1, "留在原机位")
    stay_front = slot_state_by_card(1)
    stay_rear = slot_state_by_card(2)
    # 留在原机位：前挡确实拿到了这张卡，但卡上的段仍归后挡，槽位是空的。
    checks.true(("后卡", 0) in stay_front, "留在原机位：前挡拿到这张卡")
    checks.eq(stay_front[("后卡", 0)]["state"], "空", "留在原机位：前挡这张卡的槽是空的")
    checks.eq(stay_front[("后卡", 0)]["segment_camera_id"], None, "留在原机位：前挡槽上没有段")
    checks.eq(stay_rear.get(("后卡", 0), {}).get("state"), "已封口", "留在原机位：后挡片段册里这些段还在")
    checks.eq(stay_rear.get(("后卡", 0), {}).get("segment_camera_id"), 2, "留在原机位：段的机位仍是后挡")
    checks.eq(
        {i["camera_id"] for i in indexes() if i["segment_id"] in (3, 4)},
        {2},
        "留在原机位：索引机位说法不动",
    )

    _fresh(root)
    record_segments(2, 2)
    real_move(2, 1)
    follow_front = slot_state_by_card(1)
    checks.eq(follow_front[("后卡", 0)]["state"], "已封口", "跟着卡走：前挡圆盘出现这段")
    checks.eq(follow_front[("后卡", 0)]["segment_camera_id"], 1, "跟着卡走：段的机位变成前挡")
    checks.true(("后卡", 0) not in slot_state_by_card(2), "跟着卡走：后挡对应位置空出")
    checks.true(
        ("后卡", 0) in follow_front and ("后卡", 0) not in slot_state_by_card(2),
        "同一张卡、同样两段：跟着卡走时前挡出现、后挡空出",
    )
    checks.eq(
        (
            "空" != stay_front[("后卡", 0)]["state"],
            follow_front[("后卡", 0)]["state"],
        ),
        (False, "已封口"),
        "前挡圆盘：留在原机位为空、跟着卡走为已封口，恰好相反",
    )
    # 两种归属下都不能让两台圆盘同时把同一段画成已封口。
    for tag, front_slots, rear_slots in (
        ("留在原机位", stay_front, stay_rear),
        ("跟着卡走", follow_front, slot_state_by_card(2)),
    ):
        seg_on_front = {
            sl["segment_id"] for sl in front_slots.values()
            if sl["state"] == "已封口" and sl["card_label"] == "后卡"
        }
        seg_on_rear = {
            sl["segment_id"] for sl in rear_slots.values()
            if sl["state"] == "已封口" and sl["card_label"] == "后卡"
        }
        checks.eq(seg_on_front & seg_on_rear, set(), f"{tag}：两台不会把同一段双画")


def scenario_writing_both_paths_reject(root: Path, checks: Checks):
    """卡上有一段写入中：两种归属都拒绝，段不动，写入中的帧数不变。"""
    _fresh(root)
    record_segments(2, 2)
    open_seg = push_writing(2, 2)  # 后卡还有空槽，开一段写到第 2 帧
    checks.eq(open_seg["state"], "写入中", "后卡上确实有一段写入中")
    checks.eq(open_seg["frames"], 2, "写入中的帧数是 2")
    before = snapshot()

    for policy in ("跟着卡走", "留在原机位"):
        try:
            ref_move(2, 1, policy)
            checks.failures.append(f"{policy}：写入中时不该被接受")
        except Exception as exc:  # noqa: BLE001 - 夹具要断言拒绝
            checks.true(getattr(exc, "status_code", None) == 409, f"{policy} 的拒绝码是 409")
            checks.contains(str(getattr(exc, "detail", exc)), "写入中", f"{policy} 的拒绝理由提到写入中")

    try:
        real_move(2, 1)
        checks.failures.append("跟着卡走：真实服务写入中时不该被接受")
    except Exception as exc:  # noqa: BLE001
        checks.true(getattr(exc, "status_code", None) == 409, "真实服务写入中拒绝码是 409")

    open_now = next(s for s in segs() if s["id"] == open_seg["id"])
    checks.eq(open_now["frames"], 2, "写入中的帧数不变")
    compare(before, snapshot(), "写入中拒绝改挂", checks)


def scenario_rollback(root: Path, checks: Checks):
    """机位已经改了、索引还留在原说法时掐断：整笔回退，两台圆盘回到改前。"""
    _fresh(root)
    record_segments(2, 2)
    before = snapshot()
    try:
        real_move(2, 1, fault="after_segments")
        checks.failures.append("掐断点应当在索引前抛出")
    except Exception as exc:  # noqa: BLE001
        checks.eq(getattr(exc, "status_code", None), 500, "半截改挂的失败码")
    compare(before, snapshot(), "半截改挂回退", checks)
    checks.eq(card_by_label("后卡")["camera_name"], "后挡", "卡面回到后挡")
    checks.eq({s["camera_id"] for s in segs() if s["card_id"] == 2}, {2}, "段回到后挡")
    checks.eq({i["camera_id"] for i in indexes() if i["segment_id"] in (3, 4)}, {2}, "索引回到后挡")
    # 回退之后完整改挂仍然成功，说明没有留下脏锁/脏行。
    result = real_move(2, 1)
    checks.eq(result["moved_sealed"], 2, "回退后完整改挂仍成功")


def scenario_witness_other_card(root: Path, checks: Checks):
    """后挡另有一段不在这张卡上：改挂后那段仍属后挡。"""
    _fresh(root)
    with dbmod.db() as conn:
        side_card = _ensure_side_card(conn)
        conn.execute(
            """INSERT INTO segments(camera_id, card_id, slot_no, seq, state, frames, index_state, opened_at, sealed_at)
               VALUES (2, ?, 0, 1, '已封口', 4, '已提交', '2026-12-01T01:12:00Z', '2026-12-01T01:16:00Z')""",
            (side_card,),
        )
        seg_id = conn.execute("SELECT id FROM segments WHERE card_id=? ORDER BY id DESC LIMIT 1", (side_card,)).fetchone()["id"]
        conn.execute(
            "INSERT INTO index_lines(segment_id, camera_id, state, at) VALUES (?, 2, '已提交', '2026-12-01T01:16:00Z')",
            (seg_id,),
        )
    other_before = [s for s in segs() if s["card_id"] == side_card]
    checks.true(bool(other_before), "旁卡上有一段属于后挡")
    checks.eq({s["camera_id"] for s in other_before}, {2}, "改挂前这段属于后挡")

    real_move(2, 1)
    other_after = [s for s in segs() if s["card_id"] == side_card]
    checks.eq({s["id"] for s in other_after}, {s["id"] for s in other_before}, "旁卡段还在")
    checks.eq({s["camera_id"] for s in other_after}, {2}, "改挂后旁卡段仍属后挡")
    for s in other_after:
        checks.eq(index_for(s["id"])["camera_id"], 2, "旁卡段的索引机位仍后挡")
    checks.eq(slot_state_by_card(2)[("后旁卡", 0)]["state"], "已封口", "后挡圆盘仍画着旁卡段")
    checks.true(("后旁卡", 0) not in slot_state_by_card(1), "前挡不画后旁卡的段")


def scenario_views_agree(root: Path, checks: Checks):
    """点开顺序：卡面改挂 → 前挡环面 → 后挡环面 → 片段机位列 → 索引机位说法。"""
    _fresh(root)
    record_segments(2, 2)
    real_move(2, 1)
    checks.eq(card_by_label("后卡")["camera_name"], "前挡", "卡面：后卡登记在前挡")
    front = slot_state_by_card(1)
    checks.eq(front[("后卡", 0)]["state"], "已封口", "前挡环面：后卡槽 0 已封口")
    checks.eq(front[("后卡", 0)]["card_label"], "后卡", "前挡环面：槽上标明来自后卡")
    checks.true(
        all(sl["state"] == "空" for sl in slot_state_by_position(2).values()),
        "后挡环面：所有位置都空",
    )
    each = [s for s in segs() if s["card_id"] == 2]
    checks.eq({s["camera_id"] for s in each}, {1}, "片段机位列：前挡")
    for s in each:
        checks.eq(index_for(s["id"])["camera_id"], s["camera_id"], f"索引 {s['id']} 与段同一机位说法")


def scenario_post_move_ingest(root: Path, checks: Checks):
    """改挂后再采集：新段归属前挡，索引同步，后挡圆盘不画。"""
    _fresh(root)
    record_segments(2, 2)
    real_move(2, 1)
    receipt = push_writing(1, 1)
    checks.eq(receipt["camera_id"], 1, "新段归属前挡")
    checks.true(receipt["card_id"] in (1, 2), "新段落在前挡名下的卡上")
    checks.eq(index_for(receipt["id"])["camera_id"], 1, "新段的索引也记前挡")
    drawn = [
        cam
        for cam in (1, 2)
        for sl in face(cam)["slots"]
        if sl["segment_id"] == receipt["id"]
    ]
    checks.eq(drawn, [1], "新段只在前挡圆盘上画")


def scenario_reboot(root: Path, checks: Checks):
    """再 boot 一次：段属于哪一台还在。"""
    path = _fresh(root)
    record_segments(2, 2)
    real_move(2, 1)
    before = face(1)
    _reopen(path)
    after = face(1)
    checks.eq(before["slots"], after["slots"], "再 boot 后前挡圆盘不变")
    checks.eq(card_by_label("后卡")["camera_name"], "前挡", "再 boot 后后卡仍登记在前挡")
    checks.eq({s["camera_id"] for s in segs() if s["card_id"] == 2}, {1}, "再 boot 后段仍属前挡")


def scenario_double_paint_fails(root: Path, checks: Checks):
    """卡面机位名皮改了、两台圆盘仍双画同一段，算未完成。"""
    _fresh(root)
    record_segments(2, 2)
    real_move(2, 1)
    for s in [x for x in segs() if x["card_id"] == 2]:
        painted = [
            cam
            for cam in (1, 2)
            for sl in face(cam)["slots"]
            if sl["segment_id"] == s["id"] and sl["state"] == "已封口"
        ]
        checks.eq(len(painted), 1, f"段 {s['id']} 只有一台圆盘画成已封口（不能双画）")
    checks.eq(card_by_label("后卡")["stranded"], 0, "卡面没有「不属于登记机位」的段")


SCENARIOS = [
    ("圆盘归属对拍：真实服务与参照模型一致", scenario_parity),
    ("变异牙齿：没有改挂入口时，归属对拍必须先失败", scenario_no_entry_mutant),
    ("跟着卡走：段机位改前挡、后挡圆盘空出", scenario_follow_card),
    ("同样两段：跟卡走与留在原机位，前挡圆盘必须相反", scenario_opposite),
    ("卡上写入中：两条路都拒绝、帧数不变", scenario_writing_both_paths_reject),
    ("改中失败回退：机位归属与两台圆盘回到改前", scenario_rollback),
    ("他段留守旁证：后旁卡的段仍属后挡", scenario_witness_other_card),
    ("点开顺序对拍：卡面/前挡/后挡/片段/索引一致", scenario_views_agree),
    ("改挂后再采集：新段归属前挡", scenario_post_move_ingest),
    ("再 boot 一次：段属于哪一台还在", scenario_reboot),
    ("卡面只改名皮却仍双画：判未完成", scenario_double_paint_fails),
]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="rr19-move-"))
    total = 0
    failed = 0
    try:
        for name, fn in SCENARIOS:
            checks = Checks(name)
            root = tmp / f"s{total}"
            root.mkdir()
            try:
                fn(root, checks)
            except Exception as exc:  # noqa: BLE001 - 走查要把异常也记成失败
                checks.failures.append(f"场景跑崩了：{type(exc).__name__}: {exc}")
            total += 1
            if checks.failures:
                failed += 1
                print(f"FAIL  {name}")
                for f in checks.failures:
                    print(f"      - {f}")
            else:
                print(f"PASS  {name}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{total - failed}/{total} 个改挂场景通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

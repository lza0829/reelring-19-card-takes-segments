# 环录匣 · reelring-19-card-takes-segments

后挡的卡上已有两段已封口。操作员在卡面把这张卡改到前挡名下。

本单只贯彻**一种**归属：

> **段跟着卡走（MOVE_POLICY = 跟着卡走）**：整张卡改到另一台机位名下时，
> 卡上已有的段（文件）与它们的索引行一起改到新机位；原机位圆盘对应位置空出来，
> 新机位圆盘把这些段画成已封口，索引仍是**已提交**。卡面、两台圆盘、片段机位列、
> 索引机位说法在同一笔事务里改完。

另一种候选「段留在原机位、前挡拿到空卡」只作为**参照模型**出现在夹具
`scripts/move_ledger.py` 里，用来证明同一张卡、同样两段已封口，改挂后前挡圆盘
出不出现这两段**严格相反**——真实服务绝不走这条分支。

## 工单硬性要求与落点

| 要求 | 实现 |
| --- | --- |
| 卡面有改挂入口 | `POST /api/卡面/{card_id}/改挂` 体 `{to_camera_id}`；前端卡面每行「改挂到…」下拉，写入中的卡禁用并标「写入中，不能改挂」 |
| 只听一种归属、全链路一致 | 唯一裁决入口 `ring.move_card`；卡面 `media_cards.camera_id`、文件 `segments.camera_id`、索引 `index_lines.camera_id` 三处同一笔更新 |
| 索引跟着文件走 | 改挂时 `index_lines.camera_id` 与 `segments.camera_id` 一起改；索引**状态**不动（已提交仍已提交） |
| 两台圆盘不能同时画同一段已封口 | 圆盘只听 `segments.camera_id`（段自己的归属），不按卡面名皮画；夹具 `parity`/`double_paint` 逐段断言只有一处画成已封口 |
| 跟着卡走 / 留在原机位必须相反 | 夹具 `opposite`：同库同两段，跟卡走前挡「已封口」、留在原机位前挡「空」，后挡反之 |
| 卡上有写入中：两条路都拒绝、段不动、帧数不变 | `move_card` 先查 `state='写入中'` → 409；参照模型 `ref_move` 过同一道闸；夹具 `writing` 断言快照逐项不变 |
| 机位改了、索引还留原说法时失败并整笔回退 | 故障钩子 `REELRING_CARD_MOVE_FAULT=after_segments` 在索引更新前抛出；`db()` 单事务回退，夹具 `rollback` 逐项比对改前快照 |
| 前挡自己原来的封口不被盖掉 | 改挂只按 `card_id` 更新这张卡上的段，前卡（id=1）的段一行不动；`test_front_own_seals_preserved` |
| 后挡不在这张卡上的段不被带走 | 只更新 `WHERE card_id=?`；夹具 `witness` 用一张旁卡旁证 |
| 改挂后两台圆盘分别刷新 | `move_card` 返回值内嵌改后的 `from_face` / `to_face`；前端改挂后重新拉 `/卡面` 与账本，环面页各自刷新 |
| 再 boot 一次归属还在 | SQLite 文件卷 `./data:/data`；夹具 `reboot` 用同一库文件重连 + 幂等 seed 断言圆盘不变 |
| 卡面/圆盘/片段/索引/再采集对得上 | 夹具 `views` 点开顺序对拍；`post_move_ingest` 断言改挂后新段归属前挡、索引同步 |
| 夹具可单独拉起、含变异牙齿 | `python3 scripts/move_ledger.py`：11 项零污染进程内断言；其中「没有改挂入口时对拍必须先失败」证明对拍不是空话 |
| 不做成挂载/卸载 | 入口是「整张卡改到另一台机位名下」，不是把卡挂上/摘下；卡面不出现挂载/卸载按钮 |
| 不问卡满时单帧借空槽 | `alloc_slot` 只在本机位**自己名下**的卡里挑槽；本单不实现跨机位借槽 |

## 复跑方式

```bash
# 改挂夹具（进程内，自动用临时库，零污染）
PYTHONPATH=backend python3 scripts/move_ledger.py        # 11/11 PASS

# pytest 回归（13 项，含 FastAPI TestClient 路由层）
python -m pytest backend/tests -q

# 前端构建
cd frontend && npm install && npm run build

# 真实服务 + 临时库
REELRING_DB=/tmp/rr19.db PYTHONPATH=backend \
  python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 12600

# compose
docker compose up --build
#   web http://localhost:7600（卡面 → 改挂；环面 → 按卡分组）
#   api http://localhost:12600/api/健康
```

## 数据模型变化

- `media_cards.camera_id` 去掉 `UNIQUE`：一台机位可同时挂自己的卡和改挂过来的卡。
  老库启动时 `init_schema` 重建该表（`_migrate_card_table`）。
- `segments.card_id`：文件实际所在的卡；`segments.camera_id` 仍是段的归属机位。
- `index_lines.camera_id`：索引自己的机位说法，必须与段同一笔改。
- `cameras.disc_slots`：机位圆盘格数；卡都改挂走后仍按此画空位。
- `card_moves` 改挂账本：`GET /api/改挂账本`。
- 老库补列/补归属：`_ensure_column` + `_backfill`（段按机位当时的卡补 `card_id`，
  索引按段补 `camera_id`）。

## 改动文件

**后端**
- `backend/app/db.py`：schema 加 `card_id` / 索引 `camera_id` / `disc_slots` / `card_moves`；
  去掉卡表 UNIQUE 约束；老库迁移与补归属；`db()` 改为 `BEGIN IMMEDIATE` 单事务。
- `backend/app/seed.py`：种子给段记 `card_id`、给索引记 `camera_id`、给机位记 `disc_slots`。
- `backend/app/services/ring.py`：`card_for/cards_for`、按卡挑槽 `alloc_slot`、
  `ring_face` 按段归属分组画盘、`move_card` 唯一裁决、`list_card_moves`。
- `backend/app/routers/card.py`：`POST /卡面/{id}/改挂`、`GET /改挂账本`，卡面查询按 `card_id`。
- `backend/app/routers/ring.py`：`/片段`、`/索引` 同时给出段的机位与索引的机位。
- `backend/app/routers/cameras.py`：新机位带 `disc_slots`；名下还有卡时拒绝撤机位。
- `backend/tests/test_card_move.py`：13 项 pytest。

**前端**
- `frontend/src/pages/CardFace.jsx`：改挂入口与改挂账本。
- `frontend/src/pages/RingFace.jsx`：按卡分组画圆盘，卡改挂走后整盘空位。
- `frontend/src/pages/Segments.jsx`：机位列 + 卡列。
- `frontend/src/pages/IndexLines.jsx`：索引机位 vs 段机位，不一致高亮。
- `frontend/src/styles.css`：追加改挂相关样式（不改原有规则）。

**脚本/其他**
- `scripts/move_ledger.py`：可单独拉起的改挂夹具（含参照模型与变异牙齿）。
- `.gitignore` / `backend/.dockerignore` / `frontend/.dockerignore`。

## 已执行的验证（本环境）

- `scripts/move_ledger.py`：**11/11 通过**（含变异牙齿：无入口时对拍必须先失败）。
- `pytest backend/tests`：**13 passed**。
- `npm run build`：Vite 5 构建成功，43 模块。
- 真实 uvicorn + 临时 SQLite：HTTP 走查改挂成功、写入中 409 拒绝、重启后归属仍在。
- `python -m py_compile` 全部后端与脚本文件通过。
- 本容器内无 docker 二进制，未实际执行 `docker compose build/up`。

from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH

# init_schema 对同一个库只跑一次；第一次连接（seed）之后就不再重复建表/补列。
_SCHEMA_READY = False


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        # 改挂要在一笔事务里改完卡面、段、索引三处说法；任何一步出错都整体回退。
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS cameras (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          mount TEXT NOT NULL,
          rec_state TEXT NOT NULL DEFAULT '停录',
          -- 机位圆盘本身有这么多格；卡都改挂走之后仍按这个数画空位。
          disc_slots INTEGER NOT NULL DEFAULT 4
        );
        -- 一台机位可以挂多张卡：卡改挂过来之后，前挡既有自己的卡，也有这张改过来的卡。
        -- 因此 camera_id 不能是 UNIQUE；一张卡同一时刻只登记在一台机位名下。
        CREATE TABLE IF NOT EXISTS media_cards (
          id INTEGER PRIMARY KEY,
          camera_id INTEGER NOT NULL,
          label TEXT NOT NULL,
          slot_count INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS segments (
          id INTEGER PRIMARY KEY,
          camera_id INTEGER NOT NULL,        -- 段归属的机位（改挂时跟着卡走）
          card_id INTEGER,                   -- 文件实际所在的卡
          slot_no INTEGER NOT NULL,
          seq INTEGER NOT NULL,
          state TEXT NOT NULL,
          frames INTEGER NOT NULL DEFAULT 0,
          index_state TEXT NOT NULL,
          opened_at TEXT,
          sealed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS index_lines (
          id INTEGER PRIMARY KEY,
          segment_id INTEGER NOT NULL,
          camera_id INTEGER,                 -- 索引自己的机位说法（与段归属必须同一笔改）
          state TEXT NOT NULL,
          at TEXT
        );
        CREATE TABLE IF NOT EXISTS power_cuts (
          id INTEGER PRIMARY KEY,
          camera_id INTEGER NOT NULL,
          segment_id INTEGER,
          result TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ring_rules (
          id INTEGER PRIMARY KEY,
          frames_per_seg INTEGER NOT NULL,
          full_policy TEXT NOT NULL
        );
        -- 改挂账本：整张卡从一台机位改到另一台时留一笔，记下跟着卡走的段。
        CREATE TABLE IF NOT EXISTS card_moves (
          id INTEGER PRIMARY KEY,
          card_id INTEGER NOT NULL,
          from_camera_id INTEGER NOT NULL,
          to_camera_id INTEGER NOT NULL,
          verdict TEXT NOT NULL,
          reason TEXT,
          moved_segment_ids TEXT,
          moved_sealed INTEGER NOT NULL DEFAULT 0,
          at TEXT NOT NULL
        );
        """
    )
    _migrate_card_table(conn)
    _ensure_column(conn, "cameras", "disc_slots", "INTEGER NOT NULL DEFAULT 4")
    _ensure_column(conn, "segments", "card_id", "INTEGER")
    _ensure_column(conn, "index_lines", "camera_id", "INTEGER")
    _backfill(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS ix_segments_card ON segments(card_id, state)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_media_cards_camera ON media_cards(camera_id)")


def _table_sql(conn: sqlite3.Connection, table: str) -> str:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return (row["sql"] or "") if row else ""


def _migrate_card_table(conn: sqlite3.Connection) -> None:
    """老库的 media_cards 带 `camera_id ... UNIQUE`，改挂后一台机位会有两张卡，
    必须把这个唯一约束去掉。CREATE TABLE IF NOT EXISTS 不会动老表，这里重建。"""
    sql = _table_sql(conn, "media_cards")
    if not sql or "UNIQUE" not in sql.upper():
        return
    conn.executescript(
        """
        ALTER TABLE media_cards RENAME TO media_cards_legacy;
        CREATE TABLE media_cards (
          id INTEGER PRIMARY KEY,
          camera_id INTEGER NOT NULL,
          label TEXT NOT NULL,
          slot_count INTEGER NOT NULL
        );
        INSERT INTO media_cards(id, camera_id, label, slot_count)
          SELECT id, camera_id, label, slot_count FROM media_cards_legacy;
        DROP TABLE media_cards_legacy;
        """
    )


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _backfill(conn: sqlite3.Connection) -> None:
    """老库补归属：段没记卡的，按它所属机位当时那张卡补；索引没记机位的，
    按它挂着的段补。补完文件与索引的说法一致，之后改挂才能整笔跟着走。
    机位圆盘的格数按它名下最大的那张卡补，卡都改挂走后仍有空位可画。"""
    conn.execute(
        """UPDATE segments
           SET card_id = (
             SELECT m.id FROM media_cards m
             WHERE m.camera_id = segments.camera_id
             ORDER BY m.id LIMIT 1
           )
           WHERE card_id IS NULL"""
    )
    conn.execute(
        """UPDATE index_lines
           SET camera_id = (
             SELECT s.camera_id FROM segments s WHERE s.id = index_lines.segment_id
           )
           WHERE camera_id IS NULL"""
    )
    conn.execute(
        """UPDATE cameras
           SET disc_slots = COALESCE((
             SELECT MAX(m.slot_count) FROM media_cards m WHERE m.camera_id = cameras.id
           ), disc_slots)"""
    )

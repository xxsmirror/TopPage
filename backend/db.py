from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import get_database_path

SCHEMA_SQL = """
-- 1. 项目台账（前台 3 槽位 + 后台冷库共用）
CREATE TABLE IF NOT EXISTS projects (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    path            TEXT NOT NULL UNIQUE,
    conda_env       TEXT DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'cold'
                    CHECK (status IN ('active', 'cold', 'archived')),
    slot_index      INTEGER UNIQUE
                    CHECK (slot_index IS NULL OR slot_index IN (1, 2, 3)),
    anchor_note     TEXT DEFAULT '',                -- 上次停在哪一步
    port            INTEGER,                        -- 本地服务端口（探活用）
    start_cmd       TEXT DEFAULT '',                -- 一键启动命令
    sub_actions     TEXT NOT NULL DEFAULT '[]',     -- JSON 数组：抽象合并进此槽位的子工具入口
    tags            TEXT DEFAULT '',
    git_branch      TEXT DEFAULT '',
    git_dirty       INTEGER NOT NULL DEFAULT 0,
    last_active_at  TEXT,
    updated_at      TEXT NOT NULL,
    CHECK (
        (status = 'active' AND slot_index IS NOT NULL) OR
        (status != 'active' AND slot_index IS NULL)
    )
);

-- 2. Conda 环境雷达
CREATE TABLE IF NOT EXISTS conda_envs (
    name            TEXT PRIMARY KEY,
    path            TEXT NOT NULL,
    is_orphan       INTEGER NOT NULL DEFAULT 0,     -- 无任何项目绑定时为 1
    last_scanned_at TEXT NOT NULL
);

-- 3. 瞬时草稿箱（替代桌面 txt + 悬浮置顶条数据源）
CREATE TABLE IF NOT EXISTS notes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id      INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    title           TEXT DEFAULT '',
    content         TEXT NOT NULL,
    is_pinned       INTEGER NOT NULL DEFAULT 0,     -- 1 = 钉为悬浮置顶条
    source          TEXT NOT NULL DEFAULT 'manual', -- manual | import_txt | plugin
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

-- 4. 核心文档增量索引记录（靠 mtime 跳过未变更文件）
CREATE TABLE IF NOT EXISTS indexed_files (
    path            TEXT PRIMARY KEY,
    project_id      INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    mtime           REAL NOT NULL,
    indexed_at      TEXT NOT NULL
);

-- 5. 统一全文检索引擎（内置 trigram，免重型分词依赖）
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    entity_type,    -- project | note | file | conda
    entity_id,
    title,
    body,
    tokenize = 'trigram'
);
"""


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or get_database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path | None = None) -> None:
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()


def check_db(db_path: Path | None = None) -> bool:
    try:
        conn = connect(db_path)
    except sqlite3.Error:
        return False
    try:
        conn.execute("SELECT 1").fetchone()
        return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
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
    entity_type,    -- project | note | file | conda | clipboard | doc_chunk
    entity_id,
    title,
    body,
    tokenize = 'trigram'
);

-- 6. 剪贴板历史流水（与 notes 隔离，统一写入 search_fts）
CREATE TABLE IF NOT EXISTS clipboard_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    content         TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    content_type    TEXT NOT NULL DEFAULT 'text'
                    CHECK (content_type IN ('text', 'url', 'json')),
    cleaned         INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_clipboard_history_hash
    ON clipboard_history (content_hash);
CREATE INDEX IF NOT EXISTS idx_clipboard_history_created
    ON clipboard_history (created_at DESC);

-- 7. 知识文档总表（本地白名单文档 + 联网调研报告 + 网页对比表）
CREATE TABLE IF NOT EXISTS knowledge_docs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_type        TEXT NOT NULL
                    CHECK (doc_type IN ('local_doc', 'web_report', 'web_compare')),
    title           TEXT NOT NULL,
    path            TEXT NOT NULL UNIQUE,
    source_meta     TEXT NOT NULL DEFAULT '{}',
    mtime           REAL NOT NULL DEFAULT 0,
    file_size       INTEGER NOT NULL DEFAULT 0,
    chunk_count     INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT NOT NULL
);

-- 8. 文档分块表（精确定位到 PDF 页码或文本段落）
CREATE TABLE IF NOT EXISTS doc_chunks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id          INTEGER NOT NULL REFERENCES knowledge_docs(id) ON DELETE CASCADE,
    chunk_index     INTEGER NOT NULL,
    locator         TEXT NOT NULL DEFAULT '',
    content         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_knowledge_docs_type
    ON knowledge_docs (doc_type);
CREATE INDEX IF NOT EXISTS idx_doc_chunks_doc
    ON doc_chunks (doc_id, chunk_index);
"""


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else get_database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def init_db(db_path: Path | None = None) -> None:
    with session(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.commit()


def check_db(db_path: Path | None = None) -> bool:
    try:
        with session(db_path) as conn:
            conn.execute("SELECT 1").fetchone()
        return True
    except sqlite3.Error:
        return False


def upsert_fts(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: int | str,
    title: str,
    body: str,
) -> None:
    eid = str(entity_id)
    conn.execute(
        "DELETE FROM search_fts WHERE entity_type = ? AND entity_id = ?",
        (entity_type, eid),
    )
    conn.execute(
        "INSERT INTO search_fts (entity_type, entity_id, title, body) VALUES (?, ?, ?, ?)",
        (entity_type, eid, title or "", body or ""),
    )


def delete_fts(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: int | str,
) -> None:
    conn.execute(
        "DELETE FROM search_fts WHERE entity_type = ? AND entity_id = ?",
        (entity_type, str(entity_id)),
    )

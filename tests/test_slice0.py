from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.app import app


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    db_path = tmp_path / "toppage_test.db"
    monkeypatch.setattr(db, "get_database_path", lambda: db_path)
    return db_path


def test_health_endpoint(isolated_db):
    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}
    assert isolated_db.exists()


def test_database_pragmas_and_schema(isolated_db):
    db.init_db(isolated_db)
    conn = db.connect(isolated_db)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
            )
        }
        assert {"projects", "conda_envs", "notes", "indexed_files", "search_fts"} <= tables
    finally:
        conn.close()


def test_three_slot_constraints_enforced_by_sqlite(isolated_db):
    db.init_db(isolated_db)
    conn = db.connect(isolated_db)
    try:
        insert_sql = (
            "INSERT INTO projects (name, path, status, slot_index, updated_at) "
            "VALUES (?, ?, ?, ?, '2026-01-01T00:00:00')"
        )
        conn.execute(insert_sql, ("A", "E:/A", "active", 1))

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert_sql, ("B", "E:/B", "active", 1))

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert_sql, ("C", "E:/C", "active", 4))

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert_sql, ("D", "E:/D", "active", None))

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert_sql, ("E", "E:/E", "cold", 2))
    finally:
        conn.close()

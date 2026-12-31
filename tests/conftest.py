from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.app import app


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    db_path = tmp_path / "toppage_test.db"
    monkeypatch.setattr(db, "get_database_path", lambda: db_path)
    db.init_db(db_path)
    return db_path


@pytest.fixture()
def client(isolated_db):
    with TestClient(app) as test_client:
        yield test_client

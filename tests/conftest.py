from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.app import app

# 测试进程内不触发启动后台同步，避免访问真实 config.yaml 与数据目录
os.environ.setdefault("TOPPAGE_DISABLE_STARTUP_SYNC", "1")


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

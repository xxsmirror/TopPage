from __future__ import annotations

import json
import os
import socket
import sqlite3

import pytest

from backend import db, scanner


def _create_project(client, name: str, path: str | None = None) -> dict:
    response = client.post(
        "/api/projects",
        json={"name": name, "path": path or f"E:/mock/{name}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_fourth_active_slot_triggers_integrity_error(isolated_db):
    conn = db.connect(isolated_db)
    try:
        insert_sql = (
            "INSERT INTO projects (name, path, status, slot_index, updated_at) "
            "VALUES (?, ?, 'active', ?, '2026-01-01T00:00:00')"
        )
        for index in (1, 2, 3):
            conn.execute(insert_sql, (f"P{index}", f"E:/P{index}", index))
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert_sql, ("P4", "E:/P4", 4))
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert_sql, ("P5", "E:/P5", 1))
        conn.rollback()
    finally:
        conn.close()


def test_promote_conflict_replace_and_merge(client):
    alpha = _create_project(client, "Alpha")
    beta = _create_project(client, "Beta")
    gamma = _create_project(client, "Gamma")
    delta = _create_project(client, "Delta")
    epsilon = _create_project(client, "Epsilon")

    for project in (alpha, beta, gamma):
        response = client.post(
            "/api/slots/promote",
            json={"project_id": project["id"]},
        )
        assert response.status_code == 200, response.text

    slots = client.get("/api/slots").json()
    assert [slot["project"]["id"] for slot in slots] == [
        alpha["id"],
        beta["id"],
        gamma["id"],
    ]

    conflict = client.post("/api/slots/promote", json={"project_id": delta["id"]})
    assert conflict.status_code == 409
    detail = conflict.json()["detail"]
    assert len(detail["slots"]) == 3
    assert {slot["project_id"] for slot in detail["slots"]} == {
        alpha["id"],
        beta["id"],
        gamma["id"],
    }
    assert client.get(f"/api/projects/{delta['id']}").json()["status"] == "cold"

    replaced = client.post(
        "/api/slots/promote",
        json={"project_id": delta["id"], "mode": "replace", "target_slot": 2},
    )
    assert replaced.status_code == 200, replaced.text
    body = replaced.json()
    assert body["slot_index"] == 2
    assert body["demoted_project_id"] == beta["id"]
    demoted = client.get(f"/api/projects/{beta['id']}").json()
    assert demoted["status"] == "cold"
    assert demoted["slot_index"] is None
    slots = client.get("/api/slots").json()
    assert [slot["project"]["id"] for slot in slots] == [
        alpha["id"],
        delta["id"],
        gamma["id"],
    ]

    merged = client.post(
        "/api/slots/promote",
        json={"project_id": epsilon["id"], "mode": "merge", "target_slot": 1},
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["project"]["status"] == "cold"
    slot_one = client.get("/api/slots").json()[0]
    assert slot_one["project"]["id"] == alpha["id"]
    sub_actions = slot_one["project"]["sub_actions"]
    assert any(
        item.get("project_id") == epsilon["id"] and item.get("name") == "Epsilon"
        for item in sub_actions
    )
    assert client.get(f"/api/projects/{epsilon['id']}").json()["status"] == "cold"


def test_slots_port_alive_reports_tcp_state(client):
    project = _create_project(client, "Web")
    promote = client.post("/api/slots/promote", json={"project_id": project["id"]})
    assert promote.status_code == 200

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    try:
        patched = client.patch(
            f"/api/projects/{project['id']}",
            json={"port": port},
        )
        assert patched.status_code == 200
        slots = client.get("/api/slots").json()
        assert slots[0]["project"]["id"] == project["id"]
        assert slots[0]["port_alive"] is True
        assert slots[1]["port_alive"] is False
    finally:
        server.close()


def test_search_fts_trigram_and_like_fallback(client):
    project = _create_project(client, "知识库引擎", path="E:/mock/kb")
    note_response = client.post(
        "/api/notes",
        json={
            "project_id": project["id"],
            "title": "TopPage 设计笔记",
            "content": "暖米纸配色与工作记忆槽位，Python 环境雷达。",
        },
    )
    assert note_response.status_code == 201
    note = note_response.json()

    long_cn = client.get("/api/search", params={"q": "暖米纸"}).json()
    assert long_cn["mode"] == "fts"
    assert any(
        result["entity_type"] == "note" and result["entity_id"] == str(note["id"])
        for result in long_cn["results"]
    )

    long_en = client.get("/api/search", params={"q": "TopPage"}).json()
    assert long_en["mode"] == "fts"
    assert any(
        result["entity_type"] == "note" and result["entity_id"] == str(note["id"])
        for result in long_en["results"]
    )

    short_cn = client.get("/api/search", params={"q": "槽位"}).json()
    assert short_cn["mode"] == "like"
    assert any(result["entity_id"] == str(note["id"]) for result in short_cn["results"])

    one_char = client.get("/api/search", params={"q": "暖"}).json()
    assert one_char["mode"] == "like"
    assert any(result["entity_id"] == str(note["id"]) for result in one_char["results"])

    short_en = client.get("/api/search", params={"q": "Py"}).json()
    assert short_en["mode"] == "like"
    assert any(result["entity_id"] == str(note["id"]) for result in short_en["results"])

    project_search = client.get("/api/search", params={"q": "知识库"}).json()
    assert project_search["mode"] == "fts"
    assert any(
        result["entity_type"] == "project"
        and result["entity_id"] == str(project["id"])
        for result in project_search["results"]
    )


def test_scanner_incremental_index_and_cleanup(client, isolated_db, tmp_path, monkeypatch):
    scan_root = tmp_path / "workspace"
    alpha = scan_root / "Alpha"
    beta = scan_root / "Beta"
    skipped = scan_root / "SkipMe"
    for directory in (alpha, beta, skipped):
        directory.mkdir(parents=True)

    (alpha / "README.md").write_text("Alpha 核心文档 初始内容", encoding="utf-8")
    (beta / "README.md").write_text("Beta 文档内容", encoding="utf-8")
    (skipped / "README.md").write_text("不应被索引", encoding="utf-8")
    (alpha / ".git").mkdir()
    (alpha / ".git" / "HEAD").write_text(
        "ref: refs/heads/feature/scan\n",
        encoding="utf-8",
    )
    (alpha / ".vscode").mkdir()
    (alpha / ".vscode" / "settings.json").write_text(
        json.dumps(
            {"python.defaultInterpreterPath": "E:\\envs\\DemoEnv\\python.exe"}
        ),
        encoding="utf-8",
    )

    fake_envs = [
        {"name": "DemoEnv", "path": "E:/envs/DemoEnv"},
        {"name": "OrphanEnv", "path": "E:/envs/OrphanEnv"},
    ]
    monkeypatch.setattr(
        scanner,
        "list_conda_envs",
        lambda conda_exe: [dict(env) for env in fake_envs],
    )

    config = {
        "scanner": {
            "scan_roots": [str(scan_root)],
            "ignore_dirs": ["SkipMe", ".git"],
            "index_filenames": ["README.md"],
            "max_file_size_kb": 256,
        }
    }

    first = scanner.scan(config=config, db_path=isolated_db, conda_exe="conda")
    assert first["projects_scanned"] == 2
    assert first["projects_created"] == 2
    assert first["files_indexed"] == 2
    assert first["files_skipped"] == 0
    assert first["conda_envs"] == 2

    conn = db.connect(isolated_db)
    try:
        alpha_row = conn.execute(
            "SELECT * FROM projects WHERE name = 'Alpha'"
        ).fetchone()
        assert alpha_row["git_branch"] == "feature/scan"
        assert alpha_row["conda_env"] == "DemoEnv"
        assert (
            conn.execute("SELECT 1 FROM projects WHERE name = 'SkipMe'").fetchone()
            is None
        )
        orphans = {
            row["name"]: row["is_orphan"]
            for row in conn.execute("SELECT name, is_orphan FROM conda_envs")
        }
        assert orphans == {"DemoEnv": 0, "OrphanEnv": 1}
        alpha_readme = alpha_row["path"] + "/README.md"
        first_indexed_at = conn.execute(
            "SELECT indexed_at FROM indexed_files WHERE path = ?",
            (alpha_readme,),
        ).fetchone()["indexed_at"]
        assert conn.execute("SELECT COUNT(*) FROM indexed_files").fetchone()[0] == 2
    finally:
        conn.close()

    found = client.get("/api/search", params={"q": "核心文档"}).json()
    assert found["mode"] == "fts"
    assert any(
        result["entity_type"] == "file" and result["entity_id"] == alpha_readme
        for result in found["results"]
    )

    second = scanner.scan(config=config, db_path=isolated_db, conda_exe="conda")
    assert second["projects_created"] == 0
    assert second["projects_updated"] == 2
    assert second["files_indexed"] == 0
    assert second["files_skipped"] == 2
    conn = db.connect(isolated_db)
    try:
        second_indexed_at = conn.execute(
            "SELECT indexed_at FROM indexed_files WHERE path = ?",
            (alpha_readme,),
        ).fetchone()["indexed_at"]
    finally:
        conn.close()
    assert second_indexed_at == first_indexed_at

    alpha_readme_file = alpha / "README.md"
    alpha_readme_file.write_text("Alpha 更新内容 新词条", encoding="utf-8")
    stat = alpha_readme_file.stat()
    os.utime(alpha_readme_file, (stat.st_atime, stat.st_mtime + 10))
    third = scanner.scan(config=config, db_path=isolated_db, conda_exe="conda")
    assert third["files_indexed"] == 1
    assert third["files_skipped"] == 1

    old_term = client.get("/api/search", params={"q": "核心文档"}).json()
    assert not any(
        result["entity_id"] == alpha_readme for result in old_term["results"]
    )
    new_term = client.get("/api/search", params={"q": "新词条"}).json()
    assert any(result["entity_id"] == alpha_readme for result in new_term["results"])

    (beta / "README.md").unlink()
    fourth = scanner.scan(config=config, db_path=isolated_db, conda_exe="conda")
    assert fourth["files_removed"] == 1
    assert fourth["files_indexed"] == 0
    conn = db.connect(isolated_db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM indexed_files").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM search_fts WHERE entity_type = 'file'"
            ).fetchone()[0]
            == 1
        )
    finally:
        conn.close()


def test_notes_crud_and_import_txt(client, tmp_path):
    project = _create_project(client, "NoteHost")
    created = client.post(
        "/api/notes",
        json={
            "project_id": project["id"],
            "title": "草稿一",
            "content": "Python 环境雷达 测试",
            "is_pinned": True,
        },
    )
    assert created.status_code == 201, created.text
    note = created.json()
    assert note["source"] == "manual"
    assert note["is_pinned"] is True
    assert note["project_id"] == project["id"]

    listed = client.get("/api/notes", params={"project_id": project["id"]}).json()
    assert [item["id"] for item in listed] == [note["id"]]

    updated = client.patch(
        f"/api/notes/{note['id']}",
        json={
            "title": "草稿二",
            "content": "更新后的内容 新关键词",
            "is_pinned": False,
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["title"] == "草稿二"
    assert updated.json()["is_pinned"] is False

    old_search = client.get("/api/search", params={"q": "环境雷达"}).json()
    assert not any(
        result["entity_id"] == str(note["id"]) for result in old_search["results"]
    )
    new_search = client.get("/api/search", params={"q": "新关键词"}).json()
    assert any(
        result["entity_type"] == "note"
        and result["entity_id"] == str(note["id"])
        for result in new_search["results"]
    )

    deleted = client.delete(f"/api/notes/{note['id']}")
    assert deleted.status_code == 200
    assert client.get("/api/notes").json() == []
    after_delete = client.get("/api/search", params={"q": "新关键词"}).json()
    assert not any(
        result["entity_id"] == str(note["id"]) for result in after_delete["results"]
    )

    txt_dir = tmp_path / "legacy_txt"
    txt_dir.mkdir()
    (txt_dir / "a.txt").write_text("第一条 导入 内容", encoding="utf-8")
    (txt_dir / "b.txt").write_bytes("第二条 GBK 内容".encode("gb18030"))
    (txt_dir / "ignore.md").write_text("忽略", encoding="utf-8")

    imported = client.post(
        "/api/notes/import-txt",
        json={"directory": str(txt_dir), "project_id": project["id"]},
    )
    assert imported.status_code == 200, imported.text
    body = imported.json()
    assert body["imported"] == 2
    assert {item["title"] for item in body["notes"]} == {"a", "b"}
    assert all(item["source"] == "import_txt" for item in body["notes"])
    assert all(item["project_id"] == project["id"] for item in body["notes"])

    notes = client.get("/api/notes").json()
    assert len(notes) == 2
    content_by_title = {item["title"]: item["content"] for item in notes}
    assert "第一条" in content_by_title["a"]
    assert "GBK" in content_by_title["b"]

    imported_search = client.get("/api/search", params={"q": "导入"}).json()
    assert imported_search["mode"] == "like"
    assert any(
        result["entity_type"] == "note" and result["title"] == "a"
        for result in imported_search["results"]
    )

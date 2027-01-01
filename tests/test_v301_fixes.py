from __future__ import annotations

import asyncio
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from backend import app as app_module
from backend import db
from backend.plugins import clipboard, doc_indexer, web_search


def _create_project(client, name: str) -> dict:
    response = client.post(
        "/api/projects",
        json={"name": name, "path": f"E:/mock/{name}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_run_sync_mutex_skips_when_already_running(monkeypatch):
    called: list[str] = []
    monkeypatch.setattr(
        app_module.scanner,
        "scan",
        lambda config=None: called.append("projects") or {},
    )
    monkeypatch.setattr(
        app_module.doc_indexer,
        "scan",
        lambda config=None: called.append("knowledge") or {},
    )

    assert app_module._sync_lock.acquire(blocking=False)
    try:
        skipped = app_module.run_sync(config={})
    finally:
        app_module._sync_lock.release()

    assert skipped["skipped"] is True
    assert skipped["projects"]["projects_scanned"] == 0
    assert skipped["knowledge"]["added"] == 0
    assert called == []

    normal = app_module.run_sync(config={})
    assert normal["skipped"] is False
    assert called == ["projects", "knowledge"]


def test_doc_indexer_scan_parses_outside_write_transaction(
    isolated_db,
    tmp_path,
    monkeypatch,
):
    root = tmp_path / "docs"
    root.mkdir()
    (root / "a.md").write_text("第一份文档", encoding="utf-8")
    (root / "b.md").write_text("第二份文档", encoding="utf-8")
    config = {
        "knowledge": {
            "enabled": True,
            "local_roots": [str(root)],
            "allowed_exts": [".md"],
            "ignore_dirs": [],
            "max_file_size_mb": 20,
            "chunk_size": 1200,
            "reports_dir": str(tmp_path / "reports"),
        }
    }
    original_extract = doc_indexer.extract_chunks
    probed: list[str] = []

    def probing_extract(path, chunk_size=1200):
        probed.append(path.name)
        if path.name == "b.md":
            # 解析阶段另一连接应可立即写入，证明此时没有持有 SQLite 写事务
            probe_conn = sqlite3.connect(isolated_db, timeout=0)
            try:
                probe_conn.execute("PRAGMA busy_timeout = 0")
                probe_conn.execute(
                    """
                    INSERT INTO clipboard_history (
                        content, content_hash, content_type, cleaned, created_at
                    )
                    VALUES ('并发写入探针', 'probe-hash', 'text', 0, '2026-01-01T00:00:00Z')
                    """
                )
                probe_conn.commit()
            finally:
                probe_conn.close()
        return original_extract(path, chunk_size)

    monkeypatch.setattr(doc_indexer, "extract_chunks", probing_extract)

    stats = doc_indexer.scan(config=config)

    assert stats["added"] == 2
    assert probed == ["a.md", "b.md"]
    with db.session(isolated_db) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM clipboard_history").fetchone()[0] == 1
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM knowledge_docs").fetchone()[0] == 2
        )


def test_clipboard_ingest_skips_content_over_50kb(isolated_db):
    config = {"clipboard": {"auto_clean_url": True, "max_history": 50}}
    oversized = "x" * (clipboard.MAX_CONTENT_BYTES + 1)
    with db.session(isolated_db) as conn:
        with pytest.raises(ValueError, match="50KB"):
            clipboard.ingest_content(conn, oversized, config=config)
    with db.session(isolated_db) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM clipboard_history").fetchone()[0] == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM search_fts WHERE entity_type = 'clipboard'"
            ).fetchone()[0]
            == 0
        )


def test_clipboard_watcher_skips_oversized_and_marks_seen(isolated_db):
    oversized = "y" * (clipboard.MAX_CONTENT_BYTES + 1)
    watcher = clipboard.ClipboardWatcher(
        config={"clipboard": {"auto_clean_url": True, "max_history": 10}},
        reader=lambda: oversized,
    )
    assert watcher.poll_once() is None
    assert "50KB" in (watcher.last_error or "")
    assert watcher._last_content == oversized
    assert watcher.poll_once() is None


def test_import_txt_skips_oversized_file(client, tmp_path, monkeypatch):
    from backend.routers import notes as notes_router

    assert notes_router.MAX_TXT_FILE_BYTES == 5 * 1024 * 1024
    monkeypatch.setattr(notes_router, "MAX_TXT_FILE_BYTES", 20)
    txt_dir = tmp_path / "txt"
    txt_dir.mkdir()
    (txt_dir / "small.txt").write_text("小文件", encoding="utf-8")
    (txt_dir / "big.txt").write_text("这是一段超过二十字节上限的大文本内容", encoding="utf-8")

    response = client.post("/api/notes/import-txt", json={"directory": str(txt_dir)})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["imported"] == 1
    assert body["skipped"] == 1
    assert [item["title"] for item in body["notes"]] == ["small"]


def test_delete_project_cleans_dangling_sub_action_refs(client):
    alpha = _create_project(client, "Alpha")
    beta = _create_project(client, "Beta")
    gamma = _create_project(client, "Gamma")
    assert client.post("/api/slots/promote", json={"project_id": alpha["id"]}).status_code == 200
    assert client.post("/api/slots/promote", json={"project_id": beta["id"]}).status_code == 200
    merged = client.post(
        "/api/slots/promote",
        json={"project_id": gamma["id"], "mode": "merge", "target_slot": 1},
    )
    assert merged.status_code == 200, merged.text

    deleted = client.delete(f"/api/projects/{gamma['id']}")
    assert deleted.status_code == 200

    slots = client.get("/api/slots").json()
    slot_one = slots[0]["project"]
    assert slot_one["id"] == alpha["id"]
    assert all(
        item.get("project_id") != gamma["id"] for item in slot_one["sub_actions"]
    )


def test_repromote_project_cleans_dangling_sub_action_refs(client):
    alpha = _create_project(client, "Alpha")
    beta = _create_project(client, "Beta")
    gamma = _create_project(client, "Gamma")
    assert client.post("/api/slots/promote", json={"project_id": alpha["id"]}).status_code == 200
    assert client.post("/api/slots/promote", json={"project_id": beta["id"]}).status_code == 200
    merged = client.post(
        "/api/slots/promote",
        json={"project_id": gamma["id"], "mode": "merge", "target_slot": 1},
    )
    assert merged.status_code == 200, merged.text

    repromoted = client.post(
        "/api/slots/promote",
        json={"project_id": gamma["id"], "mode": "replace", "target_slot": 3},
    )
    assert repromoted.status_code == 200, repromoted.text

    slots = client.get("/api/slots").json()
    by_slot = {slot["slot_index"]: slot["project"] for slot in slots}
    assert by_slot[3]["id"] == gamma["id"]
    assert all(
        item.get("project_id") != gamma["id"]
        for item in by_slot[1]["sub_actions"]
    )


def test_hotkey_primary_invalid_does_not_skip_other_hotkeys(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("全局热键仅支持 Windows")
    from backend import desktop

    shell = desktop.DesktopShell.__new__(desktop.DesktopShell)
    shell.hotkey = "alt+bogus"
    shell.hotkey_fallback = ""
    shell.clipboard_enabled = True
    shell.hotkey_clean_paste = "alt+shift+v"
    shell.screenshot_enabled = True
    shell.hotkey_capture = "alt+shift+s"
    shell.voice_enabled = True
    shell.hotkey_record = "alt+r"

    captured: dict = {}

    class FakeThread:
        def __init__(self, target=None, args=(), name=None, daemon=None):
            captured["args"] = args
            captured["name"] = name

        def start(self):
            captured["started"] = True

    monkeypatch.setattr(desktop.threading, "Thread", FakeThread)
    shell._start_hotkey()

    assert captured.get("started") is True
    candidates, clean, screenshot, voice = captured["args"]
    assert candidates == []
    assert clean is not None and clean[0] == "alt+shift+v"
    assert screenshot is not None and screenshot[0] == "alt+shift+s"
    assert voice is not None and voice[0] == "alt+r"


def test_hotkey_loop_registers_each_hotkey_independently(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("全局热键仅支持 Windows")
    from backend import desktop

    calls: list[int] = []

    def register(hwnd, hotkey_id, modifiers, vk):
        calls.append(hotkey_id)
        return 0 if hotkey_id == desktop.HOTKEY_ID else 1

    def unregister(hwnd, hotkey_id):
        return 1

    def get_message(message, hwnd, min_filter, max_filter):
        return 0

    user32 = SimpleNamespace(
        RegisterHotKey=register,
        UnregisterHotKey=unregister,
        GetMessageW=get_message,
    )
    kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 1234)
    monkeypatch.setattr(
        desktop.ctypes,
        "windll",
        SimpleNamespace(user32=user32, kernel32=kernel32),
        raising=False,
    )

    shell = desktop.DesktopShell.__new__(desktop.DesktopShell)
    shell._hotkey_thread_id = None
    shell._hotkey_loop(
        [("alt+q", desktop.MOD_ALT, ord("Q"))],
        ("alt+shift+v", desktop.MOD_ALT | desktop.MOD_SHIFT, ord("V")),
        ("alt+shift+s", desktop.MOD_ALT | desktop.MOD_SHIFT, ord("S")),
        ("alt+r", desktop.MOD_ALT, ord("R")),
    )

    assert desktop.HOTKEY_ID in calls
    assert {
        desktop.CLEAN_HOTKEY_ID,
        desktop.SCREENSHOT_HOTKEY_ID,
        desktop.VOICE_HOTKEY_ID,
    } <= set(calls)


def test_compare_rejects_when_web_search_disabled():
    config = {
        "web_search": {
            "enabled": False,
            "provider": "tavily",
            "api_key": "",
        }
    }
    with pytest.raises(web_search.WebSearchError) as exc_info:
        asyncio.run(
            web_search.compare(
                ["https://a.test/x", "https://b.test/y"],
                config=config,
            )
        )
    assert "关闭" in str(exc_info.value)


def test_scanner_preserves_project_name_and_updated_at(
    isolated_db,
    tmp_path,
    monkeypatch,
):
    from backend import scanner

    root = tmp_path / "workspace"
    project_dir = root / "dir-name"
    project_dir.mkdir(parents=True)
    (project_dir / "README.md").write_text("项目说明", encoding="utf-8")
    monkeypatch.setattr(scanner, "list_conda_envs", lambda conda_exe="conda": [])
    config = {
        "scanner": {
            "scan_roots": [str(root)],
            "ignore_dirs": [],
            "index_filenames": ["README.md"],
            "max_file_size_kb": 256,
        },
        "launcher": {"conda_exe": ""},
    }
    first = scanner.scan(config=config, db_path=isolated_db, conda_exe="")
    assert first["projects_created"] == 1

    path_str = project_dir.resolve().as_posix()
    with db.session(isolated_db) as conn:
        conn.execute(
            "UPDATE projects SET name = ?, updated_at = ? WHERE path = ?",
            ("自定义项目名", "2020-01-01T00:00:00.000+00:00", path_str),
        )
        conn.commit()

    second = scanner.scan(config=config, db_path=isolated_db, conda_exe="")
    assert second["projects_created"] == 0

    with db.session(isolated_db) as conn:
        row = conn.execute("SELECT * FROM projects WHERE path = ?", (path_str,)).fetchone()
    assert row["name"] == "自定义项目名"
    assert row["updated_at"] == "2020-01-01T00:00:00.000+00:00"


def test_host_middleware_only_allows_local_hosts(client):
    assert client.get("/api/health").status_code == 200
    assert (
        client.get("/api/health", headers={"host": "localhost:18420"}).status_code
        == 200
    )
    assert (
        client.get("/api/health", headers={"host": "evil.example"}).status_code
        == 403
    )
    assert (
        client.get(
            "/api/health",
            headers={"host": "127.0.0.1.evil.example"},
        ).status_code
        == 403
    )

from __future__ import annotations

import sqlite3

import pytest

from backend import db
from backend.plugins import clipboard


def test_clipboard_table_schema_and_check_constraint(isolated_db):
    conn = db.connect(isolated_db)
    try:
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(clipboard_history)")
        }
        assert {
            "id",
            "content",
            "content_hash",
            "content_type",
            "cleaned",
            "created_at",
        } <= columns
        conn.execute(
            "INSERT INTO clipboard_history "
            "(content, content_hash, content_type, cleaned, created_at) "
            "VALUES ('ok', 'h1', 'text', 0, '2026-01-01T00:00:00')"
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO clipboard_history "
                "(content, content_hash, content_type, cleaned, created_at) "
                "VALUES ('bad', 'h2', 'binary', 0, '2026-01-01T00:00:00')"
            )
        conn.rollback()
    finally:
        conn.close()


def test_classify_and_clean_rules():
    assert clipboard.classify_content("https://example.com/a") == "url"
    assert clipboard.classify_content('{"a": 1}') == "json"
    assert clipboard.classify_content("[1, 2]") == "json"
    assert clipboard.classify_content("普通文本") == "text"
    assert clipboard.classify_content("{not json}") == "text"

    cleaned_url = clipboard.clean_url(
        "https://example.com/path?id=42&utm_source=wechat&fbclid=abc#sec"
    )
    assert cleaned_url == "https://example.com/path?id=42#sec"

    assert (
        clipboard.clean_url("https://example.com/a?utm_medium=social。")
        == "https://example.com/a"
    )
    assert (
        clipboard.clean_url(
            "https://example.com/path?id=42&utm_source=wechat",
            strip_tracking=False,
        )
        == "https://example.com/path?id=42&utm_source=wechat"
    )

    raw_json = '{"a":1,"中文":"值"}'
    assert clipboard.clean_json(raw_json) == '{\n  "a": 1,\n  "中文": "值"\n}'

    raw_text = "\ufeff  hello  \r\n\r\n\r\n\r\nworld\t \r\n"
    assert clipboard.clean_text(raw_text) == "hello\n\nworld"

    assert clipboard.clean_content("https://example.com/?spm=1") == "https://example.com/"
    assert (
        clipboard.clean_content(
            "https://example.com/?spm=1",
            auto_clean_url=False,
        )
        == "https://example.com/?spm=1"
    )


def test_ingest_dedupe_cleans_and_indexes_fts(client):
    first = client.post(
        "/api/clipboard/ingest",
        json={"content": "https://example.com/path?id=42&utm_source=wechat"},
    )
    assert first.status_code == 201, first.text
    entry = first.json()
    assert entry["content"] == "https://example.com/path?id=42"
    assert entry["content_type"] == "url"
    assert entry["cleaned"] is True
    assert entry["deduplicated"] is False

    duplicate = client.post(
        "/api/clipboard/ingest",
        json={"content": "https://example.com/path?id=42&utm_source=wechat"},
    )
    assert duplicate.status_code == 201, duplicate.text
    assert duplicate.json()["deduplicated"] is True
    assert duplicate.json()["id"] == entry["id"]

    variant = client.post(
        "/api/clipboard/ingest",
        json={"content": "https://example.com/path?id=42&utm_medium=social"},
    )
    assert variant.status_code == 201
    assert variant.json()["deduplicated"] is True
    assert len(client.get("/api/clipboard/history").json()) == 1

    found = client.get("/api/search", params={"q": "example"}).json()
    assert found["mode"] == "fts"
    assert any(
        item["entity_type"] == "clipboard" and item["entity_id"] == str(entry["id"])
        for item in found["results"]
    )

    filtered = client.get(
        "/api/search",
        params={"q": "example", "entity_type": "clipboard"},
    )
    assert filtered.status_code == 200
    assert all(item["entity_type"] == "clipboard" for item in filtered.json()["results"])


def test_clipboard_history_crud_clean_and_status(client):
    json_entry = client.post(
        "/api/clipboard/ingest",
        json={"content": '{"k":"v"}'},
    ).json()
    assert json_entry["content_type"] == "json"
    assert json_entry["cleaned"] is True

    text_entry = client.post(
        "/api/clipboard/ingest",
        json={"content": "普通草稿文本"},
    ).json()
    assert text_entry["content_type"] == "text"
    assert text_entry["cleaned"] is False

    history = client.get("/api/clipboard/history").json()
    assert len(history) == 2
    assert history[0]["id"] == text_entry["id"]

    only_json = client.get(
        "/api/clipboard/history",
        params={"content_type": "json"},
    ).json()
    assert [item["id"] for item in only_json] == [json_entry["id"]]

    keyword = client.get("/api/clipboard/history", params={"q": "草稿"}).json()
    assert [item["id"] for item in keyword] == [text_entry["id"]]

    fetched = client.get(f"/api/clipboard/history/{text_entry['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["content"] == "普通草稿文本"

    preview = client.post(
        "/api/clipboard/clean",
        json={"content": "https://example.com/x?utm_campaign=promo&id=1"},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["content"] == "https://example.com/x?id=1"
    assert preview.json()["changed"] is True
    assert len(client.get("/api/clipboard/history").json()) == 2

    status = client.get("/api/clipboard/status").json()
    assert status["history_count"] == 2
    assert status["auto_clean_url"] is True
    assert status["max_history"] == 500
    assert status["hotkey_clean_paste"] == "alt+shift+v"

    deleted = client.delete(f"/api/clipboard/history/{text_entry['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted_id"] == text_entry["id"]
    assert client.delete("/api/clipboard/history/99999").status_code == 404

    cleared = client.delete("/api/clipboard/history")
    assert cleared.status_code == 200
    assert cleared.json()["deleted"] == 1
    assert client.get("/api/clipboard/history").json() == []
    after_clear = client.get("/api/search", params={"q": "普通草稿文本"}).json()
    assert not any(
        item["entity_type"] == "clipboard" for item in after_clear["results"]
    )

    empty = client.post("/api/clipboard/ingest", json={"content": "   "})
    assert empty.status_code == 400


def test_ingest_trims_history_and_fts_by_max_history(isolated_db):
    config = {"clipboard": {"auto_clean_url": True, "max_history": 2}}
    with db.session(isolated_db) as conn:
        first = clipboard.ingest_content(conn, "第一条记录 alpha", config=config)
        second = clipboard.ingest_content(conn, "第二条记录 beta", config=config)
        third = clipboard.ingest_content(conn, "第三条记录 gamma", config=config)

    assert first["id"] != second["id"] != third["id"]
    with db.session(isolated_db) as conn:
        rows = conn.execute(
            "SELECT id FROM clipboard_history ORDER BY id"
        ).fetchall()
        assert [row["id"] for row in rows] == [second["id"], third["id"]]
        fts_ids = {
            row["entity_id"]
            for row in conn.execute(
                "SELECT entity_id FROM search_fts WHERE entity_type = 'clipboard'"
            )
        }
        assert fts_ids == {str(second["id"]), str(third["id"])}


def test_clipboard_watcher_poll_once_dedupes(isolated_db):
    state = {"text": "watcher first value"}
    watcher = clipboard.ClipboardWatcher(
        config={
            "clipboard": {
                "auto_clean_url": True,
                "max_history": 50,
                "poll_interval_ms": 50,
            }
        },
        reader=lambda: state["text"],
    )

    first = watcher.poll_once()
    assert first is not None
    assert first["content"] == "watcher first value"
    assert watcher.poll_once() is None

    state["text"] = "watcher second value"
    second = watcher.poll_once()
    assert second is not None
    assert second["id"] != first["id"]

    state["text"] = "   "
    assert watcher.poll_once() is None


def test_clean_and_paste_cleans_clipboard_and_pastes():
    written: list[str] = []
    pasted: list[int] = []
    result = clipboard.clean_and_paste(
        config={"clipboard": {"auto_clean_url": True}},
        reader=lambda: "https://example.com/a?utm_source=x&id=2",
        writer=written.append,
        paste=lambda: pasted.append(1),
    )
    assert result["ok"] is True
    assert result["changed"] is True
    assert written == ["https://example.com/a?id=2"]
    assert pasted == [1]

    written.clear()
    empty = clipboard.clean_and_paste(
        config={"clipboard": {"auto_clean_url": True}},
        reader=lambda: "  ",
        writer=written.append,
        paste=lambda: pasted.append(1),
    )
    assert empty["ok"] is False
    assert written == []
    assert pasted == [1]


def test_desktop_parse_clean_paste_hotkey():
    from backend import desktop

    modifiers, vk = desktop.parse_hotkey("alt+shift+v")
    assert modifiers == desktop.MOD_ALT | desktop.MOD_SHIFT
    assert vk == ord("V")

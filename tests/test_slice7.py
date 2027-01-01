from __future__ import annotations

import os

import pytest

from backend import db
from backend.plugins import doc_indexer
from backend.routers import knowledge as knowledge_router


def make_config(root, **overrides) -> dict:
    knowledge = {
        "enabled": True,
        "local_roots": [str(root)],
        "allowed_exts": [".md", ".txt", ".pdf", ".docx"],
        "ignore_dirs": [".git", "node_modules", "__pycache__", ".venv", "dist", "build"],
        "max_file_size_mb": 20,
        "chunk_size": 1200,
        "reports_dir": "data/reports",
    }
    knowledge.update(overrides)
    return {"knowledge": knowledge}


def create_pdf(path, pages: list[str]) -> None:
    import pymupdf

    document = pymupdf.open()
    for text in pages:
        page = document.new_page()
        page.insert_text((72, 72), text)
    document.save(str(path))
    document.close()


def create_docx(path) -> None:
    from docx import Document

    document = Document()
    document.add_paragraph("深海探测器维护手册")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "参数"
    table.rows[0].cells[1].text = "torpedo_max_depth"
    document.save(str(path))


def test_config_contains_slice7_knowledge_section(tmp_path):
    cfg = make_config(tmp_path / "docs")
    resolved = doc_indexer.get_knowledge_config(cfg)
    assert resolved["enabled"] is True
    assert resolved["local_roots"] == [str(tmp_path / "docs")]
    assert resolved["allowed_exts"] == {".md", ".txt", ".pdf", ".docx"}
    assert "node_modules" in resolved["ignore_dirs"]
    assert resolved["max_file_size_mb"] == 20
    assert resolved["chunk_size"] == 1200
    assert resolved["reports_dir"] == "data/reports"


def test_extract_chunks_routes_all_supported_formats(tmp_path):
    txt_path = tmp_path / "notes.txt"
    txt_path.write_bytes("中文GBK编码文档内容".encode("gbk"))
    txt_chunks = doc_indexer.extract_chunks(txt_path, chunk_size=1200)
    assert len(txt_chunks) == 1
    assert txt_chunks[0]["locator"] == "段 1"
    assert "中文GBK编码文档内容" in txt_chunks[0]["content"]

    md_path = tmp_path / "guide.md"
    md_path.write_text("一二三四五六七八九十", encoding="utf-8")
    md_chunks = doc_indexer.extract_chunks(md_path, chunk_size=4)
    assert [chunk["locator"] for chunk in md_chunks] == ["段 1", "段 2", "段 3"]
    assert [chunk["content"] for chunk in md_chunks] == ["一二三四", "五六七八", "九十"]

    pdf_path = tmp_path / "paper.pdf"
    create_pdf(pdf_path, ["quantum alpha first page", "beta second page"])
    pdf_chunks = doc_indexer.extract_chunks(pdf_path, chunk_size=1200)
    assert [chunk["locator"] for chunk in pdf_chunks] == ["P.1", "P.2"]
    assert "quantum alpha" in pdf_chunks[0]["content"]
    assert "beta second page" in pdf_chunks[1]["content"]

    docx_path = tmp_path / "manual.docx"
    create_docx(docx_path)
    docx_chunks = doc_indexer.extract_chunks(docx_path, chunk_size=1200)
    assert len(docx_chunks) == 1
    assert docx_chunks[0]["locator"] == "段 1"
    combined = docx_chunks[0]["content"]
    assert "深海探测器维护手册" in combined
    assert "torpedo_max_depth" in combined


def test_scan_incremental_skips_unchanged_and_reindexes_changed(isolated_db, tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    md_path = root / "guide.md"
    md_path.write_text("TopPage 知识库检索引擎初版内容", encoding="utf-8")
    cfg = make_config(root)

    first = doc_indexer.scan(config=cfg)
    assert first["added"] == 1
    assert first["updated"] == 0
    assert first["skipped"] == 0
    assert first["chunks_indexed"] >= 1
    assert first["duration_ms"] >= 0

    with db.session() as conn:
        doc = conn.execute("SELECT * FROM knowledge_docs").fetchone()
        assert doc["doc_type"] == "local_doc"
        assert doc["chunk_count"] >= 1
        chunks = conn.execute(
            "SELECT * FROM doc_chunks WHERE doc_id = ? ORDER BY chunk_index",
            (doc["id"],),
        ).fetchall()
        assert chunks[0]["locator"] == "段 1"
        fts_rows = conn.execute(
            "SELECT * FROM search_fts WHERE entity_type = 'doc_chunk'"
        ).fetchall()
        assert len(fts_rows) == len(chunks)

    second = doc_indexer.scan(config=cfg)
    assert second["added"] == 0
    assert second["updated"] == 0
    assert second["skipped"] == 1
    assert second["chunks_indexed"] == 0

    md_path.write_text("更新后的量子纠缠检索内容", encoding="utf-8")
    bumped = md_path.stat().st_mtime + 10
    os.utime(md_path, (bumped, bumped))
    third = doc_indexer.scan(config=cfg)
    assert third["added"] == 0
    assert third["updated"] == 1
    assert third["skipped"] == 0

    with db.session() as conn:
        docs = conn.execute("SELECT * FROM knowledge_docs").fetchall()
        assert len(docs) == 1
        bodies = " ".join(
            row["body"]
            for row in conn.execute(
                "SELECT body FROM search_fts WHERE entity_type = 'doc_chunk'"
            ).fetchall()
        )
        assert "量子纠缠" in bodies
        assert "初版内容" not in bodies


def test_scan_skips_oversized_file_and_logs(isolated_db, tmp_path, caplog):
    root = tmp_path / "docs"
    root.mkdir()
    big = root / "huge.txt"
    big.write_text("A" * 4096, encoding="utf-8")
    cfg = make_config(root, max_file_size_mb=0.001)

    with caplog.at_level("WARNING"):
        stats = doc_indexer.scan(config=cfg)

    assert stats["added"] == 0
    assert stats["skipped"] == 1
    assert "跳过超限文档" in caplog.text
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM knowledge_docs").fetchone()["n"] == 0


def test_search_dedupes_by_doc_id_and_supports_scope_and_short_like(
    isolated_db,
    tmp_path,
    client,
):
    root = tmp_path / "docs"
    root.mkdir()
    (root / "deep.md").write_text("量子纠缠" * 60, encoding="utf-8")
    (root / "other.txt").write_text("量子纠缠 补充说明", encoding="utf-8")
    cfg = make_config(root, chunk_size=100)
    stats = doc_indexer.scan(config=cfg)
    assert stats["added"] == 2

    with db.session() as conn:
        doc_rows = conn.execute("SELECT id FROM knowledge_docs").fetchall()
        assert len(doc_rows) == 2
        deep_doc = conn.execute(
            "SELECT id FROM knowledge_docs WHERE title = 'deep.md'"
        ).fetchone()
        deep_chunk_count = conn.execute(
            "SELECT COUNT(*) AS n FROM doc_chunks WHERE doc_id = ?",
            (deep_doc["id"],),
        ).fetchone()["n"]
        assert deep_chunk_count >= 2

    response = client.get("/api/search", params={"q": "量子纠缠"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "fts"
    doc_hits = [item for item in payload["results"] if item["entity_type"] == "doc_chunk"]
    assert len(doc_hits) == 2
    assert len({item["doc_id"] for item in doc_hits}) == 2
    assert all(item["locator"] for item in doc_hits)

    knowledge_only = client.get(
        "/api/search",
        params={"q": "量子纠缠", "scope": "knowledge"},
    ).json()
    assert knowledge_only["results"]
    assert all(
        item["entity_type"] == "doc_chunk" for item in knowledge_only["results"]
    )

    workspace_only = client.get(
        "/api/search",
        params={"q": "量子纠缠", "scope": "workspace"},
    ).json()
    assert workspace_only["results"] == []

    short_like = client.get("/api/search", params={"q": "量子"}).json()
    assert short_like["mode"] == "like"
    short_hits = [
        item for item in short_like["results"] if item["entity_type"] == "doc_chunk"
    ]
    assert len(short_hits) == 2
    assert len({item["doc_id"] for item in short_hits}) == 2
    assert all(item["locator"] for item in short_hits)

    invalid_scope = client.get(
        "/api/search",
        params={"q": "量子纠缠", "scope": "bogus"},
    )
    assert invalid_scope.status_code == 422


def test_scan_cleans_deleted_files_and_fts(isolated_db, tmp_path, client):
    root = tmp_path / "docs"
    root.mkdir()
    doc_path = root / "temp.txt"
    doc_path.write_text("幽灵索引清理专用文本", encoding="utf-8")
    cfg = make_config(root)
    assert doc_indexer.scan(config=cfg)["added"] == 1

    doc_path.unlink()
    stats = doc_indexer.scan(config=cfg)
    assert stats["removed"] == 1

    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM knowledge_docs").fetchone()["n"] == 0
        assert conn.execute("SELECT COUNT(*) AS n FROM doc_chunks").fetchone()["n"] == 0
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM search_fts WHERE entity_type = 'doc_chunk'"
            ).fetchone()["n"]
            == 0
        )

    found = client.get("/api/search", params={"q": "幽灵索引清理"}).json()
    assert all(item["entity_type"] != "doc_chunk" for item in found["results"])


def test_knowledge_api_scan_list_open_and_remove_keeps_original_file(
    isolated_db,
    tmp_path,
    client,
    monkeypatch,
):
    root = tmp_path / "docs"
    root.mkdir()
    original = root / "manual.md"
    original.write_text("系统默认程序打开测试文档内容", encoding="utf-8")
    cfg = make_config(root)
    monkeypatch.setattr(knowledge_router, "load_config", lambda: cfg)

    scan_response = client.post("/api/knowledge/scan")
    assert scan_response.status_code == 200
    assert scan_response.json()["added"] == 1

    docs_response = client.get("/api/knowledge/docs")
    assert docs_response.status_code == 200
    docs = docs_response.json()
    assert len(docs) == 1
    doc = docs[0]
    assert doc["doc_type"] == "local_doc"
    assert doc["exists"] is True
    assert doc["chunk_count"] >= 1

    filtered = client.get("/api/knowledge/docs", params={"doc_type": "web_report"})
    assert filtered.status_code == 200
    assert filtered.json() == []
    invalid_filter = client.get("/api/knowledge/docs", params={"doc_type": "bogus"})
    assert invalid_filter.status_code == 422

    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    open_response = client.post(f"/api/knowledge/open/{doc['id']}")
    assert open_response.status_code == 200
    assert open_response.json()["ok"] is True
    assert opened == [str(original.resolve())]

    delete_response = client.delete(
        f"/api/knowledge/docs/{doc['id']}",
        params={"delete_file": "true"},
    )
    assert delete_response.status_code == 200
    assert delete_response.json()["file_deleted"] is False
    assert original.is_file()

    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM knowledge_docs").fetchone()["n"] == 0
        assert conn.execute("SELECT COUNT(*) AS n FROM doc_chunks").fetchone()["n"] == 0
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM search_fts WHERE entity_type = 'doc_chunk'"
            ).fetchone()["n"]
            == 0
        )

    missing = client.delete("/api/knowledge/docs/99999")
    assert missing.status_code == 404


def test_scan_endpoints_hot_reload_config(isolated_db, tmp_path, client, monkeypatch):
    import yaml

    from backend import config as config_module

    config_path = tmp_path / "config.yaml"
    monkeypatch.setattr(config_module, "CONFIG_PATH", config_path)

    docs_root_a = tmp_path / "docs_a"
    docs_root_a.mkdir()
    (docs_root_a / "a.txt").write_text("第一份热读取文档", encoding="utf-8")
    docs_root_b = tmp_path / "docs_b"
    docs_root_b.mkdir()
    (docs_root_b / "b.txt").write_text("第二份热读取文档", encoding="utf-8")

    projects_root_a = tmp_path / "projects_a"
    projects_root_a.mkdir()
    (projects_root_a / "proj-a").mkdir()
    projects_root_b = tmp_path / "projects_b"
    projects_root_b.mkdir()
    (projects_root_b / "proj-b").mkdir()

    def write_config(docs_root, projects_root):
        payload = {
            "knowledge": {
                "enabled": True,
                "local_roots": [str(docs_root)],
                "allowed_exts": [".md", ".txt", ".pdf", ".docx"],
                "ignore_dirs": [".git", "node_modules"],
                "max_file_size_mb": 20,
                "chunk_size": 1200,
                "reports_dir": str(tmp_path / "reports"),
            },
            "scanner": {
                "scan_roots": [str(projects_root)],
                "ignore_dirs": [".git", "node_modules"],
                "index_filenames": ["README.md"],
                "max_file_size_kb": 256,
            },
            "launcher": {"conda_exe": ""},
        }
        config_path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")

    write_config(docs_root_a, projects_root_a)
    first_knowledge = client.post("/api/knowledge/scan")
    assert first_knowledge.status_code == 200
    assert first_knowledge.json()["added"] == 1

    first_scan = client.post("/api/scan")
    assert first_scan.status_code == 200
    assert first_scan.json()["projects_scanned"] == 1

    write_config(docs_root_b, projects_root_b)
    second_knowledge = client.post("/api/knowledge/scan")
    assert second_knowledge.status_code == 200
    assert second_knowledge.json()["added"] == 1

    second_scan = client.post("/api/scan")
    assert second_scan.status_code == 200
    assert second_scan.json()["projects_scanned"] == 1
    assert second_scan.json()["projects_created"] == 1

    with db.session() as conn:
        titles = {
            row["title"]
            for row in conn.execute("SELECT title FROM knowledge_docs").fetchall()
        }
        assert titles == {"a.txt", "b.txt"}


def test_delete_report_can_optionally_remove_report_file(
    isolated_db,
    tmp_path,
    client,
    monkeypatch,
):
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    report_path = reports_dir / "2026-12-31_test.md"
    report_path.write_text("联网调研报告正文", encoding="utf-8")
    cfg = make_config(tmp_path / "docs", reports_dir=str(reports_dir))
    monkeypatch.setattr(knowledge_router, "load_config", lambda: cfg)

    with db.session() as conn:
        cursor = conn.execute(
            """
            INSERT INTO knowledge_docs (
                doc_type, title, path, source_meta, mtime, file_size, chunk_count, updated_at
            )
            VALUES ('web_report', '测试报告', ?, '{}', 0, ?, 1, '2026-12-31T00:00:00Z')
            """,
            (report_path.resolve().as_posix(), report_path.stat().st_size),
        )
        report_id = int(cursor.lastrowid)
        conn.commit()

    response = client.delete(
        f"/api/knowledge/docs/{report_id}",
        params={"delete_file": "true"},
    )
    assert response.status_code == 200
    assert response.json()["file_deleted"] is True
    assert not report_path.exists()

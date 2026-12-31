from __future__ import annotations

from backend import db, scanner


def write_config(config_path, *, docs_root, projects_root, tmp_path) -> None:
    import yaml

    payload = {
        "knowledge": {
            "enabled": True,
            "local_roots": [str(docs_root)],
            "allowed_exts": [".md", ".txt", ".pdf", ".docx"],
            "ignore_dirs": [".git", "node_modules"],
            "max_file_size_mb": 20,
            "chunk_size": 100,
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


def test_sync_endpoint_hot_reloads_and_skips_unchanged_by_mtime(
    isolated_db,
    tmp_path,
    client,
    monkeypatch,
):
    from backend import config as config_module

    config_path = tmp_path / "config.yaml"
    monkeypatch.setattr(config_module, "CONFIG_PATH", config_path)
    monkeypatch.setattr(
        scanner,
        "list_conda_envs",
        lambda conda_exe="conda": [
            {"name": "TopPage", "path": "C:/envs/TopPage"},
            {"name": "orphan-env", "path": "C:/envs/orphan-env"},
        ],
    )

    docs_root_a = tmp_path / "docs_a"
    docs_root_a.mkdir()
    (docs_root_a / "a.txt").write_text("第一份同步文档", encoding="utf-8")
    projects_root_a = tmp_path / "projects_a"
    projects_root_a.mkdir()
    project_a = projects_root_a / "proj-a"
    project_a.mkdir()
    (project_a / "README.md").write_text("项目 A 说明", encoding="utf-8")

    write_config(
        config_path,
        docs_root=docs_root_a,
        projects_root=projects_root_a,
        tmp_path=tmp_path,
    )

    first = client.post("/api/sync")
    assert first.status_code == 200
    payload = first.json()
    assert payload["projects"]["projects_scanned"] == 1
    assert payload["projects"]["projects_created"] == 1
    assert payload["projects"]["files_indexed"] == 1
    assert payload["projects"]["conda_envs"] == 2
    assert payload["knowledge"]["added"] == 1
    assert payload["knowledge"]["skipped"] == 0

    with db.session() as conn:
        env_names = {
            row["name"] for row in conn.execute("SELECT name FROM conda_envs").fetchall()
        }
        assert env_names == {"TopPage", "orphan-env"}
        assert conn.execute("SELECT COUNT(*) AS n FROM knowledge_docs").fetchone()["n"] == 1

    second = client.post("/api/sync")
    assert second.status_code == 200
    repeated = second.json()
    assert repeated["projects"]["projects_created"] == 0
    assert repeated["projects"]["files_indexed"] == 0
    assert repeated["projects"]["files_skipped"] == 1
    assert repeated["knowledge"]["added"] == 0
    assert repeated["knowledge"]["updated"] == 0
    assert repeated["knowledge"]["skipped"] == 1

    docs_root_b = tmp_path / "docs_b"
    docs_root_b.mkdir()
    (docs_root_b / "b.md").write_text("第二份热读取文档", encoding="utf-8")
    projects_root_b = tmp_path / "projects_b"
    projects_root_b.mkdir()
    (projects_root_b / "proj-b").mkdir()
    write_config(
        config_path,
        docs_root=docs_root_b,
        projects_root=projects_root_b,
        tmp_path=tmp_path,
    )

    third = client.post("/api/sync")
    assert third.status_code == 200
    reloaded = third.json()
    assert reloaded["projects"]["projects_scanned"] == 1
    assert reloaded["projects"]["projects_created"] == 1
    assert reloaded["knowledge"]["added"] == 1

    with db.session() as conn:
        project_names = {
            row["name"] for row in conn.execute("SELECT name FROM projects").fetchall()
        }
        assert project_names == {"proj-a", "proj-b"}
        doc_titles = {
            row["title"] for row in conn.execute("SELECT title FROM knowledge_docs").fetchall()
        }
        assert doc_titles == {"a.txt", "b.md"}


def test_short_like_query_hits_knowledge_docs_deduped_by_doc_id(
    isolated_db,
    tmp_path,
    client,
    monkeypatch,
):
    from backend import config as config_module

    docs_root = tmp_path / "docs"
    docs_root.mkdir()
    (docs_root / "longzu.md").write_text("龙族路明非" * 100, encoding="utf-8")
    (docs_root / "other.txt").write_text("龙族与路明非的另一段记录", encoding="utf-8")
    config_path = tmp_path / "config.yaml"
    monkeypatch.setattr(config_module, "CONFIG_PATH", config_path)
    write_config(
        config_path,
        docs_root=docs_root,
        projects_root=tmp_path / "empty_projects",
        tmp_path=tmp_path,
    )

    sync_response = client.post("/api/sync")
    assert sync_response.status_code == 200
    assert sync_response.json()["knowledge"]["added"] == 2

    with db.session() as conn:
        expected_doc_ids = {
            row["id"] for row in conn.execute("SELECT id FROM knowledge_docs").fetchall()
        }
        assert len(expected_doc_ids) == 2
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM doc_chunks WHERE content LIKE '%龙族%'"
            ).fetchone()["n"]
            >= 2
        )

    short_query = client.get("/api/search", params={"q": "龙族"}).json()
    assert short_query["mode"] == "like"
    short_doc_hits = [
        item for item in short_query["results"] if item["entity_type"] == "doc_chunk"
    ]
    assert len(short_doc_hits) == 2
    assert {item["doc_id"] for item in short_doc_hits} == expected_doc_ids
    assert all(item["locator"] for item in short_doc_hits)

    fts_query = client.get("/api/search", params={"q": "路明非"}).json()
    assert fts_query["mode"] == "fts"
    fts_doc_hits = [
        item for item in fts_query["results"] if item["entity_type"] == "doc_chunk"
    ]
    assert len(fts_doc_hits) == 2
    assert {item["doc_id"] for item in fts_doc_hits} == expected_doc_ids
    assert all(item["locator"] for item in fts_doc_hits)

    knowledge_only = client.get(
        "/api/search",
        params={"q": "龙族", "scope": "knowledge"},
    ).json()
    assert {item["doc_id"] for item in knowledge_only["results"]} == expected_doc_ids

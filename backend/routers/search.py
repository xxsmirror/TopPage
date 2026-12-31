from __future__ import annotations

import re
import sqlite3

from fastapi import APIRouter, HTTPException, Query

from .. import db

router = APIRouter(prefix="/api/search", tags=["search"])

ALLOWED_ENTITY_TYPES = {"project", "note", "file", "conda", "clipboard", "doc_chunk"}
ALLOWED_SCOPES = {"all", "workspace", "knowledge"}
DOC_CHUNK_TYPE = "doc_chunk"
EMPTY_BRACKETS_RE = re.compile(r"\s*\[\]\s*")


def _clean_snippet(snippet: str | None) -> str:
    if not snippet:
        return ""
    return " ".join(EMPTY_BRACKETS_RE.sub(" ", snippet).split())


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_snippet(text: str, query: str, width: int = 80) -> str:
    if not text:
        return ""
    position = text.lower().find(query.lower())
    if position < 0:
        snippet = text[:width]
    else:
        start = max(0, position - width // 2)
        end = min(len(text), position + len(query) + width // 2)
        snippet = text[start:end]
        if start > 0:
            snippet = "…" + snippet
        if end < len(text):
            snippet = snippet + "…"
    return " ".join(snippet.split())


def _scope_clauses(scope: str, entity_type: str | None) -> tuple[list[str], list[str]]:
    clauses: list[str] = []
    params: list[str] = []
    if scope == "knowledge":
        clauses.append("entity_type = ?")
        params.append(DOC_CHUNK_TYPE)
    elif scope == "workspace":
        clauses.append("entity_type != ?")
        params.append(DOC_CHUNK_TYPE)
    if entity_type:
        clauses.append("entity_type = ?")
        params.append(entity_type)
    return clauses, params


def _search_fts(
    conn: sqlite3.Connection,
    query: str,
    entity_type: str | None,
    limit: int,
    scope: str = "all",
) -> list[dict]:
    match_query = '"' + query.replace('"', '""') + '"'
    sql = """
        SELECT entity_type, entity_id, title,
               snippet(search_fts, 3, '', '', '…', 12) AS snippet
        FROM search_fts
        WHERE search_fts MATCH ?
    """
    params: list = [match_query]
    clauses, clause_params = _scope_clauses(scope, entity_type)
    for clause in clauses:
        sql += f" AND {clause}"
    params.extend(clause_params)
    sql += " ORDER BY bm25(search_fts) LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [
        {
            "entity_type": row["entity_type"],
            "entity_id": row["entity_id"],
            "title": row["title"],
            "snippet": _clean_snippet(row["snippet"]),
        }
        for row in rows
    ]


def _search_like(
    conn: sqlite3.Connection,
    query: str,
    entity_type: str | None,
    limit: int,
    scope: str = "all",
) -> list[dict]:
    pattern = f"%{_escape_like(query)}%"
    sql = """
        SELECT entity_type, entity_id, title, body
        FROM search_fts
        WHERE (title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')
    """
    params: list = [pattern, pattern]
    clauses, clause_params = _scope_clauses(scope, entity_type)
    for clause in clauses:
        sql += f" AND {clause}"
    params.extend(clause_params)
    sql += (
        " ORDER BY CASE WHEN title LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END,"
        " entity_type, entity_id LIMIT ?"
    )
    params.extend([pattern, limit])
    rows = conn.execute(sql, params).fetchall()
    results = []
    for row in rows:
        title = row["title"] or ""
        body = row["body"] or ""
        source = body if query.lower() in body.lower() else title
        results.append(
            {
                "entity_type": row["entity_type"],
                "entity_id": row["entity_id"],
                "title": title,
                "snippet": _clean_snippet(_like_snippet(source, query)),
            }
        )
    return results


def _enrich_doc_chunks(conn: sqlite3.Connection, results: list[dict]) -> list[dict]:
    """补充 doc_chunk 命中的 doc_id / locator，并按 doc_id 去重防止长文档霸屏。"""
    chunk_ids: list[int] = []
    for item in results:
        if item["entity_type"] != DOC_CHUNK_TYPE:
            continue
        raw_id = str(item["entity_id"])
        if raw_id.isdigit():
            chunk_ids.append(int(raw_id))
    if not chunk_ids:
        return results

    placeholders = ",".join("?" for _ in chunk_ids)
    rows = conn.execute(
        f"""
        SELECT c.id AS chunk_id, c.doc_id, c.locator, d.doc_type, d.title AS doc_title
        FROM doc_chunks c
        JOIN knowledge_docs d ON d.id = c.doc_id
        WHERE c.id IN ({placeholders})
        """,
        chunk_ids,
    ).fetchall()
    meta = {int(row["chunk_id"]): row for row in rows}

    enriched: list[dict] = []
    seen_docs: set[int] = set()
    for item in results:
        if item["entity_type"] != DOC_CHUNK_TYPE:
            enriched.append(item)
            continue
        raw_id = str(item["entity_id"])
        if not raw_id.isdigit():
            continue
        info = meta.get(int(raw_id))
        if info is None:
            continue
        doc_id = int(info["doc_id"])
        if doc_id in seen_docs:
            continue
        seen_docs.add(doc_id)
        item["doc_id"] = doc_id
        item["locator"] = info["locator"]
        item["doc_type"] = info["doc_type"]
        item["title"] = info["doc_title"] or item["title"]
        enriched.append(item)
    return enriched


@router.get("")
def search(
    q: str = Query(default="", description="搜索关键词"),
    entity_type: str | None = Query(default=None),
    scope: str = Query(default="all", description="all | workspace | knowledge"),
    limit: int = Query(default=20, ge=1, le=100),
):
    query = q.strip()
    if scope not in ALLOWED_SCOPES:
        raise HTTPException(status_code=422, detail="不支持的 scope")
    if not query:
        return {"query": query, "mode": "empty", "scope": scope, "results": []}
    if entity_type and entity_type not in ALLOWED_ENTITY_TYPES:
        raise HTTPException(status_code=422, detail="不支持的 entity_type")
    raw_limit = min(max(limit * 5, limit), 200)
    with db.session() as conn:
        if len(query) >= 3:
            try:
                results = _search_fts(conn, query, entity_type, raw_limit, scope)
                mode = "fts"
            except sqlite3.OperationalError:
                results = _search_like(conn, query, entity_type, raw_limit, scope)
                mode = "like"
        else:
            results = _search_like(conn, query, entity_type, raw_limit, scope)
            mode = "like"
        results = _enrich_doc_chunks(conn, results)[:limit]
    return {"query": query, "mode": mode, "scope": scope, "results": results}

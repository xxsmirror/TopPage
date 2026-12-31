from __future__ import annotations

import re
import sqlite3

from fastapi import APIRouter, HTTPException, Query

from .. import db

router = APIRouter(prefix="/api/search", tags=["search"])

ALLOWED_ENTITY_TYPES = {"project", "note", "file", "conda", "clipboard"}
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


def _search_fts(
    conn: sqlite3.Connection,
    query: str,
    entity_type: str | None,
    limit: int,
) -> list[dict]:
    match_query = '"' + query.replace('"', '""') + '"'
    sql = """
        SELECT entity_type, entity_id, title,
               snippet(search_fts, 3, '', '', '…', 12) AS snippet
        FROM search_fts
        WHERE search_fts MATCH ?
    """
    params: list = [match_query]
    if entity_type:
        sql += " AND entity_type = ?"
        params.append(entity_type)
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
) -> list[dict]:
    pattern = f"%{_escape_like(query)}%"
    sql = """
        SELECT entity_type, entity_id, title, body
        FROM search_fts
        WHERE (title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')
    """
    params: list = [pattern, pattern]
    if entity_type:
        sql += " AND entity_type = ?"
        params.append(entity_type)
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


@router.get("")
def search(
    q: str = Query(default="", description="搜索关键词"),
    entity_type: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
):
    query = q.strip()
    if not query:
        return {"query": query, "mode": "empty", "results": []}
    if entity_type and entity_type not in ALLOWED_ENTITY_TYPES:
        raise HTTPException(status_code=422, detail="不支持的 entity_type")
    with db.session() as conn:
        if len(query) >= 3:
            try:
                results = _search_fts(conn, query, entity_type, limit)
                mode = "fts"
            except sqlite3.OperationalError:
                results = _search_like(conn, query, entity_type, limit)
                mode = "like"
        else:
            results = _search_like(conn, query, entity_type, limit)
            mode = "like"
    return {"query": query, "mode": mode, "results": results}

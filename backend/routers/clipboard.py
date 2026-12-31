from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .. import db
from ..config import load_config
from ..plugins import clipboard

router = APIRouter(prefix="/api/clipboard", tags=["clipboard"])

ContentType = Literal["text", "url", "json"]


class ClipboardIngestRequest(BaseModel):
    content: str
    content_type: ContentType | None = None
    auto_clean: bool = True


class ClipboardCleanRequest(BaseModel):
    content: str
    content_type: ContentType | None = None
    auto_clean_url: bool | None = None


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/history")
def list_history(
    limit: int = Query(default=100, ge=1, le=500),
    content_type: str | None = Query(default=None),
    q: str = Query(default=""),
):
    clauses: list[str] = []
    params: list = []
    if content_type:
        if content_type not in clipboard.CONTENT_TYPES:
            raise HTTPException(status_code=422, detail="不支持的 content_type")
        clauses.append("content_type = ?")
        params.append(content_type)
    keyword = q.strip()
    if keyword:
        clauses.append("content LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(keyword)}%")
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    with db.session() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM clipboard_history
            {where_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    return [clipboard.serialize_entry(row) for row in rows]


@router.post("/ingest", status_code=201)
def ingest_clipboard(payload: ClipboardIngestRequest):
    try:
        with db.session() as conn:
            return clipboard.ingest_content(
                conn,
                payload.content,
                auto_clean=payload.auto_clean,
                content_type=payload.content_type,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/clean")
def clean_clipboard(payload: ClipboardCleanRequest):
    cfg = load_config().get("clipboard", {}) or {}
    auto_clean_url = (
        payload.auto_clean_url
        if payload.auto_clean_url is not None
        else bool(cfg.get("auto_clean_url", True))
    )
    content_type = payload.content_type or clipboard.classify_content(payload.content)
    cleaned = clipboard.clean_content(
        payload.content,
        content_type=content_type,
        auto_clean_url=auto_clean_url,
    )
    return {
        "content": cleaned,
        "content_type": content_type,
        "changed": cleaned != payload.content,
    }


@router.get("/status")
def clipboard_status():
    cfg = load_config().get("clipboard", {}) or {}
    with db.session() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM clipboard_history"
        ).fetchone()[0]
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "poll_interval_ms": int(cfg.get("poll_interval_ms", 300)),
        "max_history": int(cfg.get("max_history", 500)),
        "auto_clean_url": bool(cfg.get("auto_clean_url", True)),
        "hotkey_clean_paste": str(cfg.get("hotkey_clean_paste", "alt+shift+v")),
        "history_count": int(count),
        "watcher_running": clipboard.watcher_running(),
    }


@router.delete("/history")
def clear_history():
    with db.session() as conn:
        rows = conn.execute("SELECT id FROM clipboard_history").fetchall()
        with db.transaction(conn):
            for row in rows:
                db.delete_fts(conn, "clipboard", row["id"])
            conn.execute("DELETE FROM clipboard_history")
    return {"ok": True, "deleted": len(rows)}


@router.get("/history/{entry_id}")
def get_history_entry(entry_id: int):
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM clipboard_history WHERE id = ?",
            (entry_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="剪贴板记录不存在")
    return clipboard.serialize_entry(row)


@router.delete("/history/{entry_id}")
def delete_history_entry(entry_id: int):
    with db.session() as conn:
        row = conn.execute(
            "SELECT id FROM clipboard_history WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="剪贴板记录不存在")
        with db.transaction(conn):
            conn.execute(
                "DELETE FROM clipboard_history WHERE id = ?",
                (entry_id,),
            )
            db.delete_fts(conn, "clipboard", entry_id)
    return {"ok": True, "deleted_id": entry_id}

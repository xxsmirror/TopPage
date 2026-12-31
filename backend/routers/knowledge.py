from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .. import db
from ..config import load_config
from ..plugins import doc_indexer, web_search

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])
web_router = APIRouter(prefix="/api/web", tags=["web"])


class WebSearchRequest(BaseModel):
    query: str
    mode: str = "fast"
    channel: str = "default"
    auto_save: bool = False


class SaveReportRequest(BaseModel):
    title: str = ""
    query: str = ""
    content: str
    mode: str = "fast"
    channel: str = "default"
    sources: list[dict] = Field(default_factory=list)


class WebCompareRequest(BaseModel):
    urls: list[str] = Field(default_factory=list)
    focus: str = ""
    auto_save: bool = False


class SaveCompareRequest(BaseModel):
    title: str = ""
    focus: str = ""
    content: str
    urls: list[str] = Field(default_factory=list)
    pages: list[dict] = Field(default_factory=list)


ALLOWED_DOC_TYPES = {"local_doc", "web_report", "web_compare"}
REPORT_DOC_TYPES = {"web_report", "web_compare"}


def _serialize_doc(row) -> dict:
    data = dict(row)
    try:
        data["source_meta"] = json.loads(data.get("source_meta") or "{}")
    except (TypeError, json.JSONDecodeError):
        data["source_meta"] = {}
    data["exists"] = Path(data["path"]).is_file()
    return data


@router.post("/scan")
def scan_knowledge():
    config = load_config()
    kcfg = doc_indexer.get_knowledge_config(config)
    if not kcfg["enabled"]:
        raise HTTPException(status_code=400, detail="知识库功能已在 config.yaml 中关闭")
    return doc_indexer.scan(config=config)


@router.get("/docs")
def list_knowledge_docs(
    doc_type: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
):
    if doc_type and doc_type not in ALLOWED_DOC_TYPES:
        raise HTTPException(status_code=422, detail="不支持的 doc_type")
    with db.session() as conn:
        if doc_type:
            rows = conn.execute(
                """
                SELECT * FROM knowledge_docs
                WHERE doc_type = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (doc_type, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM knowledge_docs
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    return [_serialize_doc(row) for row in rows]


@router.post("/open/{doc_id}")
def open_knowledge_doc(doc_id: int):
    with db.session() as conn:
        row = conn.execute(
            "SELECT id, path FROM knowledge_docs WHERE id = ?",
            (doc_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    path = Path(row["path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="原文件不存在或已被移动")
    try:
        if hasattr(os, "startfile"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["explorer", "/select,", str(path)])
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"打开文件失败：{exc}") from exc
    return {"ok": True, "doc_id": doc_id, "path": path.as_posix()}


@router.delete("/docs/{doc_id}")
def delete_knowledge_doc(
    doc_id: int,
    delete_file: bool = Query(default=False),
):
    with db.session() as conn:
        row = conn.execute(
            "SELECT id, doc_type, path FROM knowledge_docs WHERE id = ?",
            (doc_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        file_deleted = False
        if delete_file and row["doc_type"] in REPORT_DOC_TYPES:
            report_path = Path(row["path"])
            if report_path.is_file():
                try:
                    report_path.unlink()
                    file_deleted = True
                except OSError as exc:
                    raise HTTPException(
                        status_code=400,
                        detail=f"删除报告文件失败：{exc}",
                    ) from exc
        with db.transaction(conn):
            doc_indexer.delete_doc_index(conn, doc_id)
    return {"ok": True, "deleted_id": doc_id, "file_deleted": file_deleted}


@router.post("/save-report")
def save_report(payload: SaveReportRequest):
    config = load_config()
    try:
        return web_search.save_report(
            title=payload.title,
            content=payload.content,
            query=payload.query,
            mode=payload.mode,
            channel=payload.channel,
            sources=payload.sources,
            config=config,
        )
    except web_search.WebSearchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/save-compare")
def save_compare_report(payload: SaveCompareRequest):
    config = load_config()
    try:
        return web_search.save_compare(
            title=payload.title,
            focus=payload.focus,
            content=payload.content,
            urls=payload.urls,
            pages=payload.pages,
            config=config,
        )
    except web_search.WebSearchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@web_router.get("/channels")
def list_web_channels():
    config = load_config()
    cfg = web_search.get_web_search_config(config)
    return {
        "enabled": cfg["enabled"],
        "provider": cfg["provider"],
        "provider_configured": web_search.provider_configured(cfg),
        "llm_configured": web_search.is_llm_configured(config),
        "fetch_timeout_s": cfg["fetch_timeout_s"],
        "max_fetch_pages": cfg["max_fetch_pages"],
        "channels": list(cfg["channels"].values()),
        "modes": [
            {"value": "fast", "label": "极速模式"},
            {"value": "deep", "label": "深度模式"},
        ],
    }


@web_router.post("/search")
async def web_search_endpoint(payload: WebSearchRequest):
    config = load_config()
    try:
        return await web_search.search(
            payload.query,
            mode=payload.mode,
            channel=payload.channel,
            auto_save=payload.auto_save,
            config=config,
        )
    except web_search.WebSearchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@web_router.post("/compare")
async def web_compare_endpoint(payload: WebCompareRequest):
    config = load_config()
    try:
        return await web_search.compare(
            payload.urls,
            focus=payload.focus,
            auto_save=payload.auto_save,
            config=config,
        )
    except web_search.WebSearchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

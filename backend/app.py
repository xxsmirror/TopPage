from __future__ import annotations

import logging
import mimetypes
import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Any

# 修复 Windows 注册表导致 .js 被识别为 text/plain，避免 Vite 模块脚本被浏览器拦截
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import scanner
from .config import PROJECT_ROOT, load_config
from .db import check_db, init_db
from .plugins import doc_indexer
from .routers import (
    clipboard,
    conda,
    knowledge,
    launcher,
    notes,
    plugins,
    projects,
    search,
    slots,
)

logger = logging.getLogger("toppage.app")

FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
STARTUP_SYNC_DELAY_S = 1.5
STARTUP_SYNC_DISABLE_ENV = "TOPPAGE_DISABLE_STARTUP_SYNC"
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})

_sync_lock = threading.Lock()


def _empty_project_stats() -> dict[str, Any]:
    return {
        "projects_scanned": 0,
        "projects_created": 0,
        "projects_updated": 0,
        "files_indexed": 0,
        "files_skipped": 0,
        "files_removed": 0,
        "conda_envs": 0,
    }


def _empty_knowledge_stats() -> dict[str, Any]:
    return {
        "added": 0,
        "updated": 0,
        "skipped": 0,
        "removed": 0,
        "chunks_indexed": 0,
        "failed": 0,
        "duration_ms": 0.0,
    }


def run_sync(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """统一同步入口：进程内互斥，避免启动后台同步与手动同步并发撞车。"""
    if not _sync_lock.acquire(blocking=False):
        logger.info("已有同步任务正在执行，跳过本次重复触发")
        return {
            "skipped": True,
            "projects": _empty_project_stats(),
            "knowledge": _empty_knowledge_stats(),
        }
    try:
        cfg = config if config is not None else load_config()
        project_stats = scanner.scan(config=cfg)
        knowledge_stats = doc_indexer.scan(config=cfg)
        return {
            "skipped": False,
            "projects": project_stats,
            "knowledge": knowledge_stats,
        }
    finally:
        _sync_lock.release()


def _run_startup_sync() -> None:
    try:
        time.sleep(STARTUP_SYNC_DELAY_S)
        result = run_sync()
        logger.info(
            "启动后台同步完成：项目 %s 个，知识库新增 %s / 更新 %s / 跳过 %s",
            result["projects"].get("projects_scanned", 0),
            result["knowledge"].get("added", 0),
            result["knowledge"].get("updated", 0),
            result["knowledge"].get("skipped", 0),
        )
    except Exception:
        logger.exception("启动后台同步失败")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    if not os.environ.get(STARTUP_SYNC_DISABLE_ENV):
        threading.Thread(
            target=_run_startup_sync,
            name="toppage-startup-sync",
            daemon=True,
        ).start()
    yield


app = FastAPI(title="TopPage", version="3.0.1", lifespan=lifespan)


def _is_allowed_host(host_header: str | None) -> bool:
    host = (host_header or "").strip().lower()
    if not host or host.startswith("["):
        return False
    hostname = host.split(":", 1)[0]
    return hostname in ALLOWED_HOSTS


@app.middleware("http")
async def validate_host(request: Request, call_next):
    """仅放行本机 Host，防范浏览器 DNS Rebinding 访问本地控制台。"""
    if not _is_allowed_host(request.headers.get("host")):
        return JSONResponse(status_code=403, content={"detail": "仅允许从本机访问 TopPage"})
    return await call_next(request)


app.include_router(slots.router)
app.include_router(projects.router)
app.include_router(notes.router)
app.include_router(search.router)
app.include_router(launcher.router)
app.include_router(conda.router)
app.include_router(clipboard.router)
app.include_router(plugins.router)
app.include_router(knowledge.router)
app.include_router(knowledge.web_router)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


@app.post("/api/desktop/wakeup")
def wakeup_desktop():
    from . import desktop as desktop_shell

    return desktop_shell.wakeup_main_window()


@app.post("/api/scan")
def scan_all():
    # 每次扫描前重新读取 config.yaml，修改 scan_roots 后无需重启即可生效
    config = load_config()
    return scanner.scan(config=config)


@app.post("/api/sync")
def sync_all():
    # 统一同步：每次热读取 config.yaml，依次刷新项目/Conda 与本地知识库索引
    return run_sync(load_config())


@app.get("/api/health")
def health():
    db_ok = check_db()
    payload = {
        "status": "ok" if db_ok else "error",
        "database": "ok" if db_ok else "error",
    }
    if not db_ok:
        return JSONResponse(status_code=503, content=payload)
    return payload


if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    server = load_config().get("server", {})
    uvicorn.run(
        app,
        host=server.get("host", "127.0.0.1"),
        port=int(server.get("port", 18420)),
    )

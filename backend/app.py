from __future__ import annotations

import mimetypes
from contextlib import asynccontextmanager

# 修复 Windows 注册表导致 .js 被识别为 text/plain，避免 Vite 模块脚本被浏览器拦截
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")

from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import scanner
from .config import PROJECT_ROOT, load_config
from .db import check_db, init_db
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

FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="TopPage", version="0.1.0", lifespan=lifespan)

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

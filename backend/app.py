from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import PROJECT_ROOT, load_config
from .db import check_db, init_db
from .routers import notes, projects, search, slots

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

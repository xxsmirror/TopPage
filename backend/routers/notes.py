from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .. import db
from ..utils import normalize_path, now_iso, serialize_note

router = APIRouter(prefix="/api/notes", tags=["notes"])

MAX_TXT_FILE_BYTES = 5 * 1024 * 1024


class NoteCreate(BaseModel):
    project_id: int | None = None
    title: str = ""
    content: str
    is_pinned: bool = False
    source: str = "manual"


class NoteUpdate(BaseModel):
    project_id: int | None = None
    title: str | None = None
    content: str | None = None
    is_pinned: bool | None = None


class ImportTxtRequest(BaseModel):
    paths: list[str] = []
    directory: str | None = None
    project_id: int | None = None


def _ensure_project(conn, project_id: int) -> None:
    row = conn.execute(
        "SELECT 1 FROM projects WHERE id = ?",
        (project_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="项目不存在")


def _read_txt(file_path: Path) -> str:
    raw = file_path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _collect_txt_files(payload: ImportTxtRequest) -> list[Path]:
    files: list[Path] = []
    seen: set[str] = set()

    def add_file(candidate: Path) -> None:
        if not candidate.is_file() or candidate.suffix.lower() != ".txt":
            return
        key = normalize_path(candidate)
        if key in seen:
            return
        seen.add(key)
        files.append(candidate)

    if payload.directory:
        directory = Path(payload.directory)
        if not directory.is_dir():
            raise HTTPException(
                status_code=400,
                detail=f"目录不存在: {payload.directory}",
            )
        for child in sorted(directory.iterdir(), key=lambda item: item.name.lower()):
            add_file(child)

    for raw_path in payload.paths:
        candidate = Path(raw_path)
        if candidate.is_dir():
            for child in sorted(candidate.iterdir(), key=lambda item: item.name.lower()):
                add_file(child)
        elif candidate.is_file():
            add_file(candidate)

    return files


@router.get("")
def list_notes(
    project_id: int | None = Query(default=None),
    pinned: bool | None = Query(default=None),
):
    clauses = []
    params: list = []
    if project_id is not None:
        clauses.append("project_id = ?")
        params.append(project_id)
    if pinned is not None:
        clauses.append("is_pinned = ?")
        params.append(int(pinned))
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db.session() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM notes
            {where_sql}
            ORDER BY is_pinned DESC, updated_at DESC, id DESC
            """,
            params,
        ).fetchall()
    return [serialize_note(row) for row in rows]


@router.post("", status_code=201)
def create_note(payload: NoteCreate):
    now = now_iso()
    with db.session() as conn:
        if payload.project_id is not None:
            _ensure_project(conn, payload.project_id)
        with db.transaction(conn):
            cursor = conn.execute(
                """
                INSERT INTO notes (
                    project_id, title, content, is_pinned, source, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.project_id,
                    payload.title,
                    payload.content,
                    int(payload.is_pinned),
                    payload.source,
                    now,
                    now,
                ),
            )
            note_id = int(cursor.lastrowid)
            db.upsert_fts(conn, "note", note_id, payload.title, payload.content)
        row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    return serialize_note(row)


@router.post("/import-txt")
def import_txt(payload: ImportTxtRequest):
    files = _collect_txt_files(payload)
    if not files:
        raise HTTPException(status_code=400, detail="未找到可导入的 .txt 文件")
    now = now_iso()
    created: list[dict] = []
    skipped = 0
    with db.session() as conn:
        if payload.project_id is not None:
            _ensure_project(conn, payload.project_id)
        with db.transaction(conn):
            for file_path in files:
                try:
                    if file_path.stat().st_size > MAX_TXT_FILE_BYTES:
                        skipped += 1
                        continue
                except OSError:
                    skipped += 1
                    continue
                content = _read_txt(file_path)
                title = file_path.stem
                cursor = conn.execute(
                    """
                    INSERT INTO notes (
                        project_id, title, content, is_pinned, source, created_at, updated_at
                    )
                    VALUES (?, ?, ?, 0, 'import_txt', ?, ?)
                    """,
                    (payload.project_id, title, content, now, now),
                )
                note_id = int(cursor.lastrowid)
                db.upsert_fts(conn, "note", note_id, title, content)
                row = conn.execute(
                    "SELECT * FROM notes WHERE id = ?",
                    (note_id,),
                ).fetchone()
                created.append(serialize_note(row))
    return {"imported": len(created), "skipped": skipped, "notes": created}


@router.get("/{note_id}")
def get_note(note_id: int):
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM notes WHERE id = ?",
            (note_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="笔记不存在")
    return serialize_note(row)


@router.patch("/{note_id}")
def update_note(note_id: int, payload: NoteUpdate):
    updates = payload.model_dump(exclude_unset=True)
    if "title" in updates and updates["title"] is None:
        raise HTTPException(status_code=422, detail="title 不能为空")
    if "content" in updates and updates["content"] is None:
        raise HTTPException(status_code=422, detail="content 不能为空")
    if "is_pinned" in updates and updates["is_pinned"] is None:
        raise HTTPException(status_code=422, detail="is_pinned 不能为空")
    with db.session() as conn:
        existing = conn.execute(
            "SELECT * FROM notes WHERE id = ?",
            (note_id,),
        ).fetchone()
        if existing is None:
            raise HTTPException(status_code=404, detail="笔记不存在")
        if "project_id" in updates and updates["project_id"] is not None:
            _ensure_project(conn, updates["project_id"])
        if not updates:
            return serialize_note(existing)
        updates["updated_at"] = now_iso()
        columns = ", ".join(f"{key} = ?" for key in updates)
        values = [
            int(value) if key == "is_pinned" else value
            for key, value in updates.items()
        ]
        values.append(note_id)
        with db.transaction(conn):
            conn.execute(f"UPDATE notes SET {columns} WHERE id = ?", values)
            row = conn.execute(
                "SELECT * FROM notes WHERE id = ?",
                (note_id,),
            ).fetchone()
            db.upsert_fts(conn, "note", note_id, row["title"], row["content"])
    return serialize_note(row)


@router.delete("/{note_id}")
def delete_note(note_id: int):
    with db.session() as conn:
        existing = conn.execute(
            "SELECT id FROM notes WHERE id = ?",
            (note_id,),
        ).fetchone()
        if existing is None:
            raise HTTPException(status_code=404, detail="笔记不存在")
        with db.transaction(conn):
            conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            db.delete_fts(conn, "note", note_id)
    return {"ok": True, "deleted_id": note_id}

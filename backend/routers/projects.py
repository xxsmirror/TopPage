from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .. import db, scanner
from ..config import load_config
from ..utils import (
    now_iso,
    parse_sub_actions,
    serialize_project,
    sync_project_fts,
)

router = APIRouter(prefix="/api/projects", tags=["projects"])

PATCHABLE_FIELDS = (
    "name",
    "conda_env",
    "anchor_note",
    "start_cmd",
    "tags",
    "git_branch",
)


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1)
    path: str = Field(min_length=1)
    conda_env: str = ""
    anchor_note: str = ""
    port: int | None = None
    start_cmd: str = ""
    tags: str = ""
    git_branch: str = ""


class ProjectUpdate(BaseModel):
    name: str | None = None
    conda_env: str | None = None
    anchor_note: str | None = None
    port: int | None = None
    start_cmd: str | None = None
    tags: str | None = None
    git_branch: str | None = None


@router.get("")
def list_projects(
    status: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
):
    order_sql = (
        "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'cold' THEN 1 ELSE 2 END, "
        "updated_at DESC, id DESC LIMIT ?"
    )
    with db.session() as conn:
        if status:
            rows = conn.execute(
                f"SELECT * FROM projects WHERE status = ? {order_sql}",
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT * FROM projects {order_sql}",
                (limit,),
            ).fetchall()
    return [serialize_project(row) for row in rows]


@router.post("/scan")
def scan_projects():
    # 每次扫描前重新读取 config.yaml，修改 scan_roots 后无需重启即可生效
    config = load_config()
    return scanner.scan(config=config)


@router.post("", status_code=201)
def create_project(payload: ProjectCreate):
    now = now_iso()
    with db.session() as conn:
        existing = conn.execute(
            "SELECT id FROM projects WHERE path = ?",
            (payload.path,),
        ).fetchone()
        if existing is not None:
            raise HTTPException(status_code=409, detail="项目路径已存在")
        try:
            with db.transaction(conn):
                cursor = conn.execute(
                    """
                    INSERT INTO projects (
                        name, path, conda_env, status, slot_index, anchor_note,
                        port, start_cmd, tags, git_branch, updated_at
                    )
                    VALUES (?, ?, ?, 'cold', NULL, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        payload.name,
                        payload.path,
                        payload.conda_env,
                        payload.anchor_note,
                        payload.port,
                        payload.start_cmd,
                        payload.tags,
                        payload.git_branch,
                        now,
                    ),
                )
                project_id = int(cursor.lastrowid)
                sync_project_fts(conn, project_id)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="项目路径已存在") from exc
        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
    return serialize_project(row)


@router.get("/{project_id}")
def get_project(project_id: int):
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return serialize_project(row)


@router.patch("/{project_id}")
def update_project(project_id: int, payload: ProjectUpdate):
    updates = payload.model_dump(exclude_unset=True)
    for field in PATCHABLE_FIELDS:
        if field in updates and updates[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} 不能为空")
    with db.session() as conn:
        existing = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
        if existing is None:
            raise HTTPException(status_code=404, detail="项目不存在")
        if not updates:
            return serialize_project(existing)
        updates["updated_at"] = now_iso()
        columns = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [project_id]
        with db.transaction(conn):
            conn.execute(f"UPDATE projects SET {columns} WHERE id = ?", values)
            sync_project_fts(conn, project_id)
        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
    return serialize_project(row)


@router.delete("/{project_id}")
def delete_project(project_id: int):
    with db.session() as conn:
        row = conn.execute(
            "SELECT id FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="项目不存在")
        file_rows = conn.execute(
            "SELECT path FROM indexed_files WHERE project_id = ?",
            (project_id,),
        ).fetchall()
        now = now_iso()
        with db.transaction(conn):
            # 清理其他活跃槽位 sub_actions 中指向该项目的悬空引用
            slot_rows = conn.execute(
                "SELECT id, sub_actions FROM projects WHERE status = 'active' AND id != ?",
                (project_id,),
            ).fetchall()
            for slot_row in slot_rows:
                actions = parse_sub_actions(slot_row["sub_actions"])
                filtered = [
                    item
                    for item in actions
                    if not (
                        isinstance(item, dict)
                        and str(item.get("project_id")) == str(project_id)
                    )
                ]
                if len(filtered) == len(actions):
                    continue
                conn.execute(
                    "UPDATE projects SET sub_actions = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(filtered, ensure_ascii=False), now, slot_row["id"]),
                )
                sync_project_fts(conn, int(slot_row["id"]))
            for file_row in file_rows:
                db.delete_fts(conn, "file", file_row["path"])
            db.delete_fts(conn, "project", project_id)
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    return {"ok": True, "deleted_id": project_id}

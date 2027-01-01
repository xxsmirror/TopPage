from __future__ import annotations

import json
import socket
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..utils import now_iso, parse_sub_actions, serialize_project, sync_project_fts

router = APIRouter(prefix="/api/slots", tags=["slots"])

PORT_CHECK_TIMEOUT = 0.05


class PromoteRequest(BaseModel):
    project_id: int
    mode: Literal["replace", "merge"] = "replace"
    target_slot: int | None = Field(default=None, ge=1, le=3)


class DemoteRequest(BaseModel):
    project_id: int


def is_port_alive(port: int | None, timeout: float = PORT_CHECK_TIMEOUT) -> bool:
    if not port or port < 1 or port > 65535:
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _active_by_slot(conn) -> dict[int, object]:
    rows = conn.execute(
        "SELECT * FROM projects WHERE status = 'active' ORDER BY slot_index"
    ).fetchall()
    return {int(row["slot_index"]): row for row in rows}


def _slot_payload(conn) -> list[dict]:
    by_slot = _active_by_slot(conn)
    payload = []
    for index in (1, 2, 3):
        row = by_slot.get(index)
        project = serialize_project(row) if row is not None else None
        port_alive = is_port_alive(project["port"]) if project is not None else False
        payload.append(
            {
                "slot_index": index,
                "project": project,
                "port_alive": port_alive,
            }
        )
    return payload


def _strip_sub_action_refs(
    conn,
    project_id: int,
    exclude_ids: set[int],
    now: str,
) -> None:
    """清理其他活跃槽位 sub_actions 中指向已入槽项目的悬空引用。"""
    rows = conn.execute(
        "SELECT id, sub_actions FROM projects WHERE status = 'active'"
    ).fetchall()
    for row in rows:
        row_id = int(row["id"])
        if row_id in exclude_ids:
            continue
        actions = parse_sub_actions(row["sub_actions"])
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
            (json.dumps(filtered, ensure_ascii=False), now, row_id),
        )
        sync_project_fts(conn, row_id)


def _slot_summaries(conn) -> list[dict]:
    by_slot = _active_by_slot(conn)
    summaries = []
    for index in (1, 2, 3):
        row = by_slot.get(index)
        summaries.append(
            {
                "slot_index": index,
                "project_id": row["id"] if row is not None else None,
                "name": row["name"] if row is not None else None,
                "path": row["path"] if row is not None else None,
            }
        )
    return summaries


def _promote(conn, payload: PromoteRequest) -> dict:
    project = conn.execute(
        "SELECT * FROM projects WHERE id = ?",
        (payload.project_id,),
    ).fetchone()
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    now = now_iso()
    active = _active_by_slot(conn)

    if payload.mode == "merge":
        if payload.target_slot is None:
            raise HTTPException(status_code=400, detail="merge 模式必须指定 target_slot")
        occupant = active.get(payload.target_slot)
        if occupant is None:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "目标槽位为空，无法合并",
                    "slots": _slot_summaries(conn),
                },
            )
        if occupant["id"] == project["id"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "不能将项目合并到自身所在槽位",
                    "slots": _slot_summaries(conn),
                },
            )
        sub_actions = parse_sub_actions(occupant["sub_actions"])
        exists = any(
            isinstance(item, dict) and item.get("project_id") == project["id"]
            for item in sub_actions
        )
        if not exists:
            sub_actions.append(
                {
                    "project_id": project["id"],
                    "name": project["name"],
                    "path": project["path"],
                }
            )
        conn.execute(
            "UPDATE projects SET sub_actions = ?, updated_at = ? WHERE id = ?",
            (json.dumps(sub_actions, ensure_ascii=False), now, occupant["id"]),
        )
        conn.execute(
            "UPDATE projects SET status = 'cold', slot_index = NULL, updated_at = ? WHERE id = ?",
            (now, project["id"]),
        )
        _strip_sub_action_refs(conn, int(project["id"]), {int(occupant["id"])}, now)
        sync_project_fts(conn, occupant["id"])
        sync_project_fts(conn, project["id"])
        updated = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project["id"],),
        ).fetchone()
        updated_occupant = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (occupant["id"],),
        ).fetchone()
        return {
            "mode": "merge",
            "target_slot": payload.target_slot,
            "project": serialize_project(updated),
            "slot_project": serialize_project(updated_occupant),
            "sub_actions": sub_actions,
        }

    target = payload.target_slot
    if target is None:
        occupied = set(active)
        target = next((idx for idx in (1, 2, 3) if idx not in occupied), None)
        if target is None:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "3 个前台槽位已满，请指定 target_slot 执行 replace，或使用 merge 模式",
                    "slots": _slot_summaries(conn),
                },
            )

    occupant = active.get(target)
    demoted_id = None
    if occupant is not None and occupant["id"] != project["id"]:
        conn.execute(
            "UPDATE projects SET status = 'cold', slot_index = NULL, updated_at = ? WHERE id = ?",
            (now, occupant["id"]),
        )
        demoted_id = int(occupant["id"])

    conn.execute(
        """
        UPDATE projects
        SET status = 'active', slot_index = ?, last_active_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (target, now, now, project["id"]),
    )
    _strip_sub_action_refs(conn, int(project["id"]), {int(project["id"])}, now)
    sync_project_fts(conn, project["id"])
    if demoted_id is not None:
        sync_project_fts(conn, demoted_id)

    updated = conn.execute(
        "SELECT * FROM projects WHERE id = ?",
        (project["id"],),
    ).fetchone()
    return {
        "mode": "replace",
        "slot_index": target,
        "project": serialize_project(updated),
        "demoted_project_id": demoted_id,
        "slots": _slot_summaries(conn),
    }


@router.get("")
def list_slots():
    with db.session() as conn:
        return _slot_payload(conn)


@router.post("/demote")
def demote_slot(payload: DemoteRequest):
    now = now_iso()
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (payload.project_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="项目不存在")
        with db.transaction(conn):
            conn.execute(
                "UPDATE projects SET status = 'cold', slot_index = NULL, updated_at = ? WHERE id = ?",
                (now, payload.project_id),
            )
            sync_project_fts(conn, payload.project_id)
        updated = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (payload.project_id,),
        ).fetchone()
    return {"ok": True, "project": serialize_project(updated)}


@router.post("/promote")
def promote_slot(payload: PromoteRequest):
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = _promote(conn, payload)
        except Exception:
            conn.rollback()
            raise
        conn.commit()
        return result

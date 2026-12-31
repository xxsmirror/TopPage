from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import db, launcher

router = APIRouter(prefix="/api/launch", tags=["launcher"])


class LaunchRequest(BaseModel):
    action: Literal["terminal", "editor", "start_cmd"]


@router.post("/{project_id}")
def launch_project(project_id: int, payload: LaunchRequest):
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    try:
        return launcher.launch_project(dict(row), payload.action)
    except launcher.LaunchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

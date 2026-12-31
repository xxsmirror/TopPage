from __future__ import annotations

from fastapi import APIRouter

from .. import db

router = APIRouter(prefix="/api/conda", tags=["conda"])


@router.get("/envs")
def list_conda_envs():
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT c.name, c.path,
                   CASE WHEN EXISTS (
                       SELECT 1 FROM projects p WHERE p.conda_env = c.name
                   ) THEN 0 ELSE 1 END AS is_orphan,
                   c.last_scanned_at
            FROM conda_envs c
            ORDER BY is_orphan DESC, c.name COLLATE NOCASE
            """
        ).fetchall()
    return [
        {
            "name": row["name"],
            "path": row["path"],
            "is_orphan": bool(row["is_orphan"]),
            "last_scanned_at": row["last_scanned_at"],
        }
        for row in rows
    ]

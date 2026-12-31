from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import db


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def normalize_path(path: Path) -> str:
    return path.resolve().as_posix()


def parse_sub_actions(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    return parsed if isinstance(parsed, list) else []


def serialize_project(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["sub_actions"] = parse_sub_actions(data.get("sub_actions"))
    return data


def serialize_note(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["is_pinned"] = bool(data.get("is_pinned"))
    return data


def _sub_actions_search_text(raw: Any) -> str:
    parts: list[str] = []
    for item in parse_sub_actions(raw):
        if isinstance(item, dict):
            value = item.get("name") or item.get("path")
            if value:
                parts.append(str(value))
        elif isinstance(item, str) and item:
            parts.append(item)
    return " ".join(parts)


def sync_project_fts(conn: sqlite3.Connection, project_id: int) -> None:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        db.delete_fts(conn, "project", project_id)
        return
    body = " ".join(
        filter(
            None,
            [
                row["path"],
                row["conda_env"],
                row["tags"],
                row["anchor_note"],
                row["start_cmd"],
                _sub_actions_search_text(row["sub_actions"]),
            ],
        )
    )
    db.upsert_fts(conn, "project", project_id, row["name"], body)

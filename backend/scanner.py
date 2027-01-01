from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import db
from .config import PROJECT_ROOT, load_config
from .utils import normalize_path, now_iso, sync_project_fts

CONDA_ENV_PATH_RE = re.compile(r"/envs/([^/]+)(?:/|$)")
INTERPRETER_KEYS = (
    "python.defaultInterpreterPath",
    "python.pythonPath",
    "python.condaPath",
)


def read_git_branch(project_dir: Path) -> str:
    head_path = project_dir / ".git" / "HEAD"
    try:
        text = head_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if not text:
        return ""
    if text.startswith("ref:"):
        ref = text[4:].strip()
        prefix = "refs/heads/"
        return ref[len(prefix) :] if ref.startswith(prefix) else ref
    return text[:12]


def _env_name_from_interpreter(value: str) -> str:
    normalized = value.replace("\\", "/")
    match = CONDA_ENV_PATH_RE.search(normalized)
    return match.group(1) if match else ""


def read_conda_env(project_dir: Path) -> str:
    settings_path = project_dir / ".vscode" / "settings.json"
    try:
        raw = settings_path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(
            r'"python\.(?:defaultInterpreterPath|pythonPath)"\s*:\s*"([^"]+)"',
            raw,
        )
        if not match:
            return ""
        return _env_name_from_interpreter(match.group(1).replace("\\\\", "\\"))
    if not isinstance(data, dict):
        return ""
    for key in INTERPRETER_KEYS:
        value = data.get(key)
        if isinstance(value, str):
            env_name = _env_name_from_interpreter(value)
            if env_name:
                return env_name
    return ""


def _resolve_conda_exe(conda_exe: str) -> str | None:
    if not conda_exe:
        return None
    candidate = Path(conda_exe)
    if candidate.is_file():
        return str(candidate)
    found = shutil.which(conda_exe)
    if found:
        return found
    if os.name == "nt" and not conda_exe.lower().endswith((".exe", ".bat", ".cmd")):
        for suffix in (".bat", ".exe", ".cmd"):
            found = shutil.which(conda_exe + suffix)
            if found:
                return found
    return None


def _build_conda_command(executable: str) -> list[str]:
    args = [executable, "env", "list", "--json"]
    if os.name == "nt" and executable.lower().endswith((".bat", ".cmd")):
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        args = [comspec, "/c", *args]
    return args


def list_conda_envs(conda_exe: str = "conda") -> list[dict[str, str]] | None:
    executable = _resolve_conda_exe(conda_exe)
    if not executable:
        return None
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            _build_conda_command(executable),
            capture_output=True,
            timeout=20,
            creationflags=creationflags,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        payload = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None
    envs: list[dict[str, str]] = []
    for raw_path in payload.get("envs", []):
        if not isinstance(raw_path, str) or not raw_path:
            continue
        env_path = Path(raw_path)
        name = env_path.name if env_path.parent.name.lower() == "envs" else "base"
        envs.append({"name": name, "path": env_path.as_posix()})
    return envs


def _scan_project_dirs(scan_roots: list[str], ignore_dirs: set[str]) -> list[Path]:
    ignore_lower = {name.lower() for name in ignore_dirs}
    dirs: list[Path] = []
    seen: set[str] = set()
    for raw_root in scan_roots:
        root = Path(raw_root)
        if not root.is_absolute():
            root = PROJECT_ROOT / root
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir(), key=lambda item: item.name.lower()):
            if not child.is_dir():
                continue
            if child.name.startswith(".") or child.name.lower() in ignore_lower:
                continue
            resolved = child.resolve()
            key = str(resolved).lower() if os.name == "nt" else str(resolved)
            if key in seen:
                continue
            seen.add(key)
            dirs.append(resolved)
    return dirs


def _upsert_project(
    conn,
    project_dir: Path,
    conda_env: str,
    git_branch: str,
    now: str,
) -> tuple[int, bool]:
    path = normalize_path(project_dir)
    row = conn.execute("SELECT * FROM projects WHERE path = ?", (path,)).fetchone()
    if row is None:
        cursor = conn.execute(
            """
            INSERT INTO projects (name, path, conda_env, status, slot_index, tags, git_branch, updated_at)
            VALUES (?, ?, ?, 'cold', NULL, '', ?, ?)
            """,
            (project_dir.name, path, conda_env, git_branch, now),
        )
        project_id = int(cursor.lastrowid)
        created = True
    else:
        project_id = int(row["id"])
        merged_conda = conda_env if conda_env else row["conda_env"]
        merged_branch = git_branch if git_branch else row["git_branch"]
        # 保留用户自定义的项目名；仅扫描字段实际变化时才落库并刷新 updated_at
        if (
            merged_conda != row["conda_env"]
            or merged_branch != row["git_branch"]
        ):
            conn.execute(
                "UPDATE projects SET conda_env = ?, git_branch = ?, updated_at = ? WHERE id = ?",
                (merged_conda, merged_branch, now, project_id),
            )
        created = False
    sync_project_fts(conn, project_id)
    return project_id, created


def _index_project_files(
    conn,
    project_id: int,
    project_dir: Path,
    index_filenames: list[str],
    max_size_kb: int,
    now: str,
    stats: dict[str, int],
) -> None:
    max_bytes = max_size_kb * 1024
    for filename in index_filenames:
        file_path = project_dir / filename
        if not file_path.is_file():
            continue
        try:
            file_stat = file_path.stat()
        except OSError:
            continue
        path_str = normalize_path(file_path)
        existing = conn.execute(
            "SELECT mtime FROM indexed_files WHERE path = ?",
            (path_str,),
        ).fetchone()
        if file_stat.st_size > max_bytes:
            if existing is not None:
                conn.execute("DELETE FROM indexed_files WHERE path = ?", (path_str,))
                db.delete_fts(conn, "file", path_str)
            continue
        if existing is not None and float(existing["mtime"]) == file_stat.st_mtime:
            stats["files_skipped"] += 1
            continue
        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        conn.execute(
            """
            INSERT INTO indexed_files (path, project_id, mtime, indexed_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                project_id = excluded.project_id,
                mtime = excluded.mtime,
                indexed_at = excluded.indexed_at
            """,
            (path_str, project_id, file_stat.st_mtime, now),
        )
        db.upsert_fts(conn, "file", path_str, filename, content)
        stats["files_indexed"] += 1


def _sync_conda_envs(conn, envs: list[dict[str, str]], now: str) -> None:
    existing = {row["name"] for row in conn.execute("SELECT name FROM conda_envs")}
    current: set[str] = set()
    for env in envs:
        name = env["name"]
        if name in current:
            continue
        current.add(name)
        orphan = (
            1
            if conn.execute(
                "SELECT 1 FROM projects WHERE conda_env = ? LIMIT 1",
                (name,),
            ).fetchone()
            is None
            else 0
        )
        conn.execute(
            """
            INSERT INTO conda_envs (name, path, is_orphan, last_scanned_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                path = excluded.path,
                is_orphan = excluded.is_orphan,
                last_scanned_at = excluded.last_scanned_at
            """,
            (name, env["path"], orphan, now),
        )
        db.upsert_fts(conn, "conda", name, name, env["path"])
    for stale in existing - current:
        conn.execute("DELETE FROM conda_envs WHERE name = ?", (stale,))
        db.delete_fts(conn, "conda", stale)


def _cleanup_missing_files(conn, stats: dict[str, int]) -> None:
    rows = conn.execute("SELECT path FROM indexed_files").fetchall()
    for row in rows:
        path = row["path"]
        if Path(path).exists():
            continue
        conn.execute("DELETE FROM indexed_files WHERE path = ?", (path,))
        db.delete_fts(conn, "file", path)
        stats["files_removed"] += 1


def scan(
    config: dict[str, Any] | None = None,
    db_path: Path | None = None,
    conda_exe: str | None = None,
) -> dict[str, int]:
    cfg = config if config is not None else load_config()
    scanner_cfg = cfg.get("scanner", {}) or {}
    scan_roots = list(scanner_cfg.get("scan_roots", []) or [])
    ignore_dirs = set(scanner_cfg.get("ignore_dirs", []) or [])
    index_filenames = list(scanner_cfg.get("index_filenames", []) or [])
    max_size_kb = int(scanner_cfg.get("max_file_size_kb", 256))
    if conda_exe is None:
        conda_exe = (cfg.get("launcher", {}) or {}).get("conda_exe", "conda")

    stats = {
        "projects_scanned": 0,
        "projects_created": 0,
        "projects_updated": 0,
        "files_indexed": 0,
        "files_skipped": 0,
        "files_removed": 0,
        "conda_envs": 0,
    }
    project_dirs = _scan_project_dirs(scan_roots, ignore_dirs)
    stats["projects_scanned"] = len(project_dirs)
    envs = list_conda_envs(conda_exe)
    env_name_by_lower = (
        {env["name"].lower(): env["name"] for env in envs} if envs is not None else {}
    )
    now = now_iso()

    db.init_db(db_path)
    with db.session(db_path) as conn:
        with db.transaction(conn):
            for project_dir in project_dirs:
                git_branch = read_git_branch(project_dir)
                conda_env = read_conda_env(project_dir)
                if not conda_env:
                    conda_env = env_name_by_lower.get(project_dir.name.lower(), "")
                project_id, created = _upsert_project(
                    conn, project_dir, conda_env, git_branch, now
                )
                if created:
                    stats["projects_created"] += 1
                else:
                    stats["projects_updated"] += 1
                _index_project_files(
                    conn,
                    project_id,
                    project_dir,
                    index_filenames,
                    max_size_kb,
                    now,
                    stats,
                )
            if envs is not None:
                _sync_conda_envs(conn, envs, now)
                stats["conda_envs"] = len(envs)
            _cleanup_missing_files(conn, stats)
    return stats


if __name__ == "__main__":
    print(json.dumps(scan(), ensure_ascii=False, indent=2))

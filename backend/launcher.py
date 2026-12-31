from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import load_config

VALID_ACTIONS = ("terminal", "editor", "start_cmd")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)


class LaunchError(Exception):
    """可预期的拉起失败（配置缺失、目录不存在、进程启动失败）。"""


def _cmd_exe() -> str:
    return os.environ.get("COMSPEC", "cmd.exe")


def find_windows_terminal() -> str | None:
    if os.name != "nt":
        return None
    for name in ("wt.exe", "wt"):
        found = shutil.which(name)
        if found:
            return found
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidate = Path(local_app_data) / "Microsoft" / "WindowsApps" / "wt.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def build_terminal_command(
    project_path: str,
    conda_env: str = "",
    *,
    wt_exe: str | None = None,
    cmd_exe: str | None = None,
) -> list[str]:
    cmd = cmd_exe or _cmd_exe()
    env = (conda_env or "").strip()
    if wt_exe:
        if env:
            return [wt_exe, "-d", project_path, cmd, "/k", f"conda activate {env}"]
        return [wt_exe, "-d", project_path]
    command = f'cd /d "{project_path}"'
    if env:
        command += f" && conda activate {env}"
    return [cmd, "/k", command]


def build_start_cmd_command(
    project_path: str,
    start_cmd: str,
    conda_env: str = "",
    *,
    wt_exe: str | None = None,
    cmd_exe: str | None = None,
) -> list[str]:
    cmd = cmd_exe or _cmd_exe()
    env = (conda_env or "").strip()
    command = (start_cmd or "").strip()
    if wt_exe:
        payload = f"conda activate {env} && {command}" if env else command
        return [wt_exe, "-d", project_path, cmd, "/k", payload]
    inner = f'cd /d "{project_path}"'
    if env:
        inner += f" && conda activate {env}"
    if command:
        inner += f" && {command}"
    return [cmd, "/k", inner]


def resolve_editor_command(editor_cmd: str) -> list[str]:
    raw = (editor_cmd or "").strip() or "code"
    resolved = shutil.which(raw)
    if not resolved:
        candidate = Path(raw)
        if candidate.is_file():
            resolved = str(candidate)
    target = resolved or raw
    if os.name == "nt" and target.lower().endswith((".cmd", ".bat")):
        return [_cmd_exe(), "/c", target]
    return [target]


def build_editor_command(project_path: str, editor_cmd: str = "code") -> list[str]:
    return [*resolve_editor_command(editor_cmd), project_path]


def launch_project(
    project: dict[str, Any],
    action: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if action not in VALID_ACTIONS:
        raise LaunchError(f"不支持的拉起动作: {action}")

    project_path = str(project.get("path") or "").strip()
    conda_env = str(project.get("conda_env") or "").strip()
    start_cmd = str(project.get("start_cmd") or "").strip()

    if action == "start_cmd" and not start_cmd:
        raise LaunchError("该项目未配置 start_cmd，无法一键启动")

    if not project_path or not Path(project_path).is_dir():
        raise LaunchError(f"项目目录不存在: {project_path or '（空）'}")

    cfg = config if config is not None else load_config()
    launcher_cfg = cfg.get("launcher", {}) or {}
    editor_cmd = str(launcher_cfg.get("editor_cmd") or "code")

    try:
        if action == "editor":
            args = build_editor_command(project_path, editor_cmd)
            flags = CREATE_NO_WINDOW if os.name == "nt" else 0
            subprocess.Popen(args, cwd=project_path, creationflags=flags)
            return {
                "ok": True,
                "action": action,
                "editor": editor_cmd,
                "command": args,
            }

        wt_exe = find_windows_terminal()
        if action == "terminal":
            args = build_terminal_command(project_path, conda_env, wt_exe=wt_exe)
        else:
            args = build_start_cmd_command(
                project_path,
                start_cmd,
                conda_env,
                wt_exe=wt_exe,
            )
        flags = 0 if wt_exe else (CREATE_NEW_CONSOLE if os.name == "nt" else 0)
        subprocess.Popen(args, cwd=project_path, creationflags=flags)
        return {
            "ok": True,
            "action": action,
            "terminal": "wt" if wt_exe else "cmd",
            "command": args,
        }
    except OSError as exc:
        raise LaunchError(f"拉起进程失败: {exc}") from exc

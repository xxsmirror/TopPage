from __future__ import annotations

import os

import pytest

from backend import db, launcher


def _cmd_exe() -> str:
    return os.environ.get("COMSPEC", "cmd.exe")


def test_build_terminal_command_with_wt_and_conda():
    args = launcher.build_terminal_command(
        "E:/Space/Demo",
        "TopPage",
        wt_exe="wt.exe",
        cmd_exe="cmd.exe",
    )
    assert args == [
        "wt.exe",
        "-d",
        "E:/Space/Demo",
        "cmd.exe",
        "/k",
        "conda activate TopPage",
    ]


def test_build_terminal_command_with_wt_without_conda():
    args = launcher.build_terminal_command(
        "E:/Space/Demo",
        "",
        wt_exe="wt.exe",
        cmd_exe="cmd.exe",
    )
    assert args == ["wt.exe", "-d", "E:/Space/Demo"]


def test_build_terminal_command_fallback_cmd_with_conda():
    args = launcher.build_terminal_command(
        "E:/Space/Demo",
        "TopPage",
        wt_exe=None,
        cmd_exe="cmd.exe",
    )
    assert args == [
        "cmd.exe",
        "/k",
        'cd /d "E:/Space/Demo" && conda activate TopPage',
    ]


def test_build_terminal_command_fallback_cmd_without_conda():
    args = launcher.build_terminal_command(
        "E:/Space/Demo",
        "",
        wt_exe=None,
        cmd_exe="cmd.exe",
    )
    assert args == ["cmd.exe", "/k", 'cd /d "E:/Space/Demo"']


def test_build_start_cmd_command_with_wt_and_conda():
    args = launcher.build_start_cmd_command(
        "E:/Space/Demo",
        "npm run dev",
        "TopPage",
        wt_exe="wt.exe",
        cmd_exe="cmd.exe",
    )
    assert args == [
        "wt.exe",
        "-d",
        "E:/Space/Demo",
        "cmd.exe",
        "/k",
        "conda activate TopPage && npm run dev",
    ]


def test_build_start_cmd_command_fallback_cmd_with_conda():
    args = launcher.build_start_cmd_command(
        "E:/Space/Demo",
        "python app.py",
        "TopPage",
        wt_exe=None,
        cmd_exe="cmd.exe",
    )
    assert args == [
        "cmd.exe",
        "/k",
        'cd /d "E:/Space/Demo" && conda activate TopPage && python app.py',
    ]


def test_build_editor_command_handles_cmd_wrapper(monkeypatch):
    monkeypatch.setattr(
        launcher.shutil,
        "which",
        lambda name: r"C:\Tools\code.cmd" if name == "code" else None,
    )
    args = launcher.build_editor_command("E:/Space/Demo", "code")
    if os.name == "nt":
        assert args == [_cmd_exe(), "/c", r"C:\Tools\code.cmd", "E:/Space/Demo"]
    else:
        assert args == [r"C:\Tools\code.cmd", "E:/Space/Demo"]


def test_launch_project_terminal_prefers_wt(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "find_windows_terminal", lambda: "wt.exe")
    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda args, **kwargs: calls.append((args, kwargs)),
    )
    project = {
        "path": tmp_path.as_posix(),
        "conda_env": "TopPage",
        "start_cmd": "",
    }
    result = launcher.launch_project(project, "terminal", config={"launcher": {}})
    assert result["ok"] is True
    assert result["terminal"] == "wt"
    assert result["command"] == [
        "wt.exe",
        "-d",
        tmp_path.as_posix(),
        _cmd_exe(),
        "/k",
        "conda activate TopPage",
    ]
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == result["command"]
    assert kwargs["cwd"] == tmp_path.as_posix()


def test_launch_project_terminal_falls_back_to_cmd(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "find_windows_terminal", lambda: None)
    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda args, **kwargs: calls.append((args, kwargs)),
    )
    project = {
        "path": tmp_path.as_posix(),
        "conda_env": "TopPage",
        "start_cmd": "",
    }
    result = launcher.launch_project(project, "terminal", config={"launcher": {}})
    assert result["terminal"] == "cmd"
    expected = [
        _cmd_exe(),
        "/k",
        f'cd /d "{tmp_path.as_posix()}" && conda activate TopPage',
    ]
    assert result["command"] == expected
    assert calls[0][0] == expected
    if os.name == "nt":
        assert calls[0][1]["creationflags"] == launcher.CREATE_NEW_CONSOLE


def test_launch_project_start_cmd_requires_command(tmp_path, monkeypatch):
    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("未配置 start_cmd 不应拉起进程"),
    )
    project = {
        "path": tmp_path.as_posix(),
        "conda_env": "",
        "start_cmd": "",
    }
    with pytest.raises(launcher.LaunchError) as exc_info:
        launcher.launch_project(project, "start_cmd", config={"launcher": {}})
    assert "start_cmd" in str(exc_info.value)


def test_launch_project_start_cmd_keeps_window_open(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "find_windows_terminal", lambda: None)
    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda args, **kwargs: calls.append((args, kwargs)),
    )
    project = {
        "path": tmp_path.as_posix(),
        "conda_env": "TopPage",
        "start_cmd": "uvicorn app:app --reload",
    }
    result = launcher.launch_project(project, "start_cmd", config={"launcher": {}})
    expected = [
        _cmd_exe(),
        "/k",
        f'cd /d "{tmp_path.as_posix()}" && conda activate TopPage '
        "&& uvicorn app:app --reload",
    ]
    assert result["command"] == expected
    assert calls[0][0] == expected


def test_launch_project_editor_uses_config_cmd(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        launcher.shutil,
        "which",
        lambda name: r"C:\Tools\code.cmd" if name == "code" else None,
    )
    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda args, **kwargs: calls.append((args, kwargs)),
    )
    project = {
        "path": tmp_path.as_posix(),
        "conda_env": "",
        "start_cmd": "",
    }
    result = launcher.launch_project(
        project,
        "editor",
        config={"launcher": {"editor_cmd": "code"}},
    )
    assert result["action"] == "editor"
    assert result["command"][-1] == tmp_path.as_posix()
    assert calls[0][0] == result["command"]
    if os.name == "nt":
        assert calls[0][1]["creationflags"] == launcher.CREATE_NO_WINDOW


def test_launch_endpoint_and_errors(client, tmp_path, monkeypatch):
    project_dir = tmp_path / "Demo"
    project_dir.mkdir()
    created = client.post(
        "/api/projects",
        json={
            "name": "Demo",
            "path": project_dir.as_posix(),
            "conda_env": "TopPage",
        },
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]

    calls = []
    monkeypatch.setattr(launcher, "find_windows_terminal", lambda: "wt.exe")
    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda args, **kwargs: calls.append((args, kwargs)),
    )

    launched = client.post(
        f"/api/launch/{project_id}",
        json={"action": "terminal"},
    )
    assert launched.status_code == 200, launched.text
    assert launched.json()["terminal"] == "wt"
    assert calls[0][0][0] == "wt.exe"

    missing_start = client.post(
        f"/api/launch/{project_id}",
        json={"action": "start_cmd"},
    )
    assert missing_start.status_code == 400
    assert "start_cmd" in missing_start.json()["detail"]

    not_found = client.post("/api/launch/99999", json={"action": "terminal"})
    assert not_found.status_code == 404


def test_project_search_snippet_excludes_empty_sub_actions(client):
    created = client.post(
        "/api/projects",
        json={"name": "Alpha", "path": "E:/mock/Alpha"},
    )
    assert created.status_code == 201
    project_id = created.json()["id"]

    response = client.get("/api/search", params={"q": "mock"})
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    match = next(
        item
        for item in results
        if item["entity_type"] == "project" and item["entity_id"] == str(project_id)
    )
    assert "[]" not in match["snippet"]


def test_conda_envs_endpoint_marks_orphans_live(client, isolated_db):
    created = client.post(
        "/api/projects",
        json={
            "name": "Bound",
            "path": "E:/mock/Bound",
            "conda_env": "BoundEnv",
        },
    )
    assert created.status_code == 201

    conn = db.connect(isolated_db)
    try:
        conn.execute(
            "INSERT INTO conda_envs (name, path, is_orphan, last_scanned_at) "
            "VALUES ('BoundEnv', 'E:/envs/BoundEnv', 0, '2026-01-01T00:00:00')"
        )
        conn.execute(
            "INSERT INTO conda_envs (name, path, is_orphan, last_scanned_at) "
            "VALUES ('OrphanEnv', 'E:/envs/OrphanEnv', 1, '2026-01-01T00:00:00')"
        )
        conn.commit()
    finally:
        conn.close()

    response = client.get("/api/conda/envs")
    assert response.status_code == 200, response.text
    envs = {item["name"]: item for item in response.json()}
    assert envs["BoundEnv"]["is_orphan"] is False
    assert envs["OrphanEnv"]["is_orphan"] is True

    project_id = created.json()["id"]
    patched = client.patch(
        f"/api/projects/{project_id}",
        json={"conda_env": ""},
    )
    assert patched.status_code == 200
    envs_after = {
        item["name"]: item for item in client.get("/api/conda/envs").json()
    }
    assert envs_after["BoundEnv"]["is_orphan"] is True

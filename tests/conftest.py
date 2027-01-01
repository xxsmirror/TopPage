from __future__ import annotations

import os

import pytest
import yaml
from fastapi.testclient import TestClient

from backend import db
from backend.app import app

# 测试进程内不触发启动后台同步，避免访问真实 config.yaml 与数据目录
os.environ.setdefault("TOPPAGE_DISABLE_STARTUP_SYNC", "1")


def build_test_config() -> dict:
    """测试默认配置：与仓库 config.yaml 解耦，用户改本地配置不影响 pytest。"""
    return {
        "server": {"host": "127.0.0.1", "port": 18420},
        "database": {"path": "data/toppage.db"},
        "scanner": {
            "scan_roots": [],
            "ignore_dirs": [
                ".git",
                "node_modules",
                "__pycache__",
                ".venv",
                "venv",
                "dist",
                "build",
                ".pytest_cache",
                "data",
            ],
            "index_filenames": ["README.md", "spec.md", "AGENTS.md", "HANDOFF.md"],
            "max_file_size_kb": 256,
        },
        "desktop": {
            "hotkey_toggle": "alt+q",
            "hotkey_toggle_fallback": "ctrl+alt+q",
            "window_width": 1120,
            "window_height": 740,
        },
        "launcher": {"editor_cmd": "code", "conda_exe": "conda"},
        "clipboard": {
            "enabled": True,
            "poll_interval_ms": 300,
            "max_history": 500,
            "auto_clean_url": True,
            "hotkey_clean_paste": "alt+shift+v",
        },
        "screenshot": {
            "enabled": True,
            "hotkey_capture": "alt+shift+s",
            "default_mode": "auto",
        },
        "voice": {
            "enabled": True,
            "hotkey_record": "alt+r",
            "trigger_mode": "hold",
            "max_duration_s": 60,
            "min_duration_ms": 400,
            "polish_enabled": True,
            "default_style": "clean",
            "auto_paste": True,
        },
        "knowledge": {
            "enabled": True,
            "local_roots": [],
            "allowed_exts": [".md", ".txt", ".pdf", ".docx"],
            "ignore_dirs": [".git", "node_modules", "__pycache__", ".venv", "dist", "build"],
            "max_file_size_mb": 20,
            "chunk_size": 1200,
            "reports_dir": "data/reports",
        },
        "web_search": {
            "enabled": True,
            "provider": "tavily",
            "endpoint": "",
            "api_key": "${TOPPAGE_SEARCH_KEY}",
            "proxy": "",
            "fetch_timeout_s": 3.0,
            "max_fetch_pages": 5,
            "channels": {
                "default": {
                    "label": "通用过滤",
                    "rewrite_en": False,
                    "include_domains": [],
                    "exclude_domains": ["csdn.net", "baijiahao.baidu.com", "360doc.com"],
                },
                "tech": {
                    "label": "技术排错",
                    "rewrite_en": True,
                    "include_domains": [
                        "github.com",
                        "stackoverflow.com",
                        "reddit.com",
                        "docs.python.org",
                    ],
                    "exclude_domains": [],
                },
                "deep_read": {
                    "label": "深度资料",
                    "rewrite_en": True,
                    "include_domains": [
                        "arxiv.org",
                        "en.wikipedia.org",
                        "plato.stanford.edu",
                        "ourworldindata.org",
                    ],
                    "exclude_domains": [],
                },
            },
        },
        "llm": {
            "proxy": "",
            "pools": {
                "fast_text": {
                    "strategy": "round_robin",
                    "cooldown_s": 60,
                    "strip_think_tags": True,
                    "endpoints": [
                        {
                            "name": "free-node-1",
                            "base_url": "https://api.example1.com/v1",
                            "api_key": "",
                            "model": "fast-model-a",
                            "timeout_s": 12,
                            "extra_params": {"enable_thinking": False},
                        },
                        {
                            "name": "free-node-2",
                            "base_url": "https://api.example2.com/v1",
                            "api_key": "",
                            "model": "fast-model-b",
                            "timeout_s": 12,
                            "extra_params": {"reasoning_effort": "none"},
                        },
                    ],
                },
                "vision": {
                    "strategy": "fallback",
                    "cooldown_s": 60,
                    "strip_think_tags": True,
                    "endpoints": [
                        {
                            "name": "vision-1",
                            "base_url": "https://api.example.com/v1",
                            "api_key": "",
                            "model": "vision-model",
                            "timeout_s": 30,
                            "extra_params": {},
                        }
                    ],
                },
                "stt": {
                    "strategy": "fallback",
                    "cooldown_s": 60,
                    "endpoints": [
                        {
                            "name": "stt-1",
                            "base_url": "https://api.example.com/v1",
                            "api_key": "",
                            "model": "whisper-large-v3-turbo",
                            "timeout_s": 20,
                        }
                    ],
                },
            },
        },
    }


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    from backend import config as config_module

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(build_test_config(), allow_unicode=True),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_PATH", config_path)
    return config_path


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    db_path = tmp_path / "toppage_test.db"
    monkeypatch.setattr(db, "get_database_path", lambda: db_path)
    db.init_db(db_path)
    return db_path


@pytest.fixture()
def client(isolated_db):
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client

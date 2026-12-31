from __future__ import annotations

import json

import httpx
import pytest
from PIL import Image

from backend import db, llm_client
from backend.config import load_config
from backend.plugins import clipboard as clipboard_plugin
from backend.plugins import screenshot
from backend.routers import plugins as plugins_router


@pytest.fixture(autouse=True)
def reset_screenshot_mode():
    screenshot._current_mode = None
    llm_client.reset_pool_state()
    yield
    screenshot._current_mode = None
    llm_client.reset_pool_state()


def make_vision_config(
    *,
    api_key: str = "test-key-123",
    proxy: str = "",
) -> dict:
    return {
        "llm": {
            "proxy": proxy,
            "pools": {
                "fast_text": {
                    "strategy": "fallback",
                    "cooldown_s": 60,
                    "strip_think_tags": True,
                    "endpoints": [
                        {
                            "name": "fast-1",
                            "base_url": "https://fast.test/v1",
                            "api_key": "",
                            "model": "fast-test",
                            "timeout_s": 5,
                            "extra_params": {},
                        }
                    ],
                },
                "vision": {
                    "strategy": "fallback",
                    "cooldown_s": 60,
                    "strip_think_tags": True,
                    "endpoints": [
                        {
                            "name": "vision-1",
                            "base_url": "https://vision.test/v1",
                            "api_key": api_key,
                            "model": "vision-test",
                            "timeout_s": 5,
                            "extra_params": {},
                        }
                    ],
                },
                "stt": {
                    "strategy": "fallback",
                    "cooldown_s": 60,
                    "strip_think_tags": False,
                    "endpoints": [
                        {
                            "name": "stt-1",
                            "base_url": "https://stt.test/v1",
                            "api_key": "",
                            "model": "whisper-test",
                            "timeout_s": 5,
                        }
                    ],
                },
            },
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
            "polish_enabled": True,
            "default_style": "clean",
        },
    }


def test_config_contains_slice5_sections():
    cfg = load_config()
    assert cfg["screenshot"]["enabled"] is True
    assert cfg["screenshot"]["hotkey_capture"] == "alt+shift+s"
    assert cfg["screenshot"]["default_mode"] == "auto"
    llm_cfg = cfg["llm"]
    assert "proxy" in llm_cfg
    pools = llm_cfg["pools"]
    for pool_name in ("fast_text", "vision", "stt"):
        pool = pools[pool_name]
        assert {"strategy", "cooldown_s", "endpoints"} <= set(pool)
        assert pool["strategy"] in ("round_robin", "fallback")
        assert pool["endpoints"]
        for endpoint in pool["endpoints"]:
            assert {"base_url", "api_key", "model", "timeout_s"} <= set(endpoint)
    assert pools["fast_text"]["strategy"] == "round_robin"
    assert pools["fast_text"]["strip_think_tags"] is True
    assert pools["vision"]["strip_think_tags"] is True
    assert len(pools["fast_text"]["endpoints"]) >= 2


def test_llm_client_resolves_env_and_redacts_key(monkeypatch):
    monkeypatch.setenv("TOPPAGE_TEST_VISION_KEY", "secret-key-xyz")
    cfg = make_vision_config(api_key="${TOPPAGE_TEST_VISION_KEY}")

    resolved = llm_client.get_pool_config("vision", cfg)
    assert resolved["configured_endpoints"][0]["api_key"] == "secret-key-xyz"
    assert resolved["configured"] is True

    status = llm_client.pool_status("vision", cfg)
    assert status["api_key_configured"] is True
    assert status["configured"] is True
    assert "api_key" not in status
    assert status["pool"]["strategy"] == "fallback"
    assert status["pool"]["endpoints"][0]["api_key_configured"] is True
    assert "secret-key-xyz" not in json.dumps(status)


def test_llm_client_missing_api_key_raises_readable_error(monkeypatch):
    monkeypatch.delenv("TOPPAGE_MISSING_KEY", raising=False)
    cfg = make_vision_config(api_key="${TOPPAGE_MISSING_KEY}")
    with pytest.raises(llm_client.LLMConfigError) as exc_info:
        llm_client.ensure_pool_ready("vision", cfg)
    message = str(exc_info.value)
    assert "API Key" in message
    assert "llm.pools.vision.endpoints" in message


def test_clean_output_strips_outer_code_fence():
    table = "```markdown\n| 指标 | 数值 |\n| --- | --- |\n| 延迟 | 12ms |\n```"
    expected_table = "| 指标 | 数值 |\n| --- | --- |\n| 延迟 | 12ms |"
    assert screenshot.clean_output(table, mode="auto") == expected_table
    assert screenshot.clean_output(table, mode="table") == expected_table

    plain = "```\n纯文本第一行\n纯文本第二行\n```"
    assert screenshot.clean_output(plain, mode="ocr") == "纯文本第一行\n纯文本第二行"

    code = "```python\nprint('hi')\n```"
    assert screenshot.clean_output(code, mode="auto") == code
    assert screenshot.clean_output(code, mode="ocr") == "print('hi')"

    crlf = "```markdown\r\n| A |\r\n| --- |\r\n| 1 |\r\n```"
    assert screenshot.clean_output(crlf, mode="auto") == "| A |\n| --- |\n| 1 |"


def test_process_image_request_body_per_mode_and_archive(isolated_db):
    requests_log: list[dict] = []
    written: list[str] = []
    contents: dict[str, str] = {}

    def content_for(payload: dict) -> str:
        prompt = payload["messages"][0]["content"]
        mode = next(
            key for key, value in screenshot.PROMPT_PRESETS.items() if value == prompt
        )
        contents[mode] = (
            f"| 模式 | {mode} |\n| --- | --- |\n| 结果 | 示例内容-{mode} |"
        )
        return f"```markdown\n{contents[mode]}\n```"

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        requests_log.append(
            {
                "url": str(request.url),
                "headers": dict(request.headers),
                "payload": payload,
            }
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content_for(payload)}}]},
        )

    cfg = make_vision_config()
    image = Image.new("RGB", (32, 24), "#D9531E")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        for mode in screenshot.MODES:
            result = screenshot.process_image(
                image,
                mode=mode,
                config=cfg,
                client=client,
                writer=lambda text: written.append(text) or True,
            )
            assert result["ok"] is True
            assert result["mode"] == mode
            assert result["content"] == contents[mode]
            assert result["title"].startswith("[截图]")
            assert result["note"]["source"] == "plugin"
            assert result["clipboard_written"] is True
    finally:
        client.close()

    assert len(set(screenshot.PROMPT_PRESETS.values())) == 4
    assert written == [contents[mode] for mode in screenshot.MODES]
    assert len(requests_log) == 4
    for entry, mode in zip(requests_log, screenshot.MODES):
        payload = entry["payload"]
        assert entry["url"] == "https://vision.test/v1/chat/completions"
        assert entry["headers"]["authorization"] == "Bearer test-key-123"
        assert payload["model"] == "vision-test"
        assert payload["temperature"] == 0.0
        assert payload["messages"][0] == {
            "role": "system",
            "content": screenshot.PROMPT_PRESETS[mode],
        }
        image_part = next(
            part
            for part in payload["messages"][1]["content"]
            if part.get("type") == "image_url"
        )
        assert image_part["image_url"]["url"].startswith("data:image/png;base64,")

    with db.session(isolated_db) as conn:
        notes = conn.execute("SELECT * FROM notes ORDER BY id").fetchall()
        assert len(notes) == 4
        for row, mode in zip(notes, screenshot.MODES):
            assert row["source"] == "plugin"
            assert row["title"].startswith("[截图]")
            assert row["content"] == contents[mode]
            fts_rows = conn.execute(
                "SELECT body FROM search_fts WHERE entity_type = 'note' AND entity_id = ?",
                (str(row["id"]),),
            ).fetchall()
            assert [fts["body"] for fts in fts_rows] == [contents[mode]]


def test_vision_timeout_and_http_error_are_readable():
    cfg = make_vision_config()

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_client = httpx.Client(transport=httpx.MockTransport(timeout_handler))
    try:
        with pytest.raises(llm_client.LLMRequestError) as exc_info:
            llm_client.vision_recognize(
                b"png-bytes",
                "prompt",
                config=cfg,
                client=timeout_client,
            )
    finally:
        timeout_client.close()
    assert "超时" in str(exc_info.value)
    llm_client.reset_pool_state()

    def unauthorized_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    error_client = httpx.Client(
        transport=httpx.MockTransport(unauthorized_handler)
    )
    try:
        with pytest.raises(llm_client.LLMRequestError) as exc_info:
            llm_client.vision_recognize(
                b"png-bytes",
                "prompt",
                config=cfg,
                client=error_client,
            )
    finally:
        error_client.close()
    message = str(exc_info.value)
    assert "HTTP 401" in message
    assert "test-key-123" not in message


def test_trigger_endpoint_missing_api_key_returns_graceful_400(client, monkeypatch):
    monkeypatch.setattr(
        plugins_router,
        "load_config",
        lambda: make_vision_config(api_key=""),
    )
    response = client.post(
        "/api/plugins/screenshot/trigger",
        json={"mode": "auto"},
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "API Key" in detail
    assert "llm.pools.vision.endpoints" in detail

    invalid = client.post(
        "/api/plugins/screenshot/trigger",
        json={"mode": "bogus"},
    )
    assert invalid.status_code == 422


def test_trigger_endpoint_archives_and_is_searchable(client, monkeypatch):
    cfg = make_vision_config()
    monkeypatch.setattr(plugins_router, "load_config", lambda: cfg)
    image = Image.new("RGB", (40, 30), "#1C1F23")
    monkeypatch.setattr(screenshot, "capture_region", lambda: image)

    written: list[str] = []
    monkeypatch.setattr(
        clipboard_plugin,
        "write_windows_clipboard",
        lambda text: written.append(text) or True,
    )

    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "| 指标 | 数值 |\n| --- | --- |\n| 延迟 | 12ms |"
                        }
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        llm_client,
        "_create_http_client",
        lambda timeout_s, proxy="": httpx.Client(transport=transport),
    )

    response = client.post(
        "/api/plugins/screenshot/trigger",
        json={"mode": "table"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True
    assert data["mode"] == "table"
    assert data["clipboard_written"] is True
    assert data["content"] == "| 指标 | 数值 |\n| --- | --- |\n| 延迟 | 12ms |"
    assert written == [data["content"]]
    assert len(payloads) == 1
    assert payloads[0]["messages"][0]["content"] == screenshot.PROMPT_PRESETS["table"]

    note_id = data["note"]["id"]
    assert data["note"]["source"] == "plugin"
    assert data["note"]["title"].startswith("[截图]")

    found = client.get("/api/search", params={"q": "12ms"})
    assert found.status_code == 200
    results = found.json()["results"]
    assert any(
        item["entity_type"] == "note" and item["entity_id"] == str(note_id)
        for item in results
    )

    notes = client.get("/api/notes").json()
    assert any(
        item["id"] == note_id and item["source"] == "plugin" for item in notes
    )


def test_trigger_endpoint_cancelled_returns_ok_false(client, monkeypatch):
    cfg = make_vision_config()
    monkeypatch.setattr(plugins_router, "load_config", lambda: cfg)
    monkeypatch.setattr(screenshot, "capture_region", lambda: None)

    response = client.post(
        "/api/plugins/screenshot/trigger",
        json={"mode": "ocr"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is False
    assert data["cancelled"] is True
    assert data["mode"] == "ocr"


def test_notify_external_copy_suppresses_watcher_loop(isolated_db, monkeypatch):
    state = {"text": "| 指标 | 数值 |\n| --- | --- |\n| 延迟 | 12ms |"}
    watcher = clipboard_plugin.ClipboardWatcher(
        config={"clipboard": {"auto_clean_url": True, "max_history": 50}},
        reader=lambda: state["text"],
    )
    monkeypatch.setattr(clipboard_plugin, "_watcher", watcher)

    clipboard_plugin.notify_external_copy(state["text"])
    assert watcher.poll_once() is None

    state["text"] = "新的普通剪贴板内容"
    captured = watcher.poll_once()
    assert captured is not None
    assert captured["content"] == "新的普通剪贴板内容"


def test_plugins_status_and_mode_switch(client):
    status_response = client.get("/api/plugins/status")
    assert status_response.status_code == 200
    data = status_response.json()

    shot = data["screenshot"]
    assert shot["enabled"] is True
    assert shot["hotkey_capture"] == "alt+shift+s"
    assert shot["modes"] == list(screenshot.MODES)
    assert shot["mode"] in screenshot.MODES
    assert shot["vision_configured"] is False
    assert shot["vision"]["api_key_configured"] is False
    assert "api_key" not in shot["vision"]
    assert shot["vision"]["pool"]["strategy"] == "fallback"
    assert shot["vision"]["pool"]["endpoints"]

    voice = data["voice"]
    assert voice["hotkey_record"] == "alt+r"
    assert voice["stt_configured"] is False
    assert voice["polish_configured"] is False

    switched = client.post(
        "/api/plugins/screenshot/config",
        json={"mode": "explain_zh"},
    )
    assert switched.status_code == 200
    assert switched.json() == {"ok": True, "mode": "explain_zh"}

    after = client.get("/api/plugins/status").json()
    assert after["screenshot"]["mode"] == "explain_zh"


def test_desktop_parse_screenshot_hotkey():
    from backend import desktop

    modifiers, vk = desktop.parse_hotkey("alt+shift+s")
    assert modifiers == desktop.MOD_ALT | desktop.MOD_SHIFT
    assert vk == ord("S")

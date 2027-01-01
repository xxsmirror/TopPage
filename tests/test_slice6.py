from __future__ import annotations

import io
import json
import threading
import wave

import httpx
import pytest

from backend import db, llm_client
from backend.config import load_config
from backend.plugins import voice
from backend.routers import plugins as plugins_router


@pytest.fixture(autouse=True)
def reset_voice_state():
    voice.reset_state()
    llm_client.reset_pool_state()
    yield
    voice.reset_state()
    llm_client.reset_pool_state()


def make_config(
    *,
    stt_key: str = "stt-key-123",
    fast_key: str = "fast-key-123",
    polish_enabled: bool = True,
    auto_paste: bool = True,
    default_style: str = "clean",
    min_duration_ms: int = 400,
    max_duration_s: float = 60,
) -> dict:
    return {
        "llm": {
            "proxy": "",
            "pools": {
                "fast_text": {
                    "strategy": "fallback",
                    "cooldown_s": 60,
                    "strip_think_tags": True,
                    "endpoints": [
                        {
                            "name": "fast-1",
                            "base_url": "https://fast.test/v1",
                            "api_key": fast_key,
                            "model": "fast-test",
                            "timeout_s": 12,
                            "extra_params": {"enable_thinking": False},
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
                            "api_key": "",
                            "model": "vision-test",
                            "timeout_s": 30,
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
                            "api_key": stt_key,
                            "model": "whisper-test",
                            "timeout_s": 20,
                            "extra_params": {},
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
            "max_duration_s": max_duration_s,
            "min_duration_ms": min_duration_ms,
            "polish_enabled": polish_enabled,
            "default_style": default_style,
            "auto_paste": auto_paste,
        },
    }


def pcm_for_ms(duration_ms: float) -> bytes:
    frames = int(voice.WAV_SAMPLE_RATE * duration_ms / 1000)
    return b"\x01\x00" * frames


def wav_for_ms(duration_ms: float) -> bytes:
    return voice.build_wav_bytes(pcm_for_ms(duration_ms))


class FakeStream:
    def __init__(
        self,
        chunks: list[bytes] | None = None,
        *,
        auto_chunks: bool = False,
        on_read=None,
        **kwargs,
    ) -> None:
        self.kwargs = kwargs
        self.chunks = list(chunks or [])
        self.auto_chunks = auto_chunks
        self.on_read = on_read
        self.read_count = 0
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def read(self, frames: int):
        self.read_count += 1
        if self.on_read is not None:
            self.on_read(self.read_count)
        if self.auto_chunks:
            return (b"\x01\x00" * frames, False)
        if not self.chunks:
            return (b"", False)
        return (self.chunks.pop(0), False)

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


def test_config_contains_slice6_voice_section():
    cfg = make_config()
    voice_cfg = cfg["voice"]
    assert voice_cfg["enabled"] is True
    assert voice_cfg["hotkey_record"] == "alt+r"
    assert voice_cfg["trigger_mode"] == "hold"
    assert voice_cfg["max_duration_s"] == 60
    assert voice_cfg["min_duration_ms"] == 400
    assert voice_cfg["polish_enabled"] is True
    assert voice_cfg["default_style"] == "clean"
    assert voice_cfg["auto_paste"] is True


def test_build_wav_bytes_is_16khz_mono_16bit():
    wav_bytes = wav_for_ms(1000)
    assert wav_bytes[:4] == b"RIFF"
    assert wav_bytes[8:12] == b"WAVE"
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 16000
    assert voice.wav_duration_ms(wav_bytes) == pytest.approx(1000.0, abs=0.1)


def test_short_recording_below_min_duration_is_discarded(isolated_db):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"text": "不应被调用"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(voice.VoiceTooShort) as exc_info:
            voice.process_audio(
                wav_for_ms(300),
                config=make_config(min_duration_ms=400),
                stt_client=client,
                polish_client=client,
                writer=lambda text: True,
                paste=lambda: None,
                paste_delay_s=0,
            )
    finally:
        client.close()

    assert "300ms" in str(exc_info.value)
    assert "400ms" in str(exc_info.value)
    assert calls == []
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM notes").fetchone()["n"] == 0


def test_transcribe_audio_sends_multipart_request():
    wav_bytes = wav_for_ms(500)
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(request.url),
                "method": request.method,
                "headers": dict(request.headers),
                "content": request.content,
            }
        )
        return httpx.Response(200, json={"text": "hello world"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        text = llm_client.transcribe_audio(
            wav_bytes,
            config=make_config(),
            client=client,
        )
    finally:
        client.close()

    assert text == "hello world"
    assert len(captured) == 1
    entry = captured[0]
    assert entry["url"] == "https://stt.test/v1/audio/transcriptions"
    assert entry["method"] == "POST"
    assert entry["headers"]["authorization"] == "Bearer stt-key-123"
    assert entry["headers"]["content-type"].startswith("multipart/form-data")
    body = entry["content"]
    assert b'name="model"' in body
    assert b"whisper-test" in body
    assert b'name="file"' in body
    assert b'filename="audio.wav"' in body
    assert b"RIFF" in body


def test_transcribe_audio_missing_text_raises_readable_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": "no-text-field"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(llm_client.LLMRequestError) as exc_info:
            llm_client.transcribe_audio(
                wav_for_ms(500),
                config=make_config(),
                client=client,
            )
    finally:
        client.close()
    assert "响应缺少转录文本" in str(exc_info.value)


def test_process_audio_polishes_archives_and_pastes(isolated_db, client):
    raw_transcript = "嗯 那个 今天 我们 测试 语音 输入"
    polished = "今天，我们测试语音输入。"
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(
            {
                "url": str(request.url),
                "headers": dict(request.headers),
                "content": request.content,
            }
        )
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": raw_transcript})
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": polished}}]},
            )
        return httpx.Response(404, json={"error": "not found"})

    written: list[str] = []
    pasted: list[int] = []
    cfg = make_config()
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = voice.process_audio(
            wav_for_ms(1000),
            style="clean",
            config=cfg,
            stt_client=http_client,
            polish_client=http_client,
            writer=lambda text: written.append(text) or True,
            paste=lambda: pasted.append(1),
            paste_delay_s=0,
        )
    finally:
        http_client.close()

    assert result["ok"] is True
    assert result["style"] == "clean"
    assert result["text"] == polished
    assert result["raw_text"] == raw_transcript
    assert result["polished"] is True
    assert result["fallback_reason"] is None
    assert result["clipboard_written"] is True
    assert result["pasted"] is True
    assert result["title"].startswith("[语音]")
    assert result["note"]["source"] == "plugin"
    assert written == [polished]
    assert pasted == [1]

    assert len(requests) == 2
    stt_request, polish_request = requests
    assert stt_request["url"] == "https://stt.test/v1/audio/transcriptions"
    assert stt_request["headers"]["authorization"] == "Bearer stt-key-123"
    assert b"whisper-test" in stt_request["content"]

    assert polish_request["url"] == "https://fast.test/v1/chat/completions"
    assert polish_request["headers"]["authorization"] == "Bearer fast-key-123"
    payload = json.loads(polish_request["content"].decode("utf-8"))
    assert payload["model"] == "fast-test"
    assert payload["temperature"] == 0.0
    assert payload["enable_thinking"] is False
    assert payload["messages"] == [
        {"role": "system", "content": voice.POLISH_PROMPTS["clean"]},
        {"role": "user", "content": raw_transcript},
    ]

    with db.session() as conn:
        rows = conn.execute("SELECT * FROM notes ORDER BY id").fetchall()
        assert len(rows) == 1
        note = rows[0]
        assert note["source"] == "plugin"
        assert note["title"].startswith("[语音]")
        assert note["content"] == polished
        fts_rows = conn.execute(
            "SELECT body FROM search_fts WHERE entity_type = 'note' AND entity_id = ?",
            (str(note["id"]),),
        ).fetchall()
        assert [fts["body"] for fts in fts_rows] == [polished]

    found = client.get("/api/search", params={"q": "语音输入"})
    assert found.status_code == 200
    assert any(
        item["entity_type"] == "note" and item["entity_id"] == str(note["id"])
        for item in found.json()["results"]
    )


@pytest.mark.parametrize("style", voice.STYLES)
def test_process_audio_uses_prompt_for_each_style(style):
    chat_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": "原始转录"})
        chat_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": f"洗稿-{style}"}}]},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = voice.process_audio(
            wav_for_ms(600),
            style=style,
            config=make_config(),
            stt_client=client,
            polish_client=client,
            writer=lambda text: True,
            paste=lambda: None,
            paste_delay_s=0,
        )
    finally:
        client.close()

    assert result["text"] == f"洗稿-{style}"
    assert result["style"] == style
    assert result["polished"] is True
    assert len(chat_payloads) == 1
    assert chat_payloads[0]["messages"][0]["content"] == voice.POLISH_PROMPTS[style]


def test_polish_timeout_degrades_to_raw_transcript(isolated_db):
    raw_transcript = "嗯 原始 转录 文本"
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": raw_transcript})
        raise httpx.ReadTimeout("timed out", request=request)

    written: list[str] = []
    pasted: list[int] = []
    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = voice.process_audio(
            wav_for_ms(800),
            style="clean",
            config=make_config(polish_enabled=True),
            stt_client=client,
            polish_client=client,
            writer=lambda text: written.append(text) or True,
            paste=lambda: pasted.append(1),
            paste_delay_s=0,
        )
    finally:
        client.close()

    assert result["ok"] is True
    assert result["polished"] is False
    assert result["text"] == raw_transcript
    assert result["raw_text"] == raw_transcript
    assert result["fallback_reason"] is not None
    assert "超时" in result["fallback_reason"]
    assert written == [raw_transcript]
    assert pasted == [1]
    assert urls == [
        "https://stt.test/v1/audio/transcriptions",
        "https://fast.test/v1/chat/completions",
    ]
    with db.session() as conn:
        note = conn.execute("SELECT * FROM notes").fetchone()
        assert note["content"] == raw_transcript
        assert note["title"].startswith("[语音]")


def test_polish_disabled_skips_fast_text_request(isolated_db):
    raw_transcript = "嗯 原始 转录"
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": raw_transcript})
        raise AssertionError("polish_enabled 关闭时不应请求 fast_text")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = voice.process_audio(
            wav_for_ms(800),
            style="bullet",
            config=make_config(polish_enabled=False),
            stt_client=client,
            polish_client=client,
            writer=lambda text: True,
            paste=lambda: None,
            paste_delay_s=0,
        )
    finally:
        client.close()

    assert result["polished"] is False
    assert result["fallback_reason"] is None
    assert result["text"] == raw_transcript
    assert urls == ["https://stt.test/v1/audio/transcriptions"]
    with db.session() as conn:
        assert conn.execute("SELECT content FROM notes").fetchone()["content"] == raw_transcript


def test_missing_fast_text_key_degrades_to_raw_transcript(isolated_db):
    raw_transcript = "原始 转录"
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, json={"text": raw_transcript})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = voice.process_audio(
            wav_for_ms(600),
            style="clean",
            config=make_config(fast_key="", polish_enabled=True),
            stt_client=client,
            polish_client=client,
            writer=lambda text: True,
            paste=lambda: None,
            paste_delay_s=0,
        )
    finally:
        client.close()

    assert result["polished"] is False
    assert result["text"] == raw_transcript
    assert result["fallback_reason"] is not None
    assert "API Key" in result["fallback_reason"]
    assert urls == ["https://stt.test/v1/audio/transcriptions"]


def test_missing_stt_key_raises_readable_error(isolated_db):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("未配置 API Key 时不应发起请求")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(llm_client.LLMConfigError) as exc_info:
            voice.process_audio(
                wav_for_ms(600),
                config=make_config(stt_key=""),
                stt_client=client,
                polish_client=client,
                writer=lambda text: True,
                paste=lambda: None,
                paste_delay_s=0,
            )
    finally:
        client.close()

    message = str(exc_info.value)
    assert "API Key" in message
    assert "llm.pools.stt.endpoints" in message
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM notes").fetchone()["n"] == 0


def test_record_audio_hold_mode_stops_when_key_released():
    chunks = [b"\x01\x00" * 480 for _ in range(3)]
    created: list[FakeStream] = []

    def factory(**kwargs):
        stream = FakeStream(chunks=chunks, **kwargs)
        created.append(stream)
        return stream

    key_states = iter([True, True, True, False])
    wav_bytes = voice.record_audio(
        config=make_config(),
        key_pressed=lambda: next(key_states, False),
        stream_factory=factory,
    )

    assert len(created) == 1
    stream = created[0]
    assert stream.kwargs == {
        "samplerate": 16000,
        "channels": 1,
        "dtype": "int16",
        "blocksize": 480,
    }
    assert stream.started is True
    assert stream.stopped is True
    assert stream.closed is True
    assert stream.read_count == 3
    assert voice.wav_duration_ms(wav_bytes) == pytest.approx(90.0, abs=0.1)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getframerate() == 16000
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2


def test_record_audio_toggle_mode_stops_on_event():
    stop_event = threading.Event()
    created: list[FakeStream] = []

    def on_read(count: int) -> None:
        if count >= 2:
            stop_event.set()

    def factory(**kwargs):
        stream = FakeStream(auto_chunks=True, on_read=on_read, **kwargs)
        created.append(stream)
        return stream

    wav_bytes = voice.record_audio(
        config=make_config(),
        stop_event=stop_event,
        stream_factory=factory,
    )

    stream = created[0]
    assert stream.read_count == 2
    assert voice.wav_duration_ms(wav_bytes) == pytest.approx(60.0, abs=0.1)


def test_record_audio_respects_max_duration_protection():
    state = {"t": 0.0}
    created: list[FakeStream] = []

    def factory(**kwargs):
        def on_read(_count: int) -> None:
            state["t"] += 0.03

        stream = FakeStream(auto_chunks=True, on_read=on_read, **kwargs)
        created.append(stream)
        return stream

    wav_bytes = voice.record_audio(
        config=make_config(max_duration_s=0.05),
        key_pressed=lambda: True,
        stream_factory=factory,
        clock=lambda: state["t"],
        poll_interval_s=0.03,
    )

    stream = created[0]
    assert stream.read_count == 2
    assert stream.stopped is True
    assert stream.closed is True
    assert voice.wav_duration_ms(wav_bytes) == pytest.approx(60.0, abs=0.1)


def test_voice_config_endpoint_switches_style_and_polish(client):
    switched = client.post(
        "/api/plugins/voice/config",
        json={"style": "bullet"},
    )
    assert switched.status_code == 200
    assert switched.json() == {
        "ok": True,
        "style": "bullet",
        "polish_enabled": True,
    }

    toggled = client.post(
        "/api/plugins/voice/config",
        json={"polish_enabled": False},
    )
    assert toggled.status_code == 200
    assert toggled.json() == {
        "ok": True,
        "style": "bullet",
        "polish_enabled": False,
    }

    status = client.get("/api/plugins/status").json()["voice"]
    assert status["style"] == "bullet"
    assert status["default_style"] == "clean"
    assert status["polish_enabled"] is False
    assert status["styles"] == list(voice.STYLES)
    assert status["style_labels"] == voice.STYLE_LABELS
    assert status["hotkey_record"] == "alt+r"
    assert status["trigger_mode"] == "hold"
    assert status["max_duration_s"] == 60
    assert status["min_duration_ms"] == 400
    assert status["auto_paste"] is True
    assert status["stt_configured"] is False
    assert status["polish_configured"] is False

    invalid = client.post(
        "/api/plugins/voice/config",
        json={"style": "bogus"},
    )
    assert invalid.status_code == 422


def test_status_exposes_voice_readiness_without_leaking_keys(client, monkeypatch):
    cfg = make_config()
    monkeypatch.setattr(plugins_router, "load_config", lambda: cfg)
    response = client.get("/api/plugins/status")
    assert response.status_code == 200
    voice_status = response.json()["voice"]
    assert voice_status["stt_configured"] is True
    assert voice_status["polish_configured"] is True
    assert voice_status["style"] == "clean"
    text = response.text
    assert "stt-key-123" not in text
    assert "fast-key-123" not in text


def test_desktop_reads_voice_hotkey_config(monkeypatch):
    from backend import desktop

    monkeypatch.setattr(desktop, "load_config", lambda: make_config())
    modifiers, vk = desktop.parse_hotkey("alt+r")
    assert modifiers == desktop.MOD_ALT
    assert vk == ord("R")

    shell = desktop.DesktopShell()
    assert shell.voice_enabled is True
    assert shell.hotkey_record == "alt+r"
    assert shell.voice_trigger_mode == "hold"


def test_tray_radio_action_is_accepted_by_pystray():
    import pystray

    from backend import desktop

    calls: list[str] = []
    item = pystray.MenuItem(
        "测试项",
        desktop._make_radio_action(calls.append, "clean"),
        checked=lambda item: True,
        radio=True,
    )
    item(None)
    assert calls == ["clean"]
    assert item.checked is True


def test_close_only_hides_when_tray_is_ready(monkeypatch):
    from backend import desktop

    monkeypatch.setattr(desktop, "load_config", lambda: make_config())
    shell = desktop.DesktopShell()
    assert shell._tray_ready is False
    # 托盘未就绪时允许关闭，避免窗口隐藏后无法找回
    assert shell._on_main_closing() is True

    shell._tray_ready = True
    assert shell._on_main_closing() is False

    shell._quitting = True
    assert shell._on_main_closing() is True

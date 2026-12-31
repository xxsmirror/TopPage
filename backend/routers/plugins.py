from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import llm_client
from ..config import load_config
from ..plugins import screenshot, voice

router = APIRouter(prefix="/api/plugins", tags=["plugins"])

ScreenshotMode = Literal["auto", "ocr", "table", "explain_zh"]
VoiceStyle = Literal["clean", "en", "bullet"]


class ScreenshotTriggerRequest(BaseModel):
    mode: ScreenshotMode | None = None


class ScreenshotConfigRequest(BaseModel):
    mode: ScreenshotMode


class VoiceConfigRequest(BaseModel):
    style: VoiceStyle | None = None
    polish_enabled: bool | None = None


@router.post("/screenshot/trigger")
def trigger_screenshot(payload: ScreenshotTriggerRequest | None = None):
    config = load_config()
    requested_mode = payload.mode if payload is not None else None
    try:
        return screenshot.capture_and_recognize(mode=requested_mode, config=config)
    except screenshot.CaptureCancelled as exc:
        return {
            "ok": False,
            "cancelled": True,
            "mode": screenshot.get_current_mode(config),
            "error": str(exc),
        }
    except llm_client.LLMConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except screenshot.ScreenshotError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except llm_client.LLMRequestError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/screenshot/config")
def configure_screenshot(payload: ScreenshotConfigRequest):
    config = load_config()
    try:
        mode = screenshot.set_current_mode(payload.mode, config)
    except screenshot.ScreenshotError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "mode": mode}


@router.post("/voice/config")
def configure_voice(payload: VoiceConfigRequest):
    config = load_config()
    try:
        if payload.style is not None:
            voice.set_current_style(payload.style, config)
        if payload.polish_enabled is not None:
            voice.set_polish_enabled(payload.polish_enabled)
    except voice.VoiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "style": voice.get_current_style(config),
        "polish_enabled": voice.get_polish_enabled(config),
    }


@router.get("/status")
def plugins_status():
    config = load_config()
    screenshot_cfg = config.get("screenshot", {}) or {}
    vision_status = llm_client.pool_status("vision", config)
    stt_status = llm_client.pool_status("stt", config)
    fast_text_status = llm_client.pool_status("fast_text", config)
    voice_status = voice.get_status(config)
    voice_status.update(
        {
            "stt_configured": stt_status["configured"],
            "polish_configured": fast_text_status["configured"],
        }
    )
    return {
        "screenshot": {
            "enabled": bool(screenshot_cfg.get("enabled", True)),
            "mode": screenshot.get_current_mode(config),
            "default_mode": str(
                screenshot_cfg.get("default_mode", screenshot.DEFAULT_MODE)
            ),
            "hotkey_capture": str(
                screenshot_cfg.get("hotkey_capture", "alt+shift+s")
            ),
            "modes": list(screenshot.MODES),
            "mode_labels": dict(screenshot.MODE_LABELS),
            "vision_configured": vision_status["configured"],
            "vision": vision_status,
        },
        "voice": voice_status,
    }

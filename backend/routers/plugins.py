from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import llm_client
from ..config import load_config
from ..plugins import screenshot

router = APIRouter(prefix="/api/plugins", tags=["plugins"])

ScreenshotMode = Literal["auto", "ocr", "table", "explain_zh"]


class ScreenshotTriggerRequest(BaseModel):
    mode: ScreenshotMode | None = None


class ScreenshotConfigRequest(BaseModel):
    mode: ScreenshotMode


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


@router.get("/status")
def plugins_status():
    config = load_config()
    screenshot_cfg = config.get("screenshot", {}) or {}
    voice_cfg = config.get("voice", {}) or {}
    vision_status = llm_client.pool_status("vision", config)
    stt_status = llm_client.pool_status("stt", config)
    fast_text_status = llm_client.pool_status("fast_text", config)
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
        "voice": {
            "enabled": bool(voice_cfg.get("enabled", True)),
            "hotkey_record": str(voice_cfg.get("hotkey_record", "alt+r")),
            "trigger_mode": str(voice_cfg.get("trigger_mode", "hold")),
            "polish_enabled": bool(voice_cfg.get("polish_enabled", True)),
            "default_style": str(voice_cfg.get("default_style", "clean")),
            "stt_configured": stt_status["configured"],
            "polish_configured": fast_text_status["configured"],
        },
    }

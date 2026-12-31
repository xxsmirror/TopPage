from __future__ import annotations

import ctypes
import io
import logging
import os
import threading
import time
import wave
from ctypes import wintypes
from typing import Any, Callable

from .. import db, llm_client
from ..config import load_config
from ..utils import now_iso, serialize_note
from . import clipboard as clipboard_plugin

logger = logging.getLogger("toppage.voice")

STYLES = ("clean", "en", "bullet")
DEFAULT_STYLE = "clean"
TITLE_PREFIX = "[语音]"

STYLE_LABELS = {
    "clean": "去口水词",
    "en": "地道英文",
    "bullet": "要点整理",
}

POLISH_PROMPTS: dict[str, str] = {
    "clean": (
        "你是语音转写洗稿助手。请把用户口述的原始转录文本整理为干净、通顺、带标点的成品："
        "删除“嗯、啊、呃、那个、就是说”等口水词、口头禅与无意义重复，修正口语语病，"
        "保留原意和关键信息，不要扩写、不要总结、不要添加任何解释、前缀或引号，"
        "直接输出成品文本。"
    ),
    "en": (
        "你是语音转写洗稿与翻译助手。请先把用户口述的原始转录文本去除口水词与重复，"
        "再翻译为地道、自然的英文，保留原意与关键信息。"
        "不要添加解释、引号或任何前缀，直接输出英文成品。"
    ),
    "bullet": (
        "你是语音转写洗稿助手。请把用户口述的原始转录文本去除口水词与重复，"
        "提炼并整理为清晰的要点列表，每行以“- ”开头，保留关键信息。"
        "不要添加解释或前缀，直接输出要点列表。"
    ),
}

WAV_SAMPLE_RATE = 16000
WAV_CHANNELS = 1
WAV_SAMPWIDTH = 2
DEFAULT_POLL_INTERVAL_S = 0.03
DEFAULT_MAX_DURATION_S = 60.0
DEFAULT_MIN_DURATION_MS = 400.0
DEFAULT_PASTE_DELAY_S = 0.05

VK_CONTROL = 0x11
VK_V = 0x56
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_KEYDOWN = 0x0000


class VoiceError(Exception):
    """语音录制、转录或输出过程中的可读错误。"""


class VoiceTooShort(VoiceError):
    """录音时长低于 min_duration_ms，视为误触丢弃。"""


_style_lock = threading.Lock()
_current_style: str | None = None
_polish_override: bool | None = None


def _voice_cfg(config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = config if config is not None else load_config()
    return cfg.get("voice", {}) or {}


def reset_state() -> None:
    """清空运行期覆盖的洗稿风格与洗稿开关（测试或配置热重载时使用）。"""
    global _current_style, _polish_override
    with _style_lock:
        _current_style = None
        _polish_override = None


def normalize_style(style: str | None, config: dict[str, Any] | None = None) -> str:
    if style is None or not str(style).strip():
        raw = str(_voice_cfg(config).get("default_style", DEFAULT_STYLE)).strip().lower()
        return raw if raw in STYLES else DEFAULT_STYLE
    value = str(style).strip().lower()
    if value not in STYLES:
        raise VoiceError(f"不支持的语音洗稿风格: {style}（可选：{' / '.join(STYLES)}）")
    return value


def get_current_style(config: dict[str, Any] | None = None) -> str:
    with _style_lock:
        if _current_style in STYLES:
            return str(_current_style)
    return normalize_style(None, config)


def set_current_style(style: str, config: dict[str, Any] | None = None) -> str:
    value = normalize_style(style, config)
    global _current_style
    with _style_lock:
        _current_style = value
    return value


def get_polish_enabled(config: dict[str, Any] | None = None) -> bool:
    with _style_lock:
        if _polish_override is not None:
            return bool(_polish_override)
    return bool(_voice_cfg(config).get("polish_enabled", True))


def set_polish_enabled(enabled: bool) -> bool:
    global _polish_override
    with _style_lock:
        _polish_override = bool(enabled)
    return bool(_polish_override)


def normalize_trigger_mode(config: dict[str, Any] | None = None) -> str:
    raw = str(_voice_cfg(config).get("trigger_mode", "hold")).strip().lower()
    return raw if raw in ("hold", "toggle") else "hold"


def get_status(config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = config if config is not None else load_config()
    voice_cfg = _voice_cfg(cfg)
    return {
        "enabled": bool(voice_cfg.get("enabled", True)),
        "hotkey_record": str(voice_cfg.get("hotkey_record", "alt+r")),
        "trigger_mode": normalize_trigger_mode(cfg),
        "max_duration_s": float(
            voice_cfg.get("max_duration_s", DEFAULT_MAX_DURATION_S)
        ),
        "min_duration_ms": float(
            voice_cfg.get("min_duration_ms", DEFAULT_MIN_DURATION_MS)
        ),
        "polish_enabled": get_polish_enabled(cfg),
        "default_style": normalize_style(None, cfg),
        "style": get_current_style(cfg),
        "styles": list(STYLES),
        "style_labels": dict(STYLE_LABELS),
        "auto_paste": bool(voice_cfg.get("auto_paste", True)),
    }


# ------------------------------------------------------------------ WAV 编码
def build_wav_bytes(
    pcm: bytes,
    *,
    sample_rate: int = WAV_SAMPLE_RATE,
    channels: int = WAV_CHANNELS,
    sampwidth: int = WAV_SAMPWIDTH,
) -> bytes:
    """把 16-bit PCM 帧在内存中封装为 WAV，不产生任何磁盘文件。"""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buffer.getvalue()


def pcm_duration_ms(
    pcm: bytes,
    *,
    sample_rate: int = WAV_SAMPLE_RATE,
    channels: int = WAV_CHANNELS,
    sampwidth: int = WAV_SAMPWIDTH,
) -> float:
    if not pcm:
        return 0.0
    bytes_per_second = sample_rate * channels * sampwidth
    if bytes_per_second <= 0:
        return 0.0
    return len(pcm) / bytes_per_second * 1000.0


def wav_duration_ms(wav_bytes: bytes) -> float:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate() or WAV_SAMPLE_RATE
        return frames / rate * 1000.0


# ------------------------------------------------------------------ 录音
def is_key_down(vk: int) -> bool:
    """轮询 Windows 原生按键状态，避免安装高权限全局键盘钩子。"""
    if os.name != "nt" or not vk:
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(int(vk)) & 0x8000)
    except Exception:
        logger.debug("读取按键状态失败", exc_info=True)
        return False


def _default_stream_factory(**kwargs: Any) -> Any:
    import sounddevice as sd

    return sd.RawInputStream(**kwargs)


def record_audio(
    *,
    config: dict[str, Any] | None = None,
    stop_event: threading.Event | None = None,
    key_pressed: Callable[[], bool] | None = None,
    stream_factory: Callable[..., Any] | None = None,
    clock: Callable[[], float] = time.monotonic,
    poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
) -> bytes:
    """录制 16kHz 单声道 16-bit WAV；hold 模式靠 key_pressed 轮询松开即停。"""
    cfg = config if config is not None else load_config()
    voice_cfg = _voice_cfg(cfg)
    try:
        max_duration_s = float(
            voice_cfg.get("max_duration_s", DEFAULT_MAX_DURATION_S)
        )
    except (TypeError, ValueError):
        max_duration_s = DEFAULT_MAX_DURATION_S
    if max_duration_s <= 0:
        max_duration_s = DEFAULT_MAX_DURATION_S

    interval = max(0.01, float(poll_interval_s))
    block_frames = max(1, int(WAV_SAMPLE_RATE * interval))
    factory = stream_factory or _default_stream_factory
    try:
        stream = factory(
            samplerate=WAV_SAMPLE_RATE,
            channels=WAV_CHANNELS,
            dtype="int16",
            blocksize=block_frames,
        )
    except Exception as exc:
        raise VoiceError(f"无法打开麦克风：{exc}") from exc

    pcm = bytearray()
    started = clock()
    try:
        stream.start()
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            if key_pressed is not None and not key_pressed():
                break
            if clock() - started >= max_duration_s:
                break
            try:
                data, _overflowed = stream.read(block_frames)
            except Exception as exc:
                raise VoiceError(f"录音读取失败：{exc}") from exc
            if not data:
                break
            pcm.extend(bytes(data))
    finally:
        try:
            stream.stop()
        except Exception:
            logger.debug("停止录音流失败", exc_info=True)
        try:
            stream.close()
        except Exception:
            logger.debug("关闭录音流失败", exc_info=True)

    return build_wav_bytes(bytes(pcm))


# ------------------------------------------------------------------ 自动粘贴
class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUTUNION),
    ]


def send_paste_sendinput() -> None:
    """通过 Windows SendInput 模拟 Ctrl+V，向当前光标处粘贴剪贴板文本。"""
    if os.name != "nt":
        return
    try:
        user32 = ctypes.windll.user32
        user32.SendInput.argtypes = [
            wintypes.UINT,
            ctypes.POINTER(_INPUT),
            ctypes.c_int,
        ]
        user32.SendInput.restype = wintypes.UINT
        inputs = (_INPUT * 4)()
        sequence = (
            (VK_CONTROL, KEYEVENTF_KEYDOWN),
            (VK_V, KEYEVENTF_KEYDOWN),
            (VK_V, KEYEVENTF_KEYUP),
            (VK_CONTROL, KEYEVENTF_KEYUP),
        )
        for index, (vk, flags) in enumerate(sequence):
            inputs[index].type = INPUT_KEYBOARD
            inputs[index].union.ki = _KEYBDINPUT(vk, 0, flags, 0, 0)
        sent = user32.SendInput(4, inputs, ctypes.sizeof(_INPUT))
        if not sent:
            clipboard_plugin.simulate_paste()
    except Exception:
        logger.debug("SendInput 自动粘贴失败，回退 keybd_event", exc_info=True)
        try:
            clipboard_plugin.simulate_paste()
        except Exception:
            logger.debug("回退 keybd_event 粘贴失败", exc_info=True)


# ------------------------------------------------------------------ 入库与主流程
def make_note_title(content: str) -> str:
    first_line = ""
    for line in content.splitlines():
        compact = " ".join(line.split())
        if compact:
            first_line = compact
            break
    suffix = first_line[:60] or "语音转录"
    return f"{TITLE_PREFIX} {suffix}"


def save_note(conn: Any, content: str) -> dict[str, Any]:
    title = make_note_title(content)
    now = now_iso()
    with db.transaction(conn):
        cursor = conn.execute(
            """
            INSERT INTO notes (
                project_id, title, content, is_pinned, source, created_at, updated_at
            )
            VALUES (NULL, ?, ?, 0, 'plugin', ?, ?)
            """,
            (title, content, now, now),
        )
        note_id = int(cursor.lastrowid)
        db.upsert_fts(conn, "note", note_id, title, content)
        row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    return serialize_note(row)


def _notify(
    callback: Callable[[str, str], None] | None,
    stage: str,
    message: str,
) -> None:
    if callback is None:
        return
    try:
        callback(stage, message)
    except Exception:
        logger.debug("语音状态回调执行失败", exc_info=True)


def process_audio(
    wav_bytes: bytes,
    *,
    style: str | None = None,
    config: dict[str, Any] | None = None,
    stt_client: Any = None,
    polish_client: Any = None,
    writer: Callable[[str], Any] | None = None,
    paste: Callable[[], Any] | None = None,
    paste_delay_s: float = DEFAULT_PASTE_DELAY_S,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """转录 WAV → 洗稿（可降级）→ 写剪贴板/自动粘贴 → 归档 notes 与 search_fts。"""
    cfg = config if config is not None else load_config()
    voice_cfg = _voice_cfg(cfg)
    resolved_style = normalize_style(style, cfg)

    try:
        audio_ms = wav_duration_ms(wav_bytes)
    except Exception as exc:
        raise VoiceError("无效的 WAV 音频数据") from exc

    try:
        min_duration_ms = float(
            voice_cfg.get("min_duration_ms", DEFAULT_MIN_DURATION_MS)
        )
    except (TypeError, ValueError):
        min_duration_ms = DEFAULT_MIN_DURATION_MS
    if audio_ms < min_duration_ms:
        raise VoiceTooShort(
            f"录音时长 {audio_ms:.0f}ms 低于 {min_duration_ms:.0f}ms，已视为误触丢弃"
        )

    started = time.perf_counter()
    raw = llm_client.transcribe_audio(
        wav_bytes,
        config=cfg,
        client=stt_client,
    )
    transcript = clipboard_plugin.clean_text(raw)
    if not transcript:
        raise VoiceError("语音转录结果为空")

    final_text = transcript
    polished = False
    fallback_reason: str | None = None
    if get_polish_enabled(cfg):
        try:
            candidate = llm_client.polish_text(
                transcript,
                POLISH_PROMPTS[resolved_style],
                config=cfg,
                client=polish_client,
            )
            candidate = clipboard_plugin.clean_text(candidate)
            if candidate:
                final_text = candidate
                polished = True
            else:
                fallback_reason = "洗稿返回空结果，已降级输出原始转录"
        except llm_client.LLMError as exc:
            fallback_reason = str(exc)
            logger.warning("语音洗稿失败，降级输出原始转录: %s", exc)

    with db.session() as conn:
        note = save_note(conn, final_text)

    clipboard_written = False
    try:
        write_fn = writer or clipboard_plugin.write_windows_clipboard
        write_result = write_fn(final_text)
        clipboard_written = True if write_result is None else bool(write_result)
    except Exception:
        logger.exception("写入系统剪贴板失败")
    if clipboard_written:
        clipboard_plugin.notify_external_copy(final_text)

    pasted = False
    if bool(voice_cfg.get("auto_paste", True)) and clipboard_written:
        if paste_delay_s and paste_delay_s > 0:
            sleep(paste_delay_s)
        try:
            (paste or send_paste_sendinput)()
            pasted = True
        except Exception:
            logger.exception("自动粘贴失败")

    duration_ms = int((time.perf_counter() - started) * 1000)
    return {
        "ok": True,
        "style": resolved_style,
        "text": final_text,
        "raw_text": transcript,
        "polished": polished,
        "fallback_reason": fallback_reason,
        "title": note["title"],
        "note": note,
        "clipboard_written": clipboard_written,
        "pasted": pasted,
        "audio_ms": round(audio_ms, 1),
        "duration_ms": duration_ms,
    }


def record_and_process(
    *,
    config: dict[str, Any] | None = None,
    stop_event: threading.Event | None = None,
    key_pressed: Callable[[], bool] | None = None,
    stream_factory: Callable[..., Any] | None = None,
    on_status: Callable[[str, str], None] | None = None,
    **process_kwargs: Any,
) -> dict[str, Any]:
    cfg = config if config is not None else load_config()
    # 先校验 STT 能力池配置，避免用户说完一大段才提示缺少 API Key
    llm_client.ensure_pool_ready("stt", cfg)
    _notify(on_status, "recording", "正在录音…")
    wav_bytes = record_audio(
        config=cfg,
        stop_event=stop_event,
        key_pressed=key_pressed,
        stream_factory=stream_factory,
    )
    _notify(on_status, "transcribing", "正在转录并洗稿…")
    result = process_audio(wav_bytes, config=cfg, **process_kwargs)
    _notify(
        on_status,
        "done",
        "语音已自动上屏并归档" if result["pasted"] else "语音已处理并归档",
    )
    return result

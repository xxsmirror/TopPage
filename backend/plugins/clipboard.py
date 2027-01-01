from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import re
import threading
import time
from ctypes import wintypes
from typing import Any, Callable
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from .. import db
from ..config import load_config
from ..utils import now_iso

logger = logging.getLogger("toppage.clipboard")

CONTENT_TYPES = ("text", "url", "json")
MAX_CONTENT_BYTES = 50 * 1024

TRACKING_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "gbraid",
        "wbraid",
        "msclkid",
        "yclid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "spm",
        "scm",
        "_hsenc",
        "_hsmi",
        "mkt_tok",
        "vero_id",
        "ref_src",
        "ref_url",
    }
)

URL_RE = re.compile(r"^(?:https?|ftp)://\S+$", re.IGNORECASE)
MULTI_BLANK_RE = re.compile(r"\n{3,}")
TRAILING_URL_PUNCT = "。，；：！？、"

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56
KEYEVENTF_KEYUP = 0x0002


def classify_content(text: str | None) -> str:
    value = (text or "").strip()
    if not value:
        return "text"
    if URL_RE.match(value):
        return "url"
    if value[0] in "{[":
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return "text"
        if isinstance(parsed, (dict, list)):
            return "json"
    return "text"


def clean_url(url: str, *, strip_tracking: bool = True) -> str:
    value = (url or "").strip().rstrip(TRAILING_URL_PUNCT)
    if not strip_tracking:
        return value
    try:
        parts = urlsplit(value)
    except ValueError:
        return value
    if not parts.scheme or not parts.netloc:
        return value
    kept: list[str] = []
    for segment in parts.query.split("&"):
        if not segment:
            continue
        raw_key = segment.split("=", 1)[0]
        key = unquote_plus(raw_key).lower()
        if key.startswith("utm_") or key in TRACKING_PARAMS:
            continue
        kept.append(segment)
    query = "&".join(kept)
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, query, parts.fragment))


def clean_json(text: str) -> str:
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return clean_text(text)
    return json.dumps(parsed, ensure_ascii=False, indent=2)


def clean_text(text: str) -> str:
    value = (text or "").lstrip("\ufeff")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = "\n".join(line.rstrip() for line in value.split("\n"))
    value = MULTI_BLANK_RE.sub("\n\n", value)
    return value.strip()


def clean_content(
    text: str,
    *,
    content_type: str | None = None,
    auto_clean_url: bool = True,
) -> str:
    raw = text or ""
    ctype = content_type if content_type in CONTENT_TYPES else classify_content(raw)
    if ctype == "url":
        return clean_url(raw, strip_tracking=auto_clean_url)
    if ctype == "json":
        return clean_json(raw)
    return clean_text(raw)


def compute_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def make_title(content: str, content_type: str) -> str:
    if content_type == "text":
        for line in content.splitlines():
            compact = " ".join(line.split())
            if compact:
                return compact[:120]
        return "TEXT"
    compact = " ".join(content.split())
    return compact[:120] or content_type.upper()


def serialize_entry(row: Any) -> dict[str, Any]:
    data = dict(row)
    data["cleaned"] = bool(data.get("cleaned"))
    return data


def ingest_content(
    conn: Any,
    content: str,
    *,
    config: dict[str, Any] | None = None,
    auto_clean: bool = True,
    content_type: str | None = None,
    max_history: int | None = None,
) -> dict[str, Any]:
    if not isinstance(content, str) or not content.strip():
        raise ValueError("剪贴板内容为空")
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise ValueError("剪贴板内容超过 50KB 上限，已跳过")
    if content_type is not None and content_type not in CONTENT_TYPES:
        raise ValueError(f"不支持的 content_type: {content_type}")

    cfg = config if config is not None else load_config()
    clip_cfg = cfg.get("clipboard", {}) or {}
    auto_clean_url = bool(clip_cfg.get("auto_clean_url", True))
    raw_limit = max_history if max_history is not None else clip_cfg.get("max_history", 500)
    limit = max(1, int(raw_limit))

    if auto_clean:
        cleaned_text = clean_content(
            content,
            content_type=content_type,
            auto_clean_url=auto_clean_url,
        )
        resolved_type = content_type or classify_content(cleaned_text)
    else:
        cleaned_text = content
        resolved_type = content_type or classify_content(content)

    was_cleaned = int(cleaned_text != content)
    digest = compute_hash(cleaned_text)
    now = now_iso()

    with db.transaction(conn):
        existing = conn.execute(
            "SELECT * FROM clipboard_history WHERE content_hash = ? ORDER BY id DESC LIMIT 1",
            (digest,),
        ).fetchone()
        if existing is not None:
            conn.execute(
                "UPDATE clipboard_history SET created_at = ? WHERE id = ?",
                (now, existing["id"]),
            )
            row = conn.execute(
                "SELECT * FROM clipboard_history WHERE id = ?",
                (existing["id"],),
            ).fetchone()
            entry = serialize_entry(row)
            entry["deduplicated"] = True
            entry["changed"] = bool(was_cleaned)
            return entry

        cursor = conn.execute(
            """
            INSERT INTO clipboard_history (
                content, content_hash, content_type, cleaned, created_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (cleaned_text, digest, resolved_type, was_cleaned, now),
        )
        entry_id = int(cursor.lastrowid)
        db.upsert_fts(
            conn,
            "clipboard",
            entry_id,
            make_title(cleaned_text, resolved_type),
            cleaned_text,
        )
        overflow = conn.execute(
            """
            SELECT id FROM clipboard_history
            ORDER BY created_at DESC, id DESC
            LIMIT -1 OFFSET ?
            """,
            (limit,),
        ).fetchall()
        for extra in overflow:
            conn.execute(
                "DELETE FROM clipboard_history WHERE id = ?",
                (extra["id"],),
            )
            db.delete_fts(conn, "clipboard", extra["id"])
        row = conn.execute(
            "SELECT * FROM clipboard_history WHERE id = ?",
            (entry_id,),
        ).fetchone()

    entry = serialize_entry(row)
    entry["deduplicated"] = False
    entry["changed"] = bool(was_cleaned)
    return entry


def read_windows_clipboard() -> str | None:
    if os.name != "nt":
        return None
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    opened = False
    for _ in range(5):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.02)
    if not opened:
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def write_windows_clipboard(text: str) -> bool:
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    if not user32.OpenClipboard(None):
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        buffer = ctypes.create_unicode_buffer((text or "") + "\0")
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, ctypes.sizeof(buffer))
        if not handle:
            return False
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            return False
        try:
            ctypes.memmove(pointer, buffer, ctypes.sizeof(buffer))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


def simulate_paste() -> None:
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_V, 0, 0, 0)
    user32.keybd_event(VK_V, 0, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)


def clean_and_paste(
    *,
    config: dict[str, Any] | None = None,
    reader: Callable[[], str | None] | None = None,
    writer: Callable[[str], Any] | None = None,
    paste: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    cfg = config if config is not None else load_config()
    clip_cfg = cfg.get("clipboard", {}) or {}
    auto_clean_url = bool(clip_cfg.get("auto_clean_url", True))
    raw = (reader or read_windows_clipboard)()
    if not raw or not raw.strip():
        return {
            "ok": False,
            "changed": False,
            "error": "剪贴板中没有可清洗的文本",
        }
    content_type = classify_content(raw)
    cleaned = clean_content(
        raw,
        content_type=content_type,
        auto_clean_url=auto_clean_url,
    )
    if writer is not None:
        writer(cleaned)
    else:
        write_windows_clipboard(cleaned)
    (paste or simulate_paste)()
    return {
        "ok": True,
        "changed": cleaned != raw,
        "content_type": content_type,
        "content": cleaned,
    }


class ClipboardWatcher:
    def __init__(
        self,
        *,
        config: dict[str, Any] | None = None,
        reader: Callable[[], str | None] | None = None,
        poll_interval_ms: int | None = None,
    ) -> None:
        self._config = config if config is not None else load_config()
        clip_cfg = self._config.get("clipboard", {}) or {}
        self._reader = reader or read_windows_clipboard
        raw_interval = (
            poll_interval_ms
            if poll_interval_ms is not None
            else clip_cfg.get("poll_interval_ms", 300)
        )
        self.poll_interval_ms = max(50, int(raw_interval))
        self.last_error: str | None = None
        self.last_captured_at: str | None = None
        self._last_content: str | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def mark_seen(self, content: str) -> None:
        """外部插件写入剪贴板后标记为已见，避免守护再次收录触发无意义清洗。"""
        if content:
            self._last_content = content

    def poll_once(self) -> dict[str, Any] | None:
        try:
            content = self._reader()
        except Exception as exc:  # 剪贴板偶发被其他进程占用
            self.last_error = str(exc)
            return None
        if not content or not content.strip():
            return None
        if content == self._last_content:
            return None
        try:
            with db.session() as conn:
                entry = ingest_content(conn, content, config=self._config)
        except ValueError as exc:
            # 超长/空内容等可预期跳过场景：记录原因并标记已见，避免轮询反复触发
            self.last_error = str(exc)
            self._last_content = content
            logger.info("剪贴板内容已跳过: %s", exc)
            return None
        except Exception as exc:
            self.last_error = str(exc)
            logger.exception("剪贴板历史入库失败")
            return None
        self._last_content = content
        self.last_captured_at = entry["created_at"]
        self.last_error = None
        return entry

    def _run(self) -> None:
        interval = self.poll_interval_ms / 1000.0
        while not self._stop_event.is_set():
            self.poll_once()
            self._stop_event.wait(interval)

    def start(self) -> None:
        if self.is_running():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="toppage-clipboard",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)
        self._thread = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


_watcher: ClipboardWatcher | None = None
_watcher_lock = threading.Lock()


def start_watcher(config: dict[str, Any] | None = None) -> ClipboardWatcher | None:
    global _watcher
    cfg = config if config is not None else load_config()
    clip_cfg = cfg.get("clipboard", {}) or {}
    if not bool(clip_cfg.get("enabled", True)):
        return None
    with _watcher_lock:
        if _watcher is not None and _watcher.is_running():
            return _watcher
        _watcher = ClipboardWatcher(config=cfg)
        _watcher.start()
        return _watcher


def stop_watcher() -> None:
    global _watcher
    with _watcher_lock:
        watcher = _watcher
        _watcher = None
    if watcher is not None:
        watcher.stop()


def watcher_running() -> bool:
    with _watcher_lock:
        return _watcher is not None and _watcher.is_running()


def notify_external_copy(content: str | None) -> None:
    """通知剪贴板守护跳过本次外部写入的内容（截图/语音插件写回时调用）。"""
    if not content:
        return
    with _watcher_lock:
        watcher = _watcher
    if watcher is not None:
        watcher.mark_seen(content)

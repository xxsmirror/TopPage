from __future__ import annotations

import ctypes
import io
import logging
import os
import re
import threading
import time
from typing import Any, Callable

from PIL import Image

from .. import db, llm_client
from ..config import load_config
from ..utils import now_iso, serialize_note
from . import clipboard as clipboard_plugin

logger = logging.getLogger("toppage.screenshot")

MODES = ("auto", "ocr", "table", "explain_zh")
DEFAULT_MODE = "auto"
TITLE_PREFIX = "[截图]"
MIN_SELECTION_PX = 10

MODE_LABELS = {
    "auto": "自动识别",
    "ocr": "纯文字",
    "table": "表格",
    "explain_zh": "中文解释",
}

PROMPT_PRESETS: dict[str, str] = {
    "auto": (
        "你是精准的截图结构化引擎。自动判断截图内容并直接输出转换结果："
        "表格输出标准 Markdown 表格；数学公式输出 LaTeX；代码输出带语言标识的代码块；"
        "普通文本输出干净纯文本。严禁附带“好的，这是识别结果”等任何解释、前缀或客套话。"
    ),
    "ocr": (
        "对截图做纯文字高精度提取，逐字还原内容并自动合并排版造成的断行，保留原有段落层次。"
        "只输出提取到的文字本身，不要任何解释或多余标记。"
    ),
    "table": (
        "将截图中的表格转换为规范 Markdown 表格，包含表头与分隔行，保持行列对齐。"
        "只输出 Markdown 表格本身，不要任何解释或多余文字。"
    ),
    "explain_zh": (
        "提取截图中的核心内容（如英文报错或文档段落），先给出简洁中文解释，再保留必要的关键原文。"
        "只输出结果，不要客套话或额外说明。"
    ),
}

OUTER_FENCE_RE = re.compile(r"^```([A-Za-z0-9_+\-]*)[ \t]*\n(.*?)\n```$", re.DOTALL)

CODE_LANGS = frozenset(
    {
        "python",
        "py",
        "javascript",
        "js",
        "typescript",
        "ts",
        "jsx",
        "tsx",
        "java",
        "c",
        "cpp",
        "c++",
        "csharp",
        "cs",
        "go",
        "golang",
        "rust",
        "rs",
        "ruby",
        "php",
        "swift",
        "kotlin",
        "kt",
        "sql",
        "bash",
        "sh",
        "shell",
        "powershell",
        "ps1",
        "json",
        "yaml",
        "yml",
        "xml",
        "html",
        "css",
        "scss",
        "dockerfile",
        "makefile",
        "ini",
        "toml",
        "diff",
        "patch",
    }
)

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class ScreenshotError(Exception):
    """截图框选、识别或归档过程中的可读错误。"""


class CaptureCancelled(Exception):
    """用户在框选遮罩中按 Esc / 右键取消，或选区小于 10x10 像素。"""


_mode_lock = threading.Lock()
_current_mode: str | None = None

_dpi_lock = threading.Lock()
_dpi_ready = False


def _screenshot_cfg(config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = config if config is not None else load_config()
    return cfg.get("screenshot", {}) or {}


def normalize_mode(mode: str | None, config: dict[str, Any] | None = None) -> str:
    if mode is None or not str(mode).strip():
        raw = str(_screenshot_cfg(config).get("default_mode", DEFAULT_MODE)).strip().lower()
        return raw if raw in MODES else DEFAULT_MODE
    value = str(mode).strip().lower()
    if value not in MODES:
        raise ScreenshotError(f"不支持的截图模式: {mode}（可选：{' / '.join(MODES)}）")
    return value


def get_current_mode(config: dict[str, Any] | None = None) -> str:
    with _mode_lock:
        if _current_mode in MODES:
            return str(_current_mode)
    return normalize_mode(None, config)


def set_current_mode(mode: str, config: dict[str, Any] | None = None) -> str:
    value = normalize_mode(mode, config)
    global _current_mode
    with _mode_lock:
        _current_mode = value
    return value


def strip_outer_code_fence(text: str, *, mode: str = "auto") -> str:
    """剥离模型包裹整段输出的 Markdown 代码围栏；auto 模式下保留真实代码块。"""
    value = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    match = OUTER_FENCE_RE.match(value)
    if not match:
        return value
    lang = match.group(1).strip().lower()
    inner = match.group(2).strip("\n")
    if mode == "auto" and lang in CODE_LANGS:
        return value
    return inner.strip()


def clean_output(text: str, *, mode: str = "auto") -> str:
    cleaned = clipboard_plugin.clean_text(text or "")
    return strip_outer_code_fence(cleaned, mode=mode).strip()


def make_note_title(content: str, mode: str) -> str:
    first_line = ""
    for line in content.splitlines():
        compact = " ".join(line.split())
        if compact:
            first_line = compact
            break
    suffix = first_line[:60] or MODE_LABELS.get(mode, mode)
    return f"{TITLE_PREFIX} {suffix}"


def save_note(conn: Any, content: str, *, mode: str) -> dict[str, Any]:
    title = make_note_title(content, mode)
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


def enable_dpi_awareness() -> None:
    """在抓屏与 Tk 遮罩创建前启用 Windows Per-Monitor DPI 感知。"""
    global _dpi_ready
    if os.name != "nt" or _dpi_ready:
        return
    with _dpi_lock:
        if _dpi_ready:
            return
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                logger.debug("启用 DPI 感知失败", exc_info=True)
        _dpi_ready = True


def get_virtual_screen_rect() -> tuple[int, int, int, int]:
    if os.name != "nt":
        return (0, 0, 0, 0)
    user32 = ctypes.windll.user32
    vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    return (vx, vy, vw, vh)


def grab_full_screen() -> Image.Image:
    from PIL import ImageGrab

    return ImageGrab.grab(all_screens=True)


def _move_window(root: Any, vx: int, vy: int, vw: int, vh: int) -> None:
    root.geometry(f"{vw}x{vh}+0+0")
    root.update_idletasks()
    if os.name != "nt":
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = int(root.winfo_id())
        parent = int(user32.GetParent(hwnd) or 0)
        target = parent or hwnd
        # HWND_TOPMOST = -1, SWP_SHOWWINDOW = 0x0040
        user32.SetWindowPos(target, -1, vx, vy, vw, vh, 0x0040)
    except Exception:
        logger.debug("SetWindowPos 定位遮罩失败，回退 Tk 几何定位", exc_info=True)
        root.geometry(f"{vw}x{vh}+{max(vx, 0)}+{max(vy, 0)}")


def select_region_tk(screenshot: Image.Image) -> tuple[int, int, int, int] | None:
    """弹出无边框置顶全屏冻结遮罩，返回截图像素坐标下的选区；取消返回 None。"""
    import tkinter as tk

    vx, vy, vw, vh = get_virtual_screen_rect()
    if vw <= 0 or vh <= 0:
        vx, vy = 0, 0
        vw, vh = screenshot.size

    root = tk.Tk()
    state: dict[str, Any] = {"x": 0, "y": 0, "box": None}
    try:
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg="#1C1F23")
        _move_window(root, vx, vy, vw, vh)

        canvas = tk.Canvas(
            root,
            width=vw,
            height=vh,
            highlightthickness=0,
            bd=0,
            cursor="crosshair",
            bg="#1C1F23",
        )
        canvas.pack(fill="both", expand=True)

        display = screenshot
        if screenshot.size != (vw, vh):
            display = screenshot.resize((vw, vh), Image.LANCZOS)
        photo = None
        try:
            from PIL import ImageTk

            photo = ImageTk.PhotoImage(display, master=root)
            canvas.create_image(0, 0, anchor="nw", image=photo)
        except Exception:
            logger.debug("冻结屏幕底图渲染失败，使用纯色遮罩继续框选", exc_info=True)

        canvas.create_rectangle(
            0, 0, vw, vh, fill="#1C1F23", stipple="gray50", outline=""
        )
        selection = canvas.create_rectangle(
            0, 0, 0, 0, outline="#D9531E", width=2, state="hidden"
        )
        canvas.create_text(
            vw // 2,
            36,
            text="拖拽框选识别区域 · Esc 或右键取消",
            fill="#F3F4F6",
            font=("Microsoft YaHei UI", 12),
        )

        def clamp(value: int, upper: int) -> int:
            return max(0, min(upper, value))

        def on_press(event: Any) -> None:
            state["x"] = clamp(int(event.x), vw)
            state["y"] = clamp(int(event.y), vh)
            canvas.itemconfigure(selection, state="normal")
            canvas.coords(selection, state["x"], state["y"], state["x"], state["y"])

        def on_drag(event: Any) -> None:
            x = clamp(int(event.x), vw)
            y = clamp(int(event.y), vh)
            canvas.coords(selection, state["x"], state["y"], x, y)

        def on_release(event: Any) -> None:
            x = clamp(int(event.x), vw)
            y = clamp(int(event.y), vh)
            left, right = sorted((state["x"], x))
            top, bottom = sorted((state["y"], y))
            state["box"] = (left, top, right, bottom)
            root.quit()

        def on_cancel(_event: Any = None) -> None:
            state["box"] = None
            root.quit()

        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_drag)
        canvas.bind("<ButtonRelease-1>", on_release)
        canvas.bind("<ButtonPress-3>", on_cancel)
        root.bind("<Escape>", on_cancel)
        root.focus_force()
        root.lift()
        root.mainloop()
    finally:
        try:
            root.destroy()
        except Exception:
            pass

    box = state.get("box")
    if box is None:
        return None
    left, top, right, bottom = box
    if (right - left) < MIN_SELECTION_PX or (bottom - top) < MIN_SELECTION_PX:
        return None
    if (vw, vh) != screenshot.size and vw > 0 and vh > 0:
        scale_x = screenshot.width / vw
        scale_y = screenshot.height / vh
        left = int(round(left * scale_x))
        right = int(round(right * scale_x))
        top = int(round(top * scale_y))
        bottom = int(round(bottom * scale_y))
    return (left, top, right, bottom)


def capture_region() -> Image.Image | None:
    if os.name != "nt":
        raise ScreenshotError("截图框选仅支持 Windows 桌面环境")
    enable_dpi_awareness()
    try:
        screenshot = grab_full_screen()
    except Exception as exc:
        raise ScreenshotError(f"抓取全屏失败：{exc}") from exc
    try:
        box = select_region_tk(screenshot)
    except Exception as exc:
        raise ScreenshotError(f"无法打开框选遮罩：{exc}") from exc
    if box is None:
        return None
    left, top, right, bottom = box
    left = max(0, min(screenshot.width, left))
    right = max(left, min(screenshot.width, right))
    top = max(0, min(screenshot.height, top))
    bottom = max(top, min(screenshot.height, bottom))
    if (right - left) < MIN_SELECTION_PX or (bottom - top) < MIN_SELECTION_PX:
        return None
    return screenshot.crop((left, top, right, bottom))


def process_image(
    image: Image.Image,
    *,
    mode: str | None = None,
    config: dict[str, Any] | None = None,
    client: Any = None,
    writer: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """把已裁剪的截图交给视觉模型，清理结果并写回剪贴板、归档入库。"""
    cfg = config if config is not None else load_config()
    resolved_mode = normalize_mode(mode, cfg)
    llm_client.ensure_service_ready("vision", cfg)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    png_bytes = buffer.getvalue()

    started = time.perf_counter()
    raw = llm_client.vision_recognize(
        png_bytes,
        PROMPT_PRESETS[resolved_mode],
        config=cfg,
        client=client,
    )
    content = clean_output(raw, mode=resolved_mode)
    if not content:
        raise ScreenshotError("视觉模型未返回有效内容")

    with db.session() as conn:
        note = save_note(conn, content, mode=resolved_mode)

    clipboard_written = False
    try:
        write_fn = writer or clipboard_plugin.write_windows_clipboard
        write_result = write_fn(content)
        clipboard_written = True if write_result is None else bool(write_result)
    except Exception:
        logger.exception("写入系统剪贴板失败")
    if clipboard_written:
        clipboard_plugin.notify_external_copy(content)

    duration_ms = int((time.perf_counter() - started) * 1000)
    return {
        "ok": True,
        "mode": resolved_mode,
        "content": content,
        "title": note["title"],
        "note": note,
        "clipboard_written": clipboard_written,
        "duration_ms": duration_ms,
    }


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
        logger.debug("截图状态回调执行失败", exc_info=True)


def capture_and_recognize(
    *,
    mode: str | None = None,
    config: dict[str, Any] | None = None,
    client: Any = None,
    writer: Callable[[str], Any] | None = None,
    on_status: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    cfg = config if config is not None else load_config()
    resolved_mode = (
        set_current_mode(mode, cfg) if mode is not None else get_current_mode(cfg)
    )
    # 先校验模型配置，避免用户辛苦框选完才提示缺少 API Key
    llm_client.ensure_service_ready("vision", cfg)

    _notify(on_status, "capturing", "请拖拽框选要识别的区域")
    image = capture_region()
    if image is None:
        raise CaptureCancelled("已取消截图")
    _notify(on_status, "recognizing", "正在识别截图内容…")
    result = process_image(
        image,
        mode=resolved_mode,
        config=cfg,
        client=client,
        writer=writer,
    )
    _notify(on_status, "done", "截图已识别并写入剪贴板")
    return result

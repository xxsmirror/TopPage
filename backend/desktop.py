from __future__ import annotations

import argparse
import ctypes
import json
import logging
import socket
import sys
import threading
import time
from ctypes import wintypes
from typing import Any

import httpx

from . import db
from .config import load_config
from .utils import now_iso

logger = logging.getLogger("toppage.desktop")

SINGLE_INSTANCE_MUTEX_NAME = r"Global\TopPage_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183
WAKEUP_TIMEOUT_S = 2.0

HOTKEY_ID = 0x544F
CLEAN_HOTKEY_ID = 0x5450
SCREENSHOT_HOTKEY_ID = 0x5460
VOICE_HOTKEY_ID = 0x5470
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

MODIFIER_KEYS = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "super": MOD_WIN,
}

SPECIAL_KEYS = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "`": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
}


class SingleInstanceGuard:
    """Windows 原生互斥锁，确保 TopPage 全局单实例运行。"""

    def __init__(self, mutex_name: str = SINGLE_INSTANCE_MUTEX_NAME) -> None:
        self.mutex_name = mutex_name
        self.handle: Any = None
        self.already_running = False

    def acquire(self) -> bool:
        """返回 True 表示当前进程拿到互斥锁；False 表示已有实例在运行。"""
        if sys.platform != "win32":
            return True
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [
            wintypes.LPVOID,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.GetLastError.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.CreateMutexW(None, False, self.mutex_name)
        last_error = int(kernel32.GetLastError())
        if last_error == ERROR_ALREADY_EXISTS:
            self.already_running = True
            if handle:
                kernel32.CloseHandle(handle)
            return False
        if not handle:
            logger.warning("创建单实例互斥锁失败，跳过单实例检查继续启动")
            return True
        self.handle = handle
        return True

    def release(self) -> None:
        handle = self.handle
        self.handle = None
        if not handle or sys.platform != "win32":
            return
        try:
            ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            logger.exception("释放单实例互斥锁失败")


def notify_existing_instance(base_url: str, timeout_s: float = WAKEUP_TIMEOUT_S) -> bool:
    """向已运行实例发送唤醒请求；失败仅记录日志，不阻塞新进程退出。"""
    url = f"{base_url.rstrip('/')}/api/desktop/wakeup"
    try:
        response = httpx.post(url, timeout=timeout_s)
        return response.status_code < 400
    except Exception as exc:
        logger.warning("唤醒已有 TopPage 实例失败: %s", type(exc).__name__)
        return False


_active_shell: "DesktopShell | None" = None


def get_active_shell() -> "DesktopShell | None":
    return _active_shell


def wakeup_main_window() -> dict[str, Any]:
    """供 /api/desktop/wakeup 调用：安全显示并置前已有主窗口。"""
    shell = _active_shell
    if shell is None:
        return {"ok": False, "shown": False, "detail": "桌面壳尚未运行"}
    shown = shell.show_main_window()
    return {"ok": shown, "shown": shown}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="TopPage")
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="启动后直接缩进系统托盘，不弹出主窗口（适合开机自启）",
    )
    return parser.parse_args(argv)


def _make_radio_action(callback: Any, value: str) -> Any:
    """构造 pystray 菜单动作：pystray 仅接受参数个数不超过 2 的可调用对象。"""

    def action(icon: Any, item: Any) -> None:
        callback(value)

    return action


def _key_to_vk(token: str) -> int:
    if token in SPECIAL_KEYS:
        return SPECIAL_KEYS[token]
    if len(token) == 1:
        char = token.upper()
        if ("A" <= char <= "Z") or ("0" <= char <= "9"):
            return ord(char)
    if token.startswith("f") and token[1:].isdigit():
        number = int(token[1:])
        if 1 <= number <= 24:
            return 0x70 + number - 1
    raise ValueError(f"不支持的按键: {token}")


def parse_hotkey(hotkey: str) -> tuple[int, int]:
    tokens = [token.strip().lower() for token in (hotkey or "").split("+") if token.strip()]
    if not tokens:
        raise ValueError("热键配置为空")
    modifiers = 0
    vk: int | None = None
    for token in tokens:
        if token in MODIFIER_KEYS:
            modifiers |= MODIFIER_KEYS[token]
        elif vk is None:
            vk = _key_to_vk(token)
        else:
            raise ValueError(f"无法解析热键: {hotkey}")
    if vk is None:
        raise ValueError(f"热键缺少主键: {hotkey}")
    return modifiers, vk


class JsBridge:
    """仅暴露给前端 window.pywebview.api 的最小桥接方法。"""

    def __init__(self, shell: "DesktopShell") -> None:
        self._shell = shell

    def open_pin_window(self, note_id: int) -> dict[str, Any]:
        return self._shell.open_pin_window(note_id)

    def close_pin_window(self, note_id: int) -> dict[str, Any]:
        return self._shell.close_pin_window(note_id)

    def pick_txt_files(self) -> list[str]:
        return self._shell.pick_txt_files()


class DesktopShell:
    def __init__(self, minimized: bool = False) -> None:
        self._minimized = minimized
        config = load_config()
        server_cfg = config.get("server", {}) or {}
        desktop_cfg = config.get("desktop", {}) or {}
        self.host = str(server_cfg.get("host", "127.0.0.1"))
        self.port = int(server_cfg.get("port", 18420))
        self.base_url = f"http://{self.host}:{self.port}"
        self.window_width = int(desktop_cfg.get("window_width", 1120))
        self.window_height = int(desktop_cfg.get("window_height", 740))
        self.hotkey = str(desktop_cfg.get("hotkey_toggle", "alt+q"))
        self.hotkey_fallback = str(desktop_cfg.get("hotkey_toggle_fallback", "ctrl+alt+q"))
        clipboard_cfg = config.get("clipboard", {}) or {}
        self.clipboard_enabled = bool(clipboard_cfg.get("enabled", True))
        self.hotkey_clean_paste = str(
            clipboard_cfg.get("hotkey_clean_paste", "alt+shift+v")
        )
        screenshot_cfg = config.get("screenshot", {}) or {}
        self.screenshot_enabled = bool(screenshot_cfg.get("enabled", True))
        self.hotkey_capture = str(
            screenshot_cfg.get("hotkey_capture", "alt+shift+s")
        )
        voice_cfg = config.get("voice", {}) or {}
        self.voice_enabled = bool(voice_cfg.get("enabled", True))
        self.hotkey_record = str(voice_cfg.get("hotkey_record", "alt+r"))
        voice_trigger_mode = str(voice_cfg.get("trigger_mode", "hold")).strip().lower()
        self.voice_trigger_mode = (
            voice_trigger_mode if voice_trigger_mode in ("hold", "toggle") else "hold"
        )
        self._config = config
        self._clipboard_config = config

        self._server: Any = None
        self._server_thread: threading.Thread | None = None
        self._main_window: Any = None
        self._pin_windows: dict[int, Any] = {}
        self._pin_lock = threading.Lock()
        self._bridge = JsBridge(self)

        self._main_visible = not minimized
        self._quitting = False
        self._drop_registered = False
        self._tray_icon: Any = None
        self._tray_ready = False
        self._hotkey_thread_id: int | None = None
        self._voice_lock = threading.Lock()
        self._voice_recording = False
        self._voice_stop_event: threading.Event | None = None

    # ------------------------------------------------------------------ 启动
    def run(self) -> None:
        import webview

        global _active_shell
        self._start_server()
        db.init_db()
        self._create_main_window()
        self._restore_pinned_windows()
        _active_shell = self
        try:
            webview.start(self._post_start)
        finally:
            if _active_shell is self:
                _active_shell = None
            self._shutdown()

    def _start_server(self) -> None:
        import uvicorn

        from .app import app

        config = uvicorn.Config(
            app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._server_thread = threading.Thread(
            target=self._server.run,
            name="toppage-uvicorn",
            daemon=True,
        )
        self._server_thread.start()

        deadline = time.time() + 15
        while time.time() < deadline:
            if not self._server_thread.is_alive():
                raise RuntimeError("FastAPI 服务线程意外退出，端口可能已被占用")
            if getattr(self._server, "started", False):
                return
            try:
                with socket.create_connection((self.host, self.port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("FastAPI 服务启动超时")

    def _create_main_window(self) -> None:
        import webview

        window = webview.create_window(
            "TopPage",
            url=self.base_url,
            width=self.window_width,
            height=self.window_height,
            min_size=(920, 620),
            js_api=self._bridge,
            text_select=True,
            hidden=self._minimized,
            background_color="#E6E8EB",
        )
        self._main_window = window
        window.events.closing += self._on_main_closing
        window.events.loaded += self._on_main_loaded

    def _restore_pinned_windows(self) -> None:
        with db.session() as conn:
            rows = conn.execute(
                "SELECT id FROM notes WHERE is_pinned = 1 ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        for row in rows:
            self.open_pin_window(int(row["id"]))

    def _post_start(self) -> None:
        if self._main_window is not None and not self._minimized:
            self._main_window.events.shown.wait(10)
        elif self._minimized:
            self._main_visible = False
        self._start_tray()
        self._start_hotkey()
        self._start_clipboard_watcher()

    def _start_clipboard_watcher(self) -> None:
        if not self.clipboard_enabled:
            logger.info("剪贴板守护已在 config.yaml 中禁用")
            return
        try:
            from .plugins import clipboard as clipboard_plugin

            clipboard_plugin.start_watcher(config=self._clipboard_config)
            logger.info("剪贴板守护已启动")
        except Exception:
            logger.exception("剪贴板守护启动失败")

    def _stop_clipboard_watcher(self) -> None:
        try:
            from .plugins import clipboard as clipboard_plugin

            clipboard_plugin.stop_watcher()
        except Exception:
            logger.exception("停止剪贴板守护失败")

    # ------------------------------------------------------------------ 主窗与托盘
    def _on_main_closing(self) -> bool:
        # 托盘未就绪时不做隐藏，避免窗口消失后无法找回；此时允许正常退出
        if self._quitting or not self._tray_ready:
            return True
        self._main_visible = False
        threading.Thread(target=self._hide_main_window, daemon=True).start()
        return False

    def _hide_main_window(self) -> None:
        try:
            if self._main_window is not None:
                self._main_window.hide()
        except Exception:
            logger.exception("隐藏主窗口失败")

    def _on_main_loaded(self) -> None:
        if self._drop_registered:
            return
        threading.Thread(
            target=self._register_drop_handler,
            name="toppage-drop-register",
            daemon=True,
        ).start()

    def _register_drop_handler(self) -> None:
        from webview.dom import DOMEventHandler

        handler = DOMEventHandler(
            self._on_txt_drop,
            prevent_default=True,
            stop_propagation=True,
        )
        for _ in range(40):
            if self._quitting or self._main_window is None:
                return
            try:
                element = self._main_window.dom.get_element("#txt-drop-zone")
            except Exception:
                element = None
            if element is not None:
                element.events.drop += handler
                self._drop_registered = True
                logger.info("已挂载 .txt 收编区拖拽监听 (#txt-drop-zone)")
                return
            time.sleep(0.25)

        # 前端尚未渲染完成时回退为窗口级 drop 监听，避免竞态丢失拖拽能力
        try:
            if self._quitting or self._main_window is None:
                return
            self._main_window.dom.body.events.drop += handler
            self._drop_registered = True
            logger.info("未找到 #txt-drop-zone，已回退为窗口级拖拽监听")
        except Exception:
            logger.exception("挂载窗口级拖拽监听失败")

    def _on_txt_drop(self, event: dict[str, Any]) -> None:
        try:
            files = ((event or {}).get("dataTransfer") or {}).get("files") or []
            paths = [
                str(item.get("pywebviewFullPath"))
                for item in files
                if isinstance(item, dict) and item.get("pywebviewFullPath")
            ]
        except Exception:
            logger.exception("解析拖拽文件失败")
            return
        if not paths or self._main_window is None:
            return
        payload = json.dumps(paths, ensure_ascii=False)
        try:
            self._main_window.evaluate_js(
                f"window.__topPageTxtDrop && window.__topPageTxtDrop({payload});"
            )
        except Exception:
            logger.exception("回传拖拽文件路径失败")

    def toggle_main_window(self) -> None:
        window = self._main_window
        if window is None or self._quitting:
            return
        try:
            if self._main_visible:
                window.hide()
                self._main_visible = False
            else:
                self.show_main_window()
        except Exception:
            logger.exception("切换主窗口显示状态失败")

    def show_main_window(self) -> bool:
        """显示、恢复并置前主窗口；供托盘、热键与 /api/desktop/wakeup 复用。"""
        window = self._main_window
        if window is None or self._quitting:
            return False
        try:
            window.show()
            try:
                window.restore()
            except Exception:
                pass
            self._main_visible = True
            self._bring_main_to_front()
            return True
        except Exception:
            logger.exception("唤起主窗口失败")
            return False

    def _bring_main_to_front(self) -> None:
        if sys.platform != "win32":
            return
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, "TopPage")
            if hwnd:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
        except Exception:
            logger.debug("置前主窗口失败", exc_info=True)

    def _start_tray(self) -> None:
        def run_tray() -> None:
            try:
                import pystray
                from PIL import Image, ImageDraw

                image = Image.new("RGB", (64, 64), "#E6E8EB")
                draw = ImageDraw.Draw(image)
                draw.rectangle([6, 6, 58, 58], fill="#1C1F23")
                draw.rectangle([14, 14, 50, 22], fill="#D9531E")
                draw.rectangle([14, 29, 50, 34], fill="#F3F4F6")
                draw.rectangle([14, 40, 38, 45], fill="#F3F4F6")

                menu_items = [
                    pystray.MenuItem("显示/隐藏主窗", self._tray_toggle, default=True),
                ]
                if self.screenshot_enabled:
                    from .plugins import screenshot as screenshot_plugin

                    def make_mode_item(mode: str, label: str) -> Any:
                        return pystray.MenuItem(
                            label,
                            _make_radio_action(self._set_screenshot_mode, mode),
                            checked=lambda item, m=mode: (
                                screenshot_plugin.get_current_mode(self._config) == m
                            ),
                            radio=True,
                        )

                    menu_items.append(
                        pystray.MenuItem("截图识别（框选）", self._tray_screenshot)
                    )
                    menu_items.append(
                        pystray.MenuItem(
                            "截图模式",
                            pystray.Menu(
                                *[
                                    make_mode_item(mode, label)
                                    for mode, label in screenshot_plugin.MODE_LABELS.items()
                                ]
                            ),
                        )
                    )
                if self.voice_enabled:
                    from .plugins import voice as voice_plugin

                    def make_style_item(style: str, label: str) -> Any:
                        return pystray.MenuItem(
                            label,
                            _make_radio_action(self._set_voice_style, style),
                            checked=lambda item, s=style: (
                                voice_plugin.get_current_style(self._config) == s
                            ),
                            radio=True,
                        )

                    menu_items.append(
                        pystray.MenuItem("语音输入（开始/停止）", self._tray_voice)
                    )
                    menu_items.append(
                        pystray.MenuItem(
                            "语音洗稿风格",
                            pystray.Menu(
                                *[
                                    make_style_item(style, label)
                                    for style, label in voice_plugin.STYLE_LABELS.items()
                                ]
                            ),
                        )
                    )
                menu_items.append(pystray.MenuItem("退出 TopPage", self._tray_quit))
                menu = pystray.Menu(*menu_items)
                icon = pystray.Icon("TopPage", image, "TopPage", menu)
                self._tray_icon = icon
                self._tray_ready = True
                try:
                    icon.run()
                finally:
                    self._tray_ready = False
            except Exception:
                logger.exception("系统托盘启动失败")

        threading.Thread(target=run_tray, name="toppage-tray", daemon=True).start()

    def _tray_toggle(self, icon: Any, item: Any) -> None:
        self.toggle_main_window()

    def _tray_quit(self, icon: Any, item: Any) -> None:
        self.quit()

    def _tray_screenshot(self, icon: Any, item: Any) -> None:
        if not self.screenshot_enabled:
            return
        threading.Thread(
            target=self._handle_screenshot_hotkey,
            name="toppage-screenshot",
            daemon=True,
        ).start()

    def _set_screenshot_mode(self, mode: str) -> None:
        try:
            from .plugins import screenshot as screenshot_plugin

            resolved = screenshot_plugin.set_current_mode(mode, self._config)
            logger.info("截图默认模式已切换为: %s", resolved)
        except Exception as exc:
            logger.warning("切换截图模式失败: %s", exc)

    def _tray_voice(self, icon: Any, item: Any) -> None:
        if not self.voice_enabled:
            return
        self._toggle_voice_recording()

    def _set_voice_style(self, style: str) -> None:
        try:
            from .plugins import voice as voice_plugin

            resolved = voice_plugin.set_current_style(style, self._config)
            logger.info("语音洗稿风格已切换为: %s", resolved)
        except Exception as exc:
            logger.warning("切换语音洗稿风格失败: %s", exc)

    def _notify_tray(self, title: str, message: str) -> None:
        icon = self._tray_icon
        if icon is not None:
            try:
                icon.notify(message, title)
                return
            except Exception:
                logger.debug("托盘气泡通知失败", exc_info=True)
        self._beep()

    def _beep(self) -> None:
        if sys.platform != "win32":
            return
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_OK)
        except Exception:
            pass

    def _on_screenshot_status(self, stage: str, message: str) -> None:
        if stage == "recognizing":
            self._notify_tray("截图识别", message)
        elif stage == "done":
            self._notify_tray("截图识别完成", message)

    def _handle_screenshot_hotkey(self, mode: str | None = None) -> None:
        try:
            from . import llm_client
            from .plugins import screenshot as screenshot_plugin
        except Exception:
            logger.exception("截图插件加载失败")
            return
        try:
            result = screenshot_plugin.capture_and_recognize(
                mode=mode,
                config=self._config,
                on_status=self._on_screenshot_status,
            )
            note = result.get("note") or {}
            logger.info(
                "截图识别完成（mode=%s, note_id=%s）",
                result.get("mode"),
                note.get("id"),
            )
        except screenshot_plugin.CaptureCancelled:
            logger.info("截图识别已取消")
        except (screenshot_plugin.ScreenshotError, llm_client.LLMError) as exc:
            logger.warning("截图识别失败: %s", exc)
            self._notify_tray("截图识别失败", str(exc))
        except Exception:
            logger.exception("截图识别异常")
            self._notify_tray("截图识别失败", "处理过程出现异常，请查看日志")

    def _on_voice_status(self, stage: str, message: str) -> None:
        if stage == "recording":
            self._beep()
        elif stage == "done":
            self._notify_tray("语音输入完成", message)

    def _toggle_voice_recording(self) -> None:
        with self._voice_lock:
            if self._voice_recording:
                stop_event = self._voice_stop_event
                if stop_event is not None:
                    stop_event.set()
                return
            stop_event = threading.Event()
            self._voice_stop_event = stop_event
            self._voice_recording = True
        threading.Thread(
            target=self._run_voice_recording,
            args=(stop_event, None),
            name="toppage-voice",
            daemon=True,
        ).start()

    def _on_voice_hotkey(self, vk: int) -> None:
        if not self.voice_enabled:
            return
        if self.voice_trigger_mode == "toggle":
            self._toggle_voice_recording()
            return
        with self._voice_lock:
            if self._voice_recording:
                return
            self._voice_recording = True
            self._voice_stop_event = None
        threading.Thread(
            target=self._run_voice_recording,
            args=(None, vk),
            name="toppage-voice",
            daemon=True,
        ).start()

    def _run_voice_recording(
        self,
        stop_event: threading.Event | None = None,
        vk: int | None = None,
    ) -> None:
        try:
            from . import llm_client
            from .plugins import voice as voice_plugin
        except Exception:
            logger.exception("语音插件加载失败")
            self._reset_voice_state()
            return
        try:
            key_pressed = (lambda: voice_plugin.is_key_down(vk)) if vk else None
            result = voice_plugin.record_and_process(
                config=self._config,
                stop_event=stop_event,
                key_pressed=key_pressed,
                on_status=self._on_voice_status,
            )
            note = result.get("note") or {}
            logger.info(
                "语音输入完成（style=%s, polished=%s, pasted=%s, note_id=%s）",
                result.get("style"),
                result.get("polished"),
                result.get("pasted"),
                note.get("id"),
            )
        except voice_plugin.VoiceTooShort as exc:
            logger.info("语音录音过短已丢弃: %s", exc)
            self._notify_tray("语音输入", "录音过短，已丢弃")
        except (voice_plugin.VoiceError, llm_client.LLMError) as exc:
            logger.warning("语音输入失败: %s", exc)
            self._notify_tray("语音输入失败", str(exc))
        except Exception:
            logger.exception("语音输入异常")
            self._notify_tray("语音输入失败", "处理过程出现异常，请查看日志")
        finally:
            self._reset_voice_state()

    def _reset_voice_state(self) -> None:
        with self._voice_lock:
            self._voice_recording = False
            self._voice_stop_event = None

    def _stop_voice_recording(self) -> None:
        with self._voice_lock:
            stop_event = self._voice_stop_event
            self._voice_recording = False
            self._voice_stop_event = None
        if stop_event is not None:
            stop_event.set()

    # ------------------------------------------------------------------ 全局热键
    def _start_hotkey(self) -> None:
        if sys.platform != "win32":
            logger.warning("全局热键仅支持 Windows，当前平台已跳过")
            return
        candidates: list[tuple[str, int, int]] = []
        seen: set[str] = set()
        for raw in (self.hotkey, self.hotkey_fallback):
            name = (raw or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            try:
                modifiers, vk = parse_hotkey(name)
            except ValueError:
                logger.warning("忽略无效的热键配置: %s", name)
                continue
            candidates.append((name, modifiers, vk))
        clean_candidate: tuple[str, int, int] | None = None
        clean_name = (self.hotkey_clean_paste or "").strip()
        if clean_name and self.clipboard_enabled:
            try:
                clean_modifiers, clean_vk = parse_hotkey(clean_name)
                clean_candidate = (clean_name, clean_modifiers, clean_vk)
            except ValueError:
                logger.warning("忽略无效的剪贴板热键配置: %s", clean_name)
        screenshot_candidate: tuple[str, int, int] | None = None
        capture_name = (self.hotkey_capture or "").strip()
        if capture_name and self.screenshot_enabled:
            try:
                capture_modifiers, capture_vk = parse_hotkey(capture_name)
                screenshot_candidate = (capture_name, capture_modifiers, capture_vk)
            except ValueError:
                logger.warning("忽略无效的截图热键配置: %s", capture_name)
        voice_candidate: tuple[str, int, int] | None = None
        record_name = (self.hotkey_record or "").strip()
        if record_name and self.voice_enabled:
            try:
                record_modifiers, record_vk = parse_hotkey(record_name)
                voice_candidate = (record_name, record_modifiers, record_vk)
            except ValueError:
                logger.warning("忽略无效的语音热键配置: %s", record_name)
        if not candidates:
            logger.warning("未配置可用的全局热键")
            return
        threading.Thread(
            target=self._hotkey_loop,
            args=(candidates, clean_candidate, screenshot_candidate, voice_candidate),
            name="toppage-hotkey",
            daemon=True,
        ).start()

    def _hotkey_loop(
        self,
        candidates: list[tuple[str, int, int]],
        clean_candidate: tuple[str, int, int] | None = None,
        screenshot_candidate: tuple[str, int, int] | None = None,
        voice_candidate: tuple[str, int, int] | None = None,
    ) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        user32.RegisterHotKey.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = ctypes.c_int
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        self._hotkey_thread_id = int(kernel32.GetCurrentThreadId())
        registered = False
        for name, modifiers, vk in candidates:
            if user32.RegisterHotKey(None, HOTKEY_ID, modifiers | MOD_NOREPEAT, vk):
                logger.info("全局热键已生效: %s", name)
                registered = True
                break
            logger.warning("全局热键注册失败（可能被占用）: %s，尝试下一个备用热键", name)
        clean_registered = False
        if clean_candidate is not None:
            name, modifiers, vk = clean_candidate
            if user32.RegisterHotKey(
                None,
                CLEAN_HOTKEY_ID,
                modifiers | MOD_NOREPEAT,
                vk,
            ):
                logger.info("剪贴板清洗热键已生效: %s", name)
                clean_registered = True
            else:
                logger.warning("剪贴板清洗热键注册失败（可能被占用）: %s", name)
        screenshot_registered = False
        if screenshot_candidate is not None:
            name, modifiers, vk = screenshot_candidate
            if user32.RegisterHotKey(
                None,
                SCREENSHOT_HOTKEY_ID,
                modifiers | MOD_NOREPEAT,
                vk,
            ):
                logger.info("截图识别热键已生效: %s", name)
                screenshot_registered = True
            else:
                logger.warning("截图识别热键注册失败（可能被占用）: %s", name)
        voice_registered = False
        if voice_candidate is not None:
            name, modifiers, vk = voice_candidate
            if user32.RegisterHotKey(
                None,
                VOICE_HOTKEY_ID,
                modifiers | MOD_NOREPEAT,
                vk,
            ):
                logger.info("语音输入热键已生效: %s", name)
                voice_registered = True
            else:
                logger.warning("语音输入热键注册失败（可能被占用）: %s", name)
        if (
            not registered
            and not clean_registered
            and not screenshot_registered
            and not voice_registered
        ):
            logger.warning("所有全局热键均注册失败，主窗口呼出/隐藏仅可通过托盘操作")
            self._hotkey_thread_id = None
            return

        message = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message != WM_HOTKEY:
                    continue
                hotkey_id = int(message.wParam)
                if hotkey_id == HOTKEY_ID:
                    self.toggle_main_window()
                elif hotkey_id == CLEAN_HOTKEY_ID:
                    threading.Thread(
                        target=self._handle_clean_paste,
                        name="toppage-clean-paste",
                        daemon=True,
                    ).start()
                elif hotkey_id == SCREENSHOT_HOTKEY_ID:
                    threading.Thread(
                        target=self._handle_screenshot_hotkey,
                        name="toppage-screenshot",
                        daemon=True,
                    ).start()
                elif hotkey_id == VOICE_HOTKEY_ID:
                    voice_vk = voice_candidate[2] if voice_candidate is not None else 0
                    self._on_voice_hotkey(voice_vk)
        finally:
            if registered:
                user32.UnregisterHotKey(None, HOTKEY_ID)
            if clean_registered:
                user32.UnregisterHotKey(None, CLEAN_HOTKEY_ID)
            if screenshot_registered:
                user32.UnregisterHotKey(None, SCREENSHOT_HOTKEY_ID)
            if voice_registered:
                user32.UnregisterHotKey(None, VOICE_HOTKEY_ID)
            self._hotkey_thread_id = None

    def _handle_clean_paste(self) -> None:
        try:
            from .plugins import clipboard as clipboard_plugin

            result = clipboard_plugin.clean_and_paste(config=self._clipboard_config)
            if result.get("ok"):
                logger.info(
                    "剪贴板清洗粘贴完成（changed=%s）",
                    result.get("changed"),
                )
            else:
                logger.warning("剪贴板清洗粘贴跳过: %s", result.get("error"))
        except Exception:
            logger.exception("剪贴板清洗粘贴失败")

    def _stop_hotkey(self) -> None:
        thread_id = self._hotkey_thread_id
        if sys.platform != "win32" or not thread_id:
            return
        try:
            user32 = ctypes.windll.user32
            user32.PostThreadMessageW.argtypes = [
                wintypes.DWORD,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
        except Exception:
            logger.exception("停止热键线程失败")

    # ------------------------------------------------------------------ 悬浮便签窗
    def open_pin_window(self, note_id: int) -> dict[str, Any]:
        try:
            note_id = int(note_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "无效的 note_id"}
        with self._pin_lock:
            existing = self._pin_windows.get(note_id)
            if existing is not None:
                try:
                    existing.show()
                    existing.restore()
                except Exception:
                    logger.exception("唤起悬浮便签窗失败")
                return {"ok": True, "reused": True}

            import webview

            try:
                window = webview.create_window(
                    f"TopPage 便签 #{note_id}",
                    url=f"{self.base_url}/?pin={note_id}",
                    width=340,
                    height=240,
                    frameless=True,
                    on_top=True,
                    easy_drag=False,
                    text_select=True,
                    js_api=self._bridge,
                    background_color="#F3F4F6",
                )
            except Exception as exc:
                logger.exception("创建悬浮便签窗失败")
                return {"ok": False, "error": str(exc)}
            if window is None:
                return {"ok": False, "error": "悬浮便签窗创建被取消"}
            self._pin_windows[note_id] = window
            window.events.closed += lambda: self._on_pin_closed(note_id)
            return {"ok": True, "reused": False}

    def close_pin_window(self, note_id: int) -> dict[str, Any]:
        try:
            note_id = int(note_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "无效的 note_id"}
        with self._pin_lock:
            window = self._pin_windows.pop(note_id, None)
        if window is not None:
            try:
                window.destroy()
            except Exception:
                logger.exception("关闭悬浮便签窗失败")
        self._set_note_pinned(note_id, False)
        return {"ok": True}

    def _on_pin_closed(self, note_id: int) -> None:
        with self._pin_lock:
            self._pin_windows.pop(note_id, None)
        if not self._quitting:
            self._set_note_pinned(note_id, False)

    def _set_note_pinned(self, note_id: int, pinned: bool) -> None:
        try:
            with db.session() as conn:
                with db.transaction(conn):
                    conn.execute(
                        "UPDATE notes SET is_pinned = ?, updated_at = ? WHERE id = ?",
                        (int(pinned), now_iso(), note_id),
                    )
        except Exception:
            logger.exception("更新笔记置顶状态失败")

    # ------------------------------------------------------------------ 文件选择
    def pick_txt_files(self) -> list[str]:
        try:
            import tkinter as tk
            from tkinter import filedialog
        except Exception:
            logger.exception("tkinter 不可用，无法打开文件选择框")
            return []
        try:
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            selected = filedialog.askopenfilenames(
                parent=root,
                title="选择要收编的 .txt 文件",
                filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
            )
            root.destroy()
        except Exception:
            logger.exception("打开文件选择框失败")
            return []
        return [str(path) for path in selected if str(path).lower().endswith(".txt")]

    # ------------------------------------------------------------------ 退出
    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        logger.info("正在退出 TopPage…")
        self._stop_voice_recording()
        self._stop_hotkey()
        self._stop_clipboard_watcher()
        tray = self._tray_icon
        self._tray_icon = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        with self._pin_lock:
            pin_windows = list(self._pin_windows.values())
            self._pin_windows.clear()
        for window in pin_windows:
            try:
                window.destroy()
            except Exception:
                pass
        if self._main_window is not None:
            try:
                self._main_window.destroy()
            except Exception:
                pass
        if self._server is not None:
            self._server.should_exit = True

    def _shutdown(self) -> None:
        self._quitting = True
        self._stop_voice_recording()
        self._stop_hotkey()
        self._stop_clipboard_watcher()
        tray = self._tray_icon
        self._tray_icon = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        if self._server is not None:
            self._server.should_exit = True


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = parse_args(argv)
    config = load_config()
    server_cfg = config.get("server", {}) or {}
    host = str(server_cfg.get("host", "127.0.0.1"))
    port = int(server_cfg.get("port", 18420))
    base_url = f"http://{host}:{port}"

    guard = SingleInstanceGuard()
    if not guard.acquire():
        logger.info("检测到 TopPage 已在运行，正在唤醒已有主窗口并退出当前实例")
        notify_existing_instance(base_url)
        return
    try:
        shell = DesktopShell(minimized=args.minimized)
        shell.run()
    finally:
        guard.release()


if __name__ == "__main__":
    main()

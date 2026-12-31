from __future__ import annotations

import asyncio
import json
from datetime import date

import httpx
import pytest

from backend import desktop, llm_client
from backend.plugins import web_search
from backend.routers import knowledge as knowledge_router


@pytest.fixture(autouse=True)
def reset_pool_state():
    llm_client.reset_pool_state()
    yield
    llm_client.reset_pool_state()


def make_config(
    tmp_path,
    *,
    fast_key: str = "fast-key-123",
    fetch_timeout_s: float = 0.05,
) -> dict:
    return {
        "knowledge": {
            "enabled": True,
            "local_roots": [],
            "allowed_exts": [".md", ".txt", ".pdf", ".docx"],
            "ignore_dirs": [".git", "node_modules"],
            "max_file_size_mb": 20,
            "chunk_size": 1200,
            "reports_dir": str(tmp_path / "reports"),
        },
        "web_search": {
            "enabled": True,
            "provider": "searxng",
            "endpoint": "http://searx.test/search",
            "api_key": "",
            "proxy": "",
            "fetch_timeout_s": fetch_timeout_s,
            "max_fetch_pages": 5,
            "channels": {
                "default": {
                    "label": "通用过滤",
                    "rewrite_en": False,
                    "include_domains": [],
                    "exclude_domains": [],
                }
            },
        },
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
                            "timeout_s": 5,
                            "extra_params": {},
                        }
                    ],
                }
            },
        },
    }


def llm_response(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": content}}]},
    )


def run_with_async_client(handler, coro_factory):
    async def runner():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await coro_factory(client)

    return asyncio.run(runner())


def test_compare_url_validation():
    assert web_search.validate_compare_urls(
        [" https://a.test/x ", "", "http://b.test/y"]
    ) == ["https://a.test/x", "http://b.test/y"]

    with pytest.raises(web_search.WebSearchError):
        web_search.validate_compare_urls(["https://only-one.test"])
    with pytest.raises(web_search.WebSearchError):
        web_search.validate_compare_urls(
            [f"https://page{i}.test" for i in range(6)]
        )
    with pytest.raises(web_search.WebSearchError):
        web_search.validate_compare_urls(["ftp://a.test", "https://b.test"])
    with pytest.raises(web_search.WebSearchError):
        web_search.validate_compare_urls(["not-a-url", "https://b.test"])


def test_compare_concurrent_fetch_and_single_page_failure_tolerance(
    tmp_path,
    monkeypatch,
):
    config = make_config(tmp_path, fast_key="fast-key", fetch_timeout_s=0.05)
    active = 0
    max_active = 0
    llm_user_contents: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            if request.url.host == "good.test":
                await asyncio.sleep(0.01)
                return httpx.Response(
                    200,
                    text="<html><body><article>GOOD_PAGE_MARKER</article></body></html>",
                )
            if request.url.host == "slow.test":
                await asyncio.sleep(1.0)
                return httpx.Response(200, text="<html><body>too late</body></html>")
            return httpx.Response(500, text="server error")
        finally:
            active -= 1

    def fake_extract(html: str) -> str | None:
        if "GOOD_PAGE_MARKER" in html:
            return "第一页的干净正文摘录"
        return None

    def fake_metadata(html: str):
        class Meta:
            title = "好页面标题"

        return Meta() if "GOOD_PAGE_MARKER" in html else None

    monkeypatch.setattr(web_search.trafilatura, "extract", fake_extract)
    monkeypatch.setattr(web_search.trafilatura, "extract_metadata", fake_metadata)

    def llm_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        llm_user_contents.append(payload["messages"][1]["content"])
        return llm_response("| 维度 | [1] | [2] |\n| --- | --- | --- |\n| 参数 | A | B |")

    llm_http = httpx.Client(transport=httpx.MockTransport(llm_handler))
    try:
        result = run_with_async_client(
            handler,
            lambda client: web_search.compare(
                [
                    "https://good.test/a",
                    "https://slow.test/b",
                    "https://bad.test/c",
                ],
                focus="核心参数与优缺点",
                config=config,
                http_client=client,
                llm_http_client=llm_http,
            ),
        )
    finally:
        llm_http.close()

    assert max_active >= 2
    assert result["degraded_no_llm"] is False
    assert result["answer"].startswith("| 维度 |")
    assert result["focus"] == "核心参数与优缺点"
    good, slow, bad = result["pages"]
    assert good["fetched"] is True
    assert good["title"] == "好页面标题"
    assert good["excerpt"] == "第一页的干净正文摘录"
    assert slow["fetched"] is False
    assert slow["error"] == "抓取超时"
    assert bad["fetched"] is False
    assert "HTTP 500" in bad["error"]
    assert "核心参数与优缺点" in llm_user_contents[0]
    assert "第一页的干净正文摘录" in llm_user_contents[0]
    assert "抓取超时" in llm_user_contents[0]


def test_compare_without_llm_key_degrades_to_excerpts(tmp_path, monkeypatch):
    config = make_config(tmp_path, fast_key="")
    llm_called = False

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=f"<html><body>{request.url.host}</body></html>")

    def fake_extract(html: str) -> str | None:
        if "a.test" in html:
            return "A 页面正文：支持离线模式"
        return "B 页面正文：仅支持在线模式"

    monkeypatch.setattr(web_search.trafilatura, "extract", fake_extract)
    monkeypatch.setattr(web_search.trafilatura, "extract_metadata", lambda html: None)

    def llm_handler(request: httpx.Request) -> httpx.Response:
        nonlocal llm_called
        llm_called = True
        return llm_response("不应调用")

    llm_http = httpx.Client(transport=httpx.MockTransport(llm_handler))
    try:
        result = run_with_async_client(
            handler,
            lambda client: web_search.compare(
                ["https://a.test", "https://b.test"],
                config=config,
                http_client=client,
                llm_http_client=llm_http,
            ),
        )
    finally:
        llm_http.close()

    assert llm_called is False
    assert result["degraded_no_llm"] is True
    assert "未配置 fast_text" in result["notice"]
    assert "A 页面正文：支持离线模式" in result["answer"]
    assert "B 页面正文：仅支持在线模式" in result["answer"]
    assert [page["fetched"] for page in result["pages"]] == [True, True]


def test_compare_api_auto_save_and_searchable(
    isolated_db,
    tmp_path,
    client,
    monkeypatch,
):
    config = make_config(tmp_path, fast_key="")
    monkeypatch.setattr(knowledge_router, "load_config", lambda: config)

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=f"<html><body>{request.url.host}</body></html>")

    def fake_extract(html: str) -> str | None:
        if "alpha.test" in html:
            return "甲方案参数：重量 1.2kg，支持热插拔，独特标记 火星协议"
        return "乙方案参数：重量 1.8kg，不支持热插拔"

    monkeypatch.setattr(web_search.trafilatura, "extract", fake_extract)
    monkeypatch.setattr(web_search.trafilatura, "extract_metadata", lambda html: None)

    def fake_create_async_client(proxy: str = "") -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(web_search, "create_async_client", fake_create_async_client)

    bad_one = client.post(
        "/api/web/compare",
        json={"urls": ["https://alpha.test"]},
    )
    assert bad_one.status_code == 400
    bad_many = client.post(
        "/api/web/compare",
        json={"urls": [f"https://p{i}.test" for i in range(6)]},
    )
    assert bad_many.status_code == 400
    bad_scheme = client.post(
        "/api/web/compare",
        json={"urls": ["ftp://alpha.test", "https://beta.test"]},
    )
    assert bad_scheme.status_code == 400

    response = client.post(
        "/api/web/compare",
        json={
            "urls": ["https://alpha.test", "https://beta.test"],
            "focus": "核心参数与优缺点",
            "auto_save": True,
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["degraded_no_llm"] is True
    assert len(payload["pages"]) == 2
    saved = payload["saved"]
    assert saved is not None
    assert saved["doc_type"] == "web_compare"
    assert saved["filename"].startswith(f"{date.today().isoformat()}_compare_")
    assert saved["filename"].endswith(".md")
    report_path = tmp_path / "reports" / saved["filename"]
    assert report_path.is_file()

    docs = client.get("/api/knowledge/docs", params={"doc_type": "web_compare"}).json()
    assert len(docs) == 1
    assert docs[0]["id"] == saved["doc_id"]

    found = client.get("/api/search", params={"q": "火星协议"}).json()
    doc_hits = [item for item in found["results"] if item["entity_type"] == "doc_chunk"]
    assert doc_hits
    assert doc_hits[0]["doc_id"] == saved["doc_id"]
    assert doc_hits[0]["locator"]

    manual = client.post(
        "/api/knowledge/save-compare",
        json={
            "title": "手工对比",
            "focus": "续航",
            "content": "手工对比正文包含独特标记 土星电池。",
            "urls": ["https://alpha.test", "https://beta.test"],
            "pages": payload["pages"],
        },
    )
    assert manual.status_code == 200
    manual_saved = manual.json()
    assert manual_saved["doc_type"] == "web_compare"
    assert manual_saved["filename"].startswith(f"{date.today().isoformat()}_compare_")
    manual_found = client.get("/api/search", params={"q": "土星电池"}).json()
    manual_hits = [
        item for item in manual_found["results"] if item["entity_type"] == "doc_chunk"
    ]
    assert manual_hits
    assert manual_hits[0]["doc_id"] == manual_saved["doc_id"]

    empty_compare = client.post(
        "/api/knowledge/save-compare",
        json={"title": "空对比", "content": "   "},
    )
    assert empty_compare.status_code == 400


def test_browser_headers_and_429_error_message(tmp_path, monkeypatch):
    config = make_config(tmp_path, fast_key="", fetch_timeout_s=0.5)
    seen_headers: list[httpx.Headers] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers)
        if request.url.host == "limited.test":
            return httpx.Response(429, text="rate limited")
        return httpx.Response(200, text="<html><body>ok</body></html>")

    monkeypatch.setattr(web_search.trafilatura, "extract", lambda html: "正文内容")
    monkeypatch.setattr(web_search.trafilatura, "extract_metadata", lambda html: None)

    result = run_with_async_client(
        handler,
        lambda client: web_search.compare(
            ["https://wiki.test/page", "https://limited.test/page"],
            config=config,
            http_client=client,
        ),
    )

    assert len(seen_headers) == 2
    for headers in seen_headers:
        assert "Chrome/" in headers["user-agent"]
        assert "text/html" in headers["accept"]
        assert headers["accept-language"] == "zh-CN,zh;q=0.9,en;q=0.8"

    wiki_page, limited_page = result["pages"]
    assert wiki_page["fetched"] is True
    assert limited_page["fetched"] is False
    assert (
        limited_page["error"]
        == "HTTP 429（目标站点限流，可稍后重试或切换代理节点）"
    )

    default_client = web_search.create_async_client()
    try:
        assert "Chrome/" in default_client.headers["user-agent"]
        assert "text/html" in default_client.headers["accept"]
        assert default_client.headers["accept-language"] == "zh-CN,zh;q=0.9,en;q=0.8"
    finally:
        asyncio.run(default_client.aclose())


class FakeFunc:
    def __init__(self, fn):
        self._fn = fn
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self._fn(*args)


class FakeKernel32:
    def __init__(self, handle: int, last_error: int) -> None:
        self.handle = handle
        self.last_error = last_error
        self.closed: list[int] = []
        self.CreateMutexW = FakeFunc(self._create_mutex)
        self.GetLastError = FakeFunc(lambda: self.last_error)
        self.CloseHandle = FakeFunc(self._close_handle)

    def _create_mutex(self, *_args):
        return self.handle

    def _close_handle(self, handle):
        self.closed.append(handle)
        return True


def install_fake_kernel32(monkeypatch, kernel32: FakeKernel32) -> None:
    class FakeWindll:
        pass

    fake_windll = FakeWindll()
    fake_windll.kernel32 = kernel32
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    monkeypatch.setattr(desktop.ctypes, "windll", fake_windll, raising=False)


def test_single_instance_guard_detects_existing_and_releases(monkeypatch):
    existing_kernel = FakeKernel32(handle=1234, last_error=desktop.ERROR_ALREADY_EXISTS)
    install_fake_kernel32(monkeypatch, existing_kernel)
    guard = desktop.SingleInstanceGuard()
    assert guard.acquire() is False
    assert guard.already_running is True
    assert guard.handle is None
    assert existing_kernel.closed == [1234]

    primary_kernel = FakeKernel32(handle=5678, last_error=0)
    install_fake_kernel32(monkeypatch, primary_kernel)
    primary = desktop.SingleInstanceGuard()
    assert primary.acquire() is True
    assert primary.already_running is False
    assert primary.handle == 5678
    primary.release()
    assert primary.handle is None
    assert primary_kernel.closed == [5678]


def test_notify_existing_instance_posts_wakeup(monkeypatch):
    captured: list[tuple[str, float]] = []

    def fake_post(url: str, timeout: float = 0.0) -> httpx.Response:
        captured.append((url, timeout))
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(desktop.httpx, "post", fake_post)
    assert desktop.notify_existing_instance("http://127.0.0.1:18420/") is True
    assert captured == [
        ("http://127.0.0.1:18420/api/desktop/wakeup", desktop.WAKEUP_TIMEOUT_S)
    ]

    def broken_post(url: str, timeout: float = 0.0) -> httpx.Response:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(desktop.httpx, "post", broken_post)
    assert desktop.notify_existing_instance("http://127.0.0.1:18420") is False


def test_main_exits_after_wakeup_when_already_running(monkeypatch):
    events: list[str] = []

    class FakeGuard:
        def acquire(self) -> bool:
            events.append("acquire")
            return False

        def release(self) -> None:
            events.append("release")

    class ForbiddenShell:
        def __init__(self, *args, **kwargs):
            raise AssertionError("已有实例时不应创建桌面壳")

    monkeypatch.setattr(desktop, "SingleInstanceGuard", lambda: FakeGuard())
    monkeypatch.setattr(
        desktop,
        "notify_existing_instance",
        lambda base_url: events.append(f"wakeup:{base_url}") or True,
    )
    monkeypatch.setattr(desktop, "DesktopShell", ForbiddenShell)
    monkeypatch.setattr(
        desktop,
        "load_config",
        lambda: {"server": {"host": "127.0.0.1", "port": 18420}},
    )

    desktop.main([])

    assert events == ["acquire", "wakeup:http://127.0.0.1:18420"]


def test_main_starts_minimized_and_releases_mutex(monkeypatch):
    events: list[object] = []

    class FakeGuard:
        def acquire(self) -> bool:
            events.append("acquire")
            return True

        def release(self) -> None:
            events.append("release")

    class FakeShell:
        def __init__(self, minimized: bool = False) -> None:
            events.append(("shell", minimized))

        def run(self) -> None:
            events.append("run")

    monkeypatch.setattr(desktop, "SingleInstanceGuard", lambda: FakeGuard())
    monkeypatch.setattr(desktop, "DesktopShell", FakeShell)
    monkeypatch.setattr(desktop, "notify_existing_instance", lambda base_url: False)
    monkeypatch.setattr(
        desktop,
        "load_config",
        lambda: {"server": {"host": "127.0.0.1", "port": 18420}},
    )

    desktop.main(["--minimized"])

    assert events == ["acquire", ("shell", True), "run", "release"]


def test_wakeup_route_and_show_main_window(isolated_db, client, monkeypatch):
    class FakeShell:
        def __init__(self) -> None:
            self.calls = 0

        def show_main_window(self) -> bool:
            self.calls += 1
            return True

    monkeypatch.setattr(desktop, "_active_shell", None)
    no_shell = client.post("/api/desktop/wakeup")
    assert no_shell.status_code == 200
    assert no_shell.json()["ok"] is False

    shell = FakeShell()
    monkeypatch.setattr(desktop, "_active_shell", shell)
    response = client.post("/api/desktop/wakeup")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "shown": True}
    assert shell.calls == 1

    created: list[str] = []

    class FakeWindow:
        def show(self) -> None:
            created.append("show")

        def restore(self) -> None:
            created.append("restore")

    instance = desktop.DesktopShell.__new__(desktop.DesktopShell)
    instance._main_window = FakeWindow()
    instance._quitting = False
    instance._main_visible = False
    instance._bring_main_to_front = lambda: created.append("front")
    assert instance.show_main_window() is True
    assert instance._main_visible is True
    assert created == ["show", "restore", "front"]

    instance._quitting = True
    assert instance.show_main_window() is False

from __future__ import annotations

import asyncio
import json
from datetime import date

import httpx
import pytest

from backend import db, llm_client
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
    provider: str = "searxng",
    endpoint: str = "http://searx.test/search",
    api_key: str = "",
    fetch_timeout_s: float = 0.05,
    max_fetch_pages: int = 5,
    channels: dict | None = None,
) -> dict:
    if channels is None:
        channels = {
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
                "include_domains": ["arxiv.org", "en.wikipedia.org"],
                "exclude_domains": [],
            },
        }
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
            "provider": provider,
            "endpoint": endpoint,
            "api_key": api_key,
            "proxy": "",
            "fetch_timeout_s": fetch_timeout_s,
            "max_fetch_pages": max_fetch_pages,
            "channels": channels,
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


def searx_payload(results: list[dict]) -> httpx.Response:
    return httpx.Response(200, json={"results": results})


def run_with_async_client(handler, coro_factory):
    async def runner():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await coro_factory(client)

    return asyncio.run(runner())


def test_config_contains_slice8_web_search_section():
    from backend.config import load_config

    cfg = load_config()
    web_cfg = cfg["web_search"]
    assert web_cfg["enabled"] is True
    assert web_cfg["provider"] == "tavily"
    assert web_cfg["api_key"] == "${TOPPAGE_SEARCH_KEY}"
    assert web_cfg["fetch_timeout_s"] == 3.0
    assert web_cfg["max_fetch_pages"] == 5
    channels = web_cfg["channels"]
    assert set(channels) == {"default", "tech", "deep_read"}
    assert channels["default"]["label"] == "通用过滤"
    assert channels["default"]["rewrite_en"] is False
    assert "csdn.net" in channels["default"]["exclude_domains"]
    assert channels["tech"]["rewrite_en"] is True
    assert "github.com" in channels["tech"]["include_domains"]
    assert "arxiv.org" in channels["deep_read"]["include_domains"]


def test_channel_domain_filtering_and_dedupe():
    channel = {
        "include_domains": ["github.com"],
        "exclude_domains": ["csdn.net"],
    }
    results = [
        {"title": "gh", "url": "https://github.com/a/b", "domain": "github.com"},
        {"title": "sub", "url": "https://gist.github.com/x", "domain": "gist.github.com"},
        {"title": "dup", "url": "https://github.com/a/b/", "domain": "github.com"},
        {"title": "other", "url": "https://example.com/x", "domain": "example.com"},
    ]
    filtered = web_search.filter_results(results, channel)
    assert [item["title"] for item in filtered] == ["gh", "sub"]

    exclude_channel = {
        "include_domains": [],
        "exclude_domains": ["csdn.net", "baijiahao.baidu.com"],
    }
    mixed = [
        {"title": "csdn", "url": "https://blog.csdn.net/post/1", "domain": "blog.csdn.net"},
        {"title": "baijia", "url": "https://baijiahao.baidu.com/s?id=1", "domain": "baijiahao.baidu.com"},
        {"title": "ok", "url": "https://docs.python.org/3/", "domain": "docs.python.org"},
    ]
    assert [item["title"] for item in web_search.filter_results(mixed, exclude_channel)] == ["ok"]


def test_provider_adapters_return_standard_results(tmp_path):
    config = make_config(tmp_path, fast_key="")
    captured: list[httpx.Request] = []

    def searx_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        assert request.method == "GET"
        assert str(request.url).startswith("http://searx.test/search")
        assert request.url.params["format"] == "json"
        return searx_payload(
            [
                {
                    "title": "GitHub Issue",
                    "url": "https://github.com/org/repo/issues/1",
                    "content": "fix timeout bug",
                },
                {
                    "title": "CSDN 垃圾文",
                    "url": "https://blog.csdn.net/u/article/details/1",
                    "content": "spam",
                },
            ]
        )

    searx_result = run_with_async_client(
        searx_handler,
        lambda client: web_search.search(
            "asyncio timeout",
            mode="fast",
            channel="default",
            config=config,
            http_client=client,
        ),
    )
    assert searx_result["provider"] == "searxng"
    assert searx_result["degraded_no_llm"] is True
    assert [s["domain"] for s in searx_result["sources"]] == ["github.com"]
    assert searx_result["sources"][0]["title"] == "GitHub Issue"
    assert searx_result["sources"][0]["snippet"] == "fix timeout bug"
    assert searx_result["sources"][0]["index"] == 1

    tavily_config = make_config(
        tmp_path, fast_key="", provider="tavily", endpoint="", api_key="tv-key"
    )

    def tavily_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.tavily.com/search"
        assert request.headers["authorization"] == "Bearer tv-key"
        body = json.loads(request.content.decode("utf-8"))
        assert body["query"] == "tavily query"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Tavily Hit",
                        "url": "https://docs.python.org/3/library/asyncio.html",
                        "content": "tavily snippet",
                    }
                ]
            },
        )

    tavily_result = run_with_async_client(
        tavily_handler,
        lambda client: web_search.search(
            "tavily query",
            mode="fast",
            channel="default",
            config=tavily_config,
            http_client=client,
        ),
    )
    assert tavily_result["sources"][0]["title"] == "Tavily Hit"
    assert tavily_result["sources"][0]["snippet"] == "tavily snippet"
    assert tavily_result["sources"][0]["domain"] == "docs.python.org"

    serper_config = make_config(
        tmp_path, fast_key="", provider="serper", endpoint="", api_key="sp-key"
    )

    def serper_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://google.serper.dev/search"
        assert request.headers["x-api-key"] == "sp-key"
        return httpx.Response(
            200,
            json={
                "organic": [
                    {
                        "title": "Serper Hit",
                        "link": "https://stackoverflow.com/questions/1",
                        "snippet": "serper snippet",
                    }
                ]
            },
        )

    serper_result = run_with_async_client(
        serper_handler,
        lambda client: web_search.search(
            "serper query",
            mode="fast",
            channel="default",
            config=serper_config,
            http_client=client,
        ),
    )
    assert serper_result["sources"][0]["title"] == "Serper Hit"
    assert serper_result["sources"][0]["url"] == "https://stackoverflow.com/questions/1"

    brave_config = make_config(
        tmp_path, fast_key="", provider="brave", endpoint="", api_key="br-key"
    )

    def brave_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).startswith("https://api.search.brave.com/res/v1/web/search")
        assert request.headers["x-subscription-token"] == "br-key"
        return httpx.Response(
            200,
            json={
                "web": {
                    "results": [
                        {
                            "title": "Brave Hit",
                            "url": "https://en.wikipedia.org/wiki/Python",
                            "description": "brave snippet",
                        }
                    ]
                }
            },
        )

    brave_result = run_with_async_client(
        brave_handler,
        lambda client: web_search.search(
            "brave query",
            mode="fast",
            channel="default",
            config=brave_config,
            http_client=client,
        ),
    )
    assert brave_result["sources"][0]["title"] == "Brave Hit"
    assert brave_result["sources"][0]["snippet"] == "brave snippet"


def test_cross_language_rewrite_and_fast_synthesis(tmp_path):
    config = make_config(tmp_path, fast_key="fast-key")
    seen_queries: list[str] = []
    llm_calls: list[str] = []

    async def search_handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params["q"]
        seen_queries.append(query)
        if query == "如何排查 asyncio 超时":
            return searx_payload([])
        return searx_payload(
            [
                {
                    "title": f"Result for {query}",
                    "url": "https://github.com/python/cpython/issues/1",
                    "content": "asyncio timeout details",
                }
            ]
        )

    def llm_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        system = payload["messages"][0]["content"]
        llm_calls.append(system)
        if "translator" in system:
            return llm_response("1. asyncio timeout troubleshooting\n2. python asyncio gather timeout")
        return llm_response("精炼回答，引用来源 [1]。")

    llm_http = httpx.Client(transport=httpx.MockTransport(llm_handler))
    try:
        result = run_with_async_client(
            search_handler,
            lambda client: web_search.search(
                "如何排查 asyncio 超时",
                mode="fast",
                channel="tech",
                config=config,
                http_client=client,
                llm_http_client=llm_http,
            ),
        )
    finally:
        llm_http.close()

    assert result["rewritten_queries"] == [
        "asyncio timeout troubleshooting",
        "python asyncio gather timeout",
    ]
    assert seen_queries == [
        "如何排查 asyncio 超时",
        "asyncio timeout troubleshooting",
        "python asyncio gather timeout",
    ]
    assert len(llm_calls) == 2
    assert "translator" in llm_calls[0]
    assert result["degraded_no_llm"] is False
    assert result["answer"] == "精炼回答，引用来源 [1]。"
    assert result["sources"][0]["domain"] == "github.com"
    assert result["sources"][0]["url"] == "https://github.com/python/cpython/issues/1"


def test_deep_mode_fetches_concurrently_and_falls_back_on_timeout(
    tmp_path,
    monkeypatch,
):
    config = make_config(
        tmp_path,
        fast_key="fast-key",
        fetch_timeout_s=0.05,
        max_fetch_pages=2,
    )
    active = 0
    max_active = 0
    llm_user_contents: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, max_active
        if request.url.path == "/search":
            return searx_payload(
                [
                    {
                        "title": "Good Page",
                        "url": "https://good.test/article",
                        "content": "good snippet",
                    },
                    {
                        "title": "Slow Page",
                        "url": "https://slow.test/article",
                        "content": "slow fallback snippet",
                    },
                ]
            )
        active += 1
        max_active = max(max_active, active)
        try:
            if request.url.host == "good.test":
                await asyncio.sleep(0.01)
                return httpx.Response(
                    200,
                    text="<html><body><article>GOOD_HTML_MARKER</article></body></html>",
                )
            await asyncio.sleep(1.0)
            return httpx.Response(200, text="<html><body>too late</body></html>")
        finally:
            active -= 1

    def fake_extract(html: str) -> str | None:
        if "GOOD_HTML_MARKER" in html:
            return "这是从正文抽取的完整内容"
        return None

    monkeypatch.setattr(web_search.trafilatura, "extract", fake_extract)

    def llm_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        system = payload["messages"][0]["content"]
        llm_user_contents.append(payload["messages"][1]["content"])
        if "深度调研" in system:
            return llm_response("# 深度报告\n\n核心结论 [1][2]\n\n## 参考链接\n- https://good.test/article")
        return llm_response("极速回答 [1][2]")

    llm_http = httpx.Client(transport=httpx.MockTransport(llm_handler))
    try:
        fast_result = run_with_async_client(
            handler,
            lambda client: web_search.search(
                "测试查询",
                mode="fast",
                channel="default",
                config=config,
                http_client=client,
                llm_http_client=llm_http,
            ),
        )
        deep_result = run_with_async_client(
            handler,
            lambda client: web_search.search(
                "测试查询",
                mode="deep",
                channel="default",
                config=config,
                http_client=client,
                llm_http_client=llm_http,
            ),
        )
    finally:
        llm_http.close()

    assert fast_result["answer"] == "极速回答 [1][2]"
    assert all(source["fetched"] is False for source in fast_result["sources"])
    assert "正文抽取" not in llm_user_contents[0]

    assert deep_result["answer"].startswith("# 深度报告")
    good, slow = deep_result["sources"]
    assert good["fetched"] is True
    assert good["excerpt"] == "这是从正文抽取的完整内容"
    assert slow["fetched"] is False
    assert slow["excerpt"] == "slow fallback snippet"
    assert max_active >= 2
    assert "这是从正文抽取的完整内容" in llm_user_contents[1]
    assert "slow fallback snippet" in llm_user_contents[1]


def test_no_llm_key_degrades_for_fast_and_deep(tmp_path, monkeypatch):
    config = make_config(tmp_path, fast_key="")
    llm_called = False

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return searx_payload(
                [
                    {
                        "title": "Docs",
                        "url": "https://docs.python.org/3/",
                        "content": "python docs snippet",
                    }
                ]
            )
        return httpx.Response(200, text="<html><body>FULL_BODY</body></html>")

    def fake_extract(html: str) -> str | None:
        return "抓取到的正文摘录内容"

    monkeypatch.setattr(web_search.trafilatura, "extract", fake_extract)

    def llm_handler(request: httpx.Request) -> httpx.Response:
        nonlocal llm_called
        llm_called = True
        return llm_response("不应调用")

    llm_http = httpx.Client(transport=httpx.MockTransport(llm_handler))
    try:
        fast_result = run_with_async_client(
            handler,
            lambda client: web_search.search(
                "python docs",
                mode="fast",
                channel="default",
                config=config,
                http_client=client,
                llm_http_client=llm_http,
            ),
        )
        deep_result = run_with_async_client(
            handler,
            lambda client: web_search.search(
                "python docs",
                mode="deep",
                channel="default",
                config=config,
                http_client=client,
                llm_http_client=llm_http,
            ),
        )
    finally:
        llm_http.close()

    assert llm_called is False
    assert fast_result["degraded_no_llm"] is True
    assert "未配置 fast_text" in fast_result["answer"]
    assert "python docs snippet" in fast_result["answer"]
    assert fast_result["sources"][0]["url"] == "https://docs.python.org/3/"

    assert deep_result["degraded_no_llm"] is True
    assert deep_result["sources"][0]["fetched"] is True
    assert "抓取到的正文摘录内容" in deep_result["answer"]
    assert "https://docs.python.org/3/" in deep_result["answer"]


def test_web_search_api_auto_save_and_save_report_searchable(
    isolated_db,
    tmp_path,
    client,
    monkeypatch,
):
    config = make_config(tmp_path, fast_key="")
    monkeypatch.setattr(knowledge_router, "load_config", lambda: config)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return searx_payload(
                [
                    {
                        "title": "量子纠缠研究",
                        "url": "https://arxiv.org/abs/1234.5678",
                        "content": "量子纠缠 实验 结论 摘要",
                    }
                ]
            )
        return httpx.Response(200, text="<html><body>page</body></html>")

    def fake_create_async_client(proxy: str = "") -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(web_search, "create_async_client", fake_create_async_client)

    channels_response = client.get("/api/web/channels")
    assert channels_response.status_code == 200
    channels_payload = channels_response.json()
    assert channels_payload["enabled"] is True
    assert channels_payload["provider"] == "searxng"
    assert channels_payload["provider_configured"] is True
    assert channels_payload["llm_configured"] is False
    assert [item["name"] for item in channels_payload["channels"]] == [
        "default",
        "tech",
        "deep_read",
    ]
    assert "api_key" not in json.dumps(channels_payload)

    search_response = client.post(
        "/api/web/search",
        json={
            "query": "量子纠缠 实验",
            "mode": "fast",
            "channel": "default",
            "auto_save": True,
        },
    )
    assert search_response.status_code == 200
    payload = search_response.json()
    assert payload["degraded_no_llm"] is True
    assert payload["saved"] is not None
    saved = payload["saved"]
    assert saved["doc_type"] == "web_report"
    report_path = tmp_path / "reports" / saved["filename"]
    assert report_path.is_file()
    assert saved["filename"].startswith(date.today().isoformat())
    assert saved["filename"].endswith(".md")

    docs = client.get("/api/knowledge/docs", params={"doc_type": "web_report"}).json()
    assert len(docs) == 1
    assert docs[0]["id"] == saved["doc_id"]

    found = client.get("/api/search", params={"q": "量子纠缠"}).json()
    doc_hits = [item for item in found["results"] if item["entity_type"] == "doc_chunk"]
    assert doc_hits
    assert doc_hits[0]["doc_id"] == saved["doc_id"]
    assert doc_hits[0]["locator"]

    save_response = client.post(
        "/api/knowledge/save-report",
        json={
            "title": "手工沉淀报告",
            "query": "手工沉淀",
            "content": "这是手工保存的调研报告正文，包含独特标记 星际航行指南。",
            "mode": "deep",
            "channel": "default",
            "sources": [
                {
                    "index": 1,
                    "title": "来源",
                    "url": "https://example.com/a",
                    "domain": "example.com",
                }
            ],
        },
    )
    assert save_response.status_code == 200
    manual_saved = save_response.json()
    assert manual_saved["ok"] is True
    assert (tmp_path / "reports" / manual_saved["filename"]).is_file()
    manual_found = client.get("/api/search", params={"q": "星际航行指南"}).json()
    manual_hits = [
        item for item in manual_found["results"] if item["entity_type"] == "doc_chunk"
    ]
    assert manual_hits
    assert manual_hits[0]["doc_id"] == manual_saved["doc_id"]

    empty_report = client.post(
        "/api/knowledge/save-report",
        json={"title": "空报告", "content": "   "},
    )
    assert empty_report.status_code == 400


def test_web_search_api_validation_and_disabled(
    isolated_db,
    tmp_path,
    client,
    monkeypatch,
):
    config = make_config(tmp_path, fast_key="")
    monkeypatch.setattr(knowledge_router, "load_config", lambda: config)

    assert (
        client.post("/api/web/search", json={"query": "   "}).status_code == 400
    )
    assert (
        client.post(
            "/api/web/search",
            json={"query": "hello", "mode": "bogus"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/web/search",
            json={"query": "hello", "channel": "missing"},
        ).status_code
        == 400
    )

    disabled_config = make_config(tmp_path, fast_key="")
    disabled_config["web_search"]["enabled"] = False
    monkeypatch.setattr(knowledge_router, "load_config", lambda: disabled_config)
    disabled = client.post("/api/web/search", json={"query": "hello"})
    assert disabled.status_code == 400
    assert "关闭" in disabled.json()["detail"]

    no_key_config = make_config(
        tmp_path,
        fast_key="",
        provider="tavily",
        api_key="",
    )
    monkeypatch.setattr(knowledge_router, "load_config", lambda: no_key_config)
    no_key = client.post("/api/web/search", json={"query": "hello"})
    assert no_key.status_code == 400
    assert "API Key" in no_key.json()["detail"]

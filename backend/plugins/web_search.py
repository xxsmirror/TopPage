from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import trafilatura

from .. import db, llm_client
from ..config import load_config
from ..utils import normalize_path, now_iso
from . import doc_indexer

logger = logging.getLogger("toppage.web_search")

PROVIDERS = ("searxng", "tavily", "serper", "brave")
PROVIDER_ENDPOINTS = {
    "searxng": "",
    "tavily": "https://api.tavily.com/search",
    "serper": "https://google.serper.dev/search",
    "brave": "https://api.search.brave.com/res/v1/web/search",
}
MODES = ("fast", "deep")
COMPARE_MIN_URLS = 2
COMPARE_MAX_URLS = 5
DEFAULT_FETCH_TIMEOUT_S = 3.0
DEFAULT_MAX_FETCH_PAGES = 5
SEARCH_TIMEOUT_S = 15.0
MAX_RESULTS = 8
MAX_EXCERPT_CHARS = 6000
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
BROWSER_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}
CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")
LIST_MARKER_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)、:])\s*")

FAST_SYSTEM_PROMPT = (
    "你是 TopPage 的信息检索助手。请仅基于给定的编号来源，用中文给出精炼、可直接执行的回答。"
    "引用来源时必须在句末标注 [1]、[2] 这样的角标，禁止编造来源中不存在的信息。输出 Markdown。"
)
DEEP_SYSTEM_PROMPT = (
    "你是 TopPage 的深度调研助手。请综合给定的编号网页正文，用中文输出结构化 Markdown 报告，"
    "包含「核心结论」「关键要点」「参考链接」等小节；正文中引用来源时使用 [1][2] 角标，"
    "「参考链接」中列出全部来源的完整 URL，禁止编造正文中不存在的事实。"
)
COMPARE_SYSTEM_PROMPT = (
    "你是 TopPage 的多网页横向对比助手。请仅基于给定的编号网页正文，用中文输出标准 Markdown 横向对比表"
    "（首列为对比维度，其余各列对应来源 [1][2]），随后给出「关键分歧」与「结论要点」小节；"
    "若某页抓取失败需在表中注明「抓取失败」，禁止编造正文中不存在的信息。"
)


class WebSearchError(Exception):
    """联网搜索可预期的业务/上游异常（消息不含任何 API Key）。"""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _default_channels() -> dict[str, dict[str, Any]]:
    return {
        "default": {
            "name": "default",
            "label": "通用过滤",
            "rewrite_en": False,
            "include_domains": [],
            "exclude_domains": ["csdn.net", "baijiahao.baidu.com", "360doc.com"],
        }
    }


def get_web_search_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = config if config is not None else load_config()
    wcfg = cfg.get("web_search", {}) or {}
    llm_cfg = cfg.get("llm", {}) or {}
    proxy = str(wcfg.get("proxy") or "").strip() or str(llm_cfg.get("proxy") or "").strip()
    try:
        fetch_timeout_s = float(wcfg.get("fetch_timeout_s", DEFAULT_FETCH_TIMEOUT_S))
    except (TypeError, ValueError):
        fetch_timeout_s = DEFAULT_FETCH_TIMEOUT_S
    if fetch_timeout_s <= 0:
        fetch_timeout_s = DEFAULT_FETCH_TIMEOUT_S
    try:
        max_fetch_pages = int(wcfg.get("max_fetch_pages", DEFAULT_MAX_FETCH_PAGES))
    except (TypeError, ValueError):
        max_fetch_pages = DEFAULT_MAX_FETCH_PAGES
    max_fetch_pages = max(1, max_fetch_pages)

    channels: dict[str, dict[str, Any]] = {}
    raw_channels = wcfg.get("channels") or {}
    if isinstance(raw_channels, dict):
        for name, raw in raw_channels.items():
            if not isinstance(raw, dict):
                continue
            channels[str(name)] = {
                "name": str(name),
                "label": str(raw.get("label") or name),
                "rewrite_en": bool(raw.get("rewrite_en", False)),
                "include_domains": [
                    str(domain).strip().lower()
                    for domain in (raw.get("include_domains") or [])
                    if str(domain).strip()
                ],
                "exclude_domains": [
                    str(domain).strip().lower()
                    for domain in (raw.get("exclude_domains") or [])
                    if str(domain).strip()
                ],
            }
    if not channels:
        channels = _default_channels()

    return {
        "enabled": bool(wcfg.get("enabled", True)),
        "provider": str(wcfg.get("provider") or "tavily").strip().lower(),
        "endpoint": str(wcfg.get("endpoint") or "").strip(),
        "api_key": llm_client.resolve_env_value(wcfg.get("api_key", "")).strip(),
        "proxy": proxy,
        "fetch_timeout_s": fetch_timeout_s,
        "max_fetch_pages": max_fetch_pages,
        "channels": channels,
    }


def provider_configured(cfg: dict[str, Any]) -> bool:
    provider = cfg.get("provider")
    if provider == "searxng":
        return bool(cfg.get("endpoint"))
    if provider in PROVIDERS:
        return bool(cfg.get("api_key"))
    return False


def is_llm_configured(config: dict[str, Any] | None = None) -> bool:
    try:
        return bool(llm_client.get_pool_config("fast_text", config)["configured"])
    except llm_client.LLMConfigError:
        return False


def extract_domain(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _domain_matches(domain: str, pattern: str) -> bool:
    target = pattern.lower().strip().lstrip(".")
    if target.startswith("www."):
        target = target[4:]
    if not target or not domain:
        return False
    return domain == target or domain.endswith(f".{target}")


def filter_results(
    results: list[dict[str, Any]],
    channel: dict[str, Any],
) -> list[dict[str, Any]]:
    """按频道黑白名单过滤并按 URL 去重。"""
    include = channel.get("include_domains") or []
    exclude = channel.get("exclude_domains") or []
    filtered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in results:
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        domain = str(item.get("domain") or extract_domain(url)).lower()
        if include and not any(_domain_matches(domain, pattern) for pattern in include):
            continue
        if exclude and any(_domain_matches(domain, pattern) for pattern in exclude):
            continue
        key = url.rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        normalized = dict(item)
        normalized["domain"] = domain
        filtered.append(normalized)
    return filtered


def _normalize_result(
    raw_title: Any,
    raw_url: Any,
    raw_snippet: Any,
) -> dict[str, str] | None:
    url = str(raw_url or "").strip()
    if not url.startswith(("http://", "https://")):
        return None
    domain = extract_domain(url)
    if not domain:
        return None
    title = " ".join(str(raw_title or "").split()) or domain
    snippet = " ".join(str(raw_snippet or "").split())
    return {"title": title, "url": url, "snippet": snippet, "domain": domain}


def _parse_provider_items(provider: str, items: Any) -> list[dict[str, str]]:
    if not isinstance(items, list):
        return []
    parsed: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if provider == "searxng":
            raw = (item.get("title"), item.get("url"), item.get("content") or item.get("snippet"))
        elif provider == "tavily":
            raw = (item.get("title"), item.get("url"), item.get("content"))
        elif provider == "serper":
            raw = (item.get("title"), item.get("link"), item.get("snippet"))
        else:  # brave
            raw = (item.get("title"), item.get("url"), item.get("description"))
        normalized = _normalize_result(*raw)
        if normalized is not None:
            parsed.append(normalized)
    return parsed


async def _provider_search(
    client: httpx.AsyncClient,
    cfg: dict[str, Any],
    query: str,
) -> list[dict[str, str]]:
    provider = cfg["provider"]
    if provider not in PROVIDERS:
        raise WebSearchError(f"不支持的联网搜索 provider: {provider}")
    api_key = cfg["api_key"]
    endpoint = cfg["endpoint"] or PROVIDER_ENDPOINTS[provider]
    if provider == "searxng":
        if not endpoint:
            raise WebSearchError(
                "searxng 需要在 config.yaml 的 web_search.endpoint 中填写检索地址"
            )
        response = await client.get(
            endpoint,
            params={"q": query, "format": "json"},
            timeout=SEARCH_TIMEOUT_S,
        )
    elif provider == "tavily":
        if not api_key:
            raise WebSearchError(
                "未配置联网搜索 API Key：请在 config.yaml 的 web_search.api_key 中填写，"
                "或设置环境变量 TOPPAGE_SEARCH_KEY"
            )
        response = await client.post(
            endpoint,
            json={
                "api_key": api_key,
                "query": query,
                "max_results": MAX_RESULTS,
                "search_depth": "basic",
            },
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            timeout=SEARCH_TIMEOUT_S,
        )
    elif provider == "serper":
        if not api_key:
            raise WebSearchError(
                "未配置联网搜索 API Key：请在 config.yaml 的 web_search.api_key 中填写，"
                "或设置环境变量 TOPPAGE_SEARCH_KEY"
            )
        response = await client.post(
            endpoint,
            json={"q": query, "num": MAX_RESULTS},
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            timeout=SEARCH_TIMEOUT_S,
        )
    else:  # brave
        if not api_key:
            raise WebSearchError(
                "未配置联网搜索 API Key：请在 config.yaml 的 web_search.api_key 中填写，"
                "或设置环境变量 TOPPAGE_SEARCH_KEY"
            )
        response = await client.get(
            endpoint,
            params={"q": query, "count": MAX_RESULTS},
            headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
            timeout=SEARCH_TIMEOUT_S,
        )

    if response.status_code >= 400:
        raise WebSearchError(
            f"检索服务（{provider}）返回 HTTP {response.status_code}，请检查 provider 与 Key 配置",
            status_code=502,
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise WebSearchError(
            f"检索服务（{provider}）返回了无法解析的响应",
            status_code=502,
        ) from exc
    if not isinstance(data, dict):
        return []
    if provider == "searxng":
        items = data.get("results", [])
    elif provider == "tavily":
        items = data.get("results", [])
    elif provider == "serper":
        items = data.get("organic", [])
    else:
        web = data.get("web") or {}
        items = web.get("results", []) if isinstance(web, dict) else []
    return _parse_provider_items(provider, items)


def create_async_client(proxy: str = "") -> httpx.AsyncClient:
    kwargs: dict[str, Any] = {
        "timeout": SEARCH_TIMEOUT_S,
        "headers": dict(BROWSER_HEADERS),
    }
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.AsyncClient(**kwargs)


def _http_error_message(status_code: int) -> str:
    if status_code == 429:
        return "HTTP 429（目标站点限流，可稍后重试或切换代理节点）"
    return f"HTTP {status_code}"


def _rewrite_queries(
    query: str,
    channel: dict[str, Any],
    config: dict[str, Any] | None,
    llm_http_client: Any = None,
) -> list[str]:
    """当频道开启 rewrite_en 且 fast_text 可用时，把中文提问改写为 1~2 条英文检索词。"""
    if not channel.get("rewrite_en") or not CHINESE_RE.search(query):
        return []
    if not is_llm_configured(config):
        return []
    messages = [
        {
            "role": "system",
            "content": (
                "You are a search query translator. Translate the user's Chinese question "
                "into 1-2 concise, idiomatic English web search queries that preserve the "
                "original intent. Output only the queries, one per line, without numbering "
                "or extra explanation."
            ),
        },
        {"role": "user", "content": query},
    ]
    try:
        content = llm_client.call_chat_completion(
            "fast_text",
            messages,
            config=config,
            client=llm_http_client,
            temperature=0.0,
            max_tokens=128,
        )
    except llm_client.LLMError as exc:
        logger.warning("跨语言改写失败，回退原始检索词：%s", exc)
        return []
    queries: list[str] = []
    for line in (content or "").splitlines():
        cleaned = LIST_MARKER_RE.sub("", line).strip().strip("\"'")
        if cleaned and cleaned.lower() not in {item.lower() for item in queries}:
            queries.append(cleaned)
    return queries[:2]


def _format_sources_for_llm(
    sources: list[dict[str, Any]],
    *,
    use_excerpt: bool,
) -> str:
    blocks: list[str] = []
    for source in sources:
        body = source.get("excerpt") if use_excerpt else source.get("snippet")
        if not body:
            body = source.get("snippet") or source.get("excerpt") or "（无正文）"
        blocks.append(
            f"[{source['index']}] {source['title']}\n"
            f"URL: {source['url']}\n"
            f"内容: {body}"
        )
    return "\n\n".join(blocks)


def _degraded_markdown(query: str, sources: list[dict[str, Any]]) -> str:
    lines = [
        f"## {query}",
        "",
        "> 未配置 fast_text 模型 API Key，已跳过 AI 综合，直接返回清洗后的来源摘录。",
        "",
        "### 来源摘录",
        "",
    ]
    if not sources:
        lines.append("未检索到符合当前频道过滤条件的来源。")
        return "\n".join(lines).strip()
    for source in sources:
        body = source.get("excerpt") or source.get("snippet") or "（无摘要）"
        lines.extend(
            [
                f"### [{source['index']}] {source['title']}",
                f"- 链接: {source['url']}",
                f"- 来源: {source['domain']}",
                "",
                body,
                "",
            ]
        )
    return "\n".join(lines).strip()


def _synthesize(
    mode: str,
    query: str,
    sources: list[dict[str, Any]],
    config: dict[str, Any] | None,
    llm_http_client: Any = None,
) -> str:
    system_prompt = DEEP_SYSTEM_PROMPT if mode == "deep" else FAST_SYSTEM_PROMPT
    context = _format_sources_for_llm(sources, use_excerpt=(mode == "deep"))
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": f"问题：{query}\n\n来源：\n{context}"},
    ]
    return llm_client.call_chat_completion(
        "fast_text",
        messages,
        config=config,
        client=llm_http_client,
        temperature=0.0,
        max_tokens=2048 if mode == "deep" else 1024,
    )


async def _fetch_page_excerpt(
    client: httpx.AsyncClient,
    source: dict[str, Any],
    timeout_s: float,
) -> dict[str, Any]:
    """抓取单页并用 trafilatura 抽取正文；超时/失败/空正文自动回退搜索摘要。"""
    url = source["url"]
    fallback = {
        **source,
        "fetched": False,
        "excerpt": source.get("snippet") or "",
    }
    try:
        response = await asyncio.wait_for(
            client.get(
                url,
                follow_redirects=True,
                timeout=timeout_s,
                headers=dict(BROWSER_HEADERS),
            ),
            timeout=timeout_s,
        )
    except Exception as exc:  # 超时、DNS、TLS、Cloudflare 等统一降级
        logger.info("网页抓取失败，回退摘要 %s: %s", url, type(exc).__name__)
        return fallback
    if response.status_code >= 400:
        fallback["error"] = _http_error_message(response.status_code)
        return fallback
    html = response.text or ""
    try:
        extracted = await asyncio.to_thread(trafilatura.extract, html)
    except Exception as exc:
        logger.info("正文抽取失败，回退摘要 %s: %s", url, type(exc).__name__)
        return fallback
    text = (extracted or "").strip()
    if not text:
        return fallback
    return {**source, "fetched": True, "excerpt": text[:MAX_EXCERPT_CHARS]}


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", text.strip(), flags=re.UNICODE)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-_")
    return cleaned[:48] or "report"


def save_report(
    *,
    title: str = "",
    content: str,
    query: str = "",
    mode: str = "fast",
    channel: str = "default",
    sources: list[dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """把调研结果落盘为 data/reports/YYYY-MM-DD_<slug>.md 并索引进知识库。"""
    body_text = (content or "").strip()
    if not body_text:
        raise WebSearchError("报告内容不能为空")
    final_title = (title or query or "联网调研报告").strip()[:80] or "联网调研报告"
    knowledge_cfg = doc_indexer.get_knowledge_config(config)
    reports_dir = doc_indexer.get_reports_dir(config)
    reports_dir.mkdir(parents=True, exist_ok=True)

    stamp = date.today().isoformat()
    slug = _slugify(final_title)
    report_path = reports_dir / f"{stamp}_{slug}.md"
    suffix = 2
    while report_path.exists():
        report_path = reports_dir / f"{stamp}_{slug}-{suffix}.md"
        suffix += 1

    markdown = body_text if body_text.lstrip().startswith("# ") else f"# {final_title}\n\n{body_text}"
    if not markdown.endswith("\n"):
        markdown += "\n"
    report_path.write_text(markdown, encoding="utf-8")

    source_meta = {
        "query": query,
        "mode": mode,
        "channel": channel,
        "sources": [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "domain": item.get("domain", ""),
            }
            for item in (sources or [])
            if isinstance(item, dict)
        ],
        "generated_at": now_iso(),
    }
    db.init_db(db_path)
    with db.session(db_path) as conn:
        with db.transaction(conn):
            doc_id, chunk_count = doc_indexer.index_generated_doc(
                conn,
                report_path,
                "web_report",
                final_title,
                markdown,
                source_meta,
                chunk_size=knowledge_cfg["chunk_size"],
            )
    return {
        "ok": True,
        "doc_id": doc_id,
        "doc_type": "web_report",
        "title": final_title,
        "path": normalize_path(report_path),
        "filename": report_path.name,
        "chunk_count": chunk_count,
        "file_size": report_path.stat().st_size,
    }


async def search(
    query: str,
    *,
    mode: str = "fast",
    channel: str = "default",
    auto_save: bool = False,
    config: dict[str, Any] | None = None,
    http_client: httpx.AsyncClient | None = None,
    llm_http_client: Any = None,
) -> dict[str, Any]:
    started_at = time.perf_counter()
    text_query = (query or "").strip()
    if not text_query:
        raise WebSearchError("搜索问题不能为空")
    normalized_mode = (mode or "").strip().lower()
    if normalized_mode not in MODES:
        raise WebSearchError("不支持的搜索模式，仅支持 fast 或 deep")

    cfg = get_web_search_config(config)
    if not cfg["enabled"]:
        raise WebSearchError("联网搜索已在 config.yaml 中关闭")
    channels = cfg["channels"]
    if channel not in channels:
        raise WebSearchError(f"未知信源频道: {channel}")
    channel_cfg = channels[channel]
    if cfg["provider"] not in PROVIDERS:
        raise WebSearchError(f"不支持的联网搜索 provider: {cfg['provider']}")
    if not provider_configured(cfg):
        if cfg["provider"] == "searxng":
            raise WebSearchError(
                "searxng 需要在 config.yaml 的 web_search.endpoint 中填写检索地址"
            )
        raise WebSearchError(
            "未配置联网搜索 API Key：请在 config.yaml 的 web_search.api_key 中填写，"
            "或设置环境变量 TOPPAGE_SEARCH_KEY"
        )

    owns_client = http_client is None
    client = http_client if http_client is not None else create_async_client(cfg["proxy"])
    try:
        rewritten_queries = await asyncio.to_thread(
            _rewrite_queries,
            text_query,
            channel_cfg,
            config,
            llm_http_client,
        )
        raw_results: list[dict[str, Any]] = []
        for search_query in [text_query, *rewritten_queries]:
            try:
                raw_results.extend(await _provider_search(client, cfg, search_query))
            except WebSearchError:
                raise
            except httpx.HTTPError as exc:
                raise WebSearchError(
                    f"检索服务请求失败：{type(exc).__name__}",
                    status_code=502,
                ) from exc

        filtered = filter_results(raw_results, channel_cfg)[:MAX_RESULTS]
        sources: list[dict[str, Any]] = [
            {
                "index": index,
                "title": item["title"],
                "url": item["url"],
                "domain": item["domain"],
                "snippet": item["snippet"],
                "fetched": False,
            }
            for index, item in enumerate(filtered, start=1)
        ]

        if normalized_mode == "deep" and sources:
            pages = sources[: cfg["max_fetch_pages"]]
            fetched_pages = await asyncio.gather(
                *(
                    _fetch_page_excerpt(client, page, cfg["fetch_timeout_s"])
                    for page in pages
                )
            )
            fetched_by_index = {page["index"]: page for page in fetched_pages}
            for source in sources:
                page = fetched_by_index.get(source["index"])
                if page is not None:
                    source["excerpt"] = page["excerpt"]
                    source["fetched"] = page["fetched"]

        llm_ready = is_llm_configured(config)
        degraded = not llm_ready
        notice = ""
        if not sources:
            answer = "未检索到符合当前频道过滤条件的来源。"
            degraded = not llm_ready
            if not llm_ready:
                notice = "未配置 fast_text 模型 API Key，已降级返回清洗后的来源摘录"
        elif llm_ready:
            try:
                answer = await asyncio.to_thread(
                    _synthesize,
                    normalized_mode,
                    text_query,
                    sources,
                    config,
                    llm_http_client,
                )
            except llm_client.LLMError as exc:
                degraded = True
                notice = f"模型综合失败，已降级返回原始来源：{exc}"
                answer = _degraded_markdown(text_query, sources)
        else:
            notice = "未配置 fast_text 模型 API Key，已降级返回清洗后的来源摘录"
            answer = _degraded_markdown(text_query, sources)

        saved = None
        if auto_save and answer:
            saved = await asyncio.to_thread(
                save_report,
                title=text_query[:60],
                content=answer,
                query=text_query,
                mode=normalized_mode,
                channel=channel,
                sources=sources,
                config=config,
            )

        return {
            "query": text_query,
            "mode": normalized_mode,
            "channel": channel,
            "channel_label": channel_cfg["label"],
            "provider": cfg["provider"],
            "rewritten_queries": rewritten_queries,
            "degraded_no_llm": degraded,
            "notice": notice,
            "answer": answer,
            "sources": sources,
            "saved": saved,
            "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
        }
    finally:
        if owns_client:
            await client.aclose()


def validate_compare_urls(urls: list[str] | None) -> list[str]:
    """校验多页对比 URL：2~5 条且为合法 http/https 链接。"""
    cleaned: list[str] = []
    for raw in urls or []:
        url = str(raw or "").strip()
        if not url:
            continue
        try:
            parsed = urlparse(url)
            hostname = parsed.hostname
        except ValueError as exc:
            raise WebSearchError(f"非法 URL：{url}") from exc
        if parsed.scheme.lower() not in ("http", "https") or not hostname:
            raise WebSearchError(f"非法 URL（仅支持 http/https）：{url}")
        cleaned.append(url)
    if not (COMPARE_MIN_URLS <= len(cleaned) <= COMPARE_MAX_URLS):
        raise WebSearchError(
            f"多页对比需要提供 {COMPARE_MIN_URLS}~{COMPARE_MAX_URLS} 个合法 URL"
        )
    return cleaned


async def _fetch_compare_page(
    client: httpx.AsyncClient,
    index: int,
    url: str,
    timeout_s: float,
) -> dict[str, Any]:
    """抓取单页并用 trafilatura 抽取正文；失败/超时仅标注原因，不抛出异常。"""
    domain = extract_domain(url)
    page: dict[str, Any] = {
        "index": index,
        "url": url,
        "domain": domain,
        "title": domain,
        "fetched": False,
        "error": None,
        "excerpt": "",
    }
    try:
        response = await asyncio.wait_for(
            client.get(
                url,
                follow_redirects=True,
                timeout=timeout_s,
                headers=dict(BROWSER_HEADERS),
            ),
            timeout=timeout_s,
        )
    except (asyncio.TimeoutError, httpx.TimeoutException):
        page["error"] = "抓取超时"
        return page
    except Exception as exc:  # DNS、TLS、连接拒绝等单页故障不中断整体任务
        logger.info("多页对比抓取失败 %s: %s", url, type(exc).__name__)
        page["error"] = f"抓取失败（{type(exc).__name__}）"
        return page
    if response.status_code >= 400:
        page["error"] = _http_error_message(response.status_code)
        return page
    html = response.text or ""
    try:
        extracted = await asyncio.to_thread(trafilatura.extract, html)
    except Exception as exc:
        logger.info("多页对比正文抽取失败 %s: %s", url, type(exc).__name__)
        page["error"] = f"正文抽取失败（{type(exc).__name__}）"
        return page
    text = (extracted or "").strip()
    if not text:
        page["error"] = "正文抽取为空"
        return page
    try:
        metadata = trafilatura.extract_metadata(html)
        meta_title = getattr(metadata, "title", None) if metadata else None
        if meta_title:
            page["title"] = str(meta_title).strip()[:120] or domain
    except Exception:
        pass
    page["fetched"] = True
    page["excerpt"] = text[:MAX_EXCERPT_CHARS]
    return page


def _format_pages_for_llm(pages: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for page in pages:
        if page.get("fetched"):
            body = page.get("excerpt") or "（无正文）"
        else:
            body = f"（抓取失败：{page.get('error') or '未知原因'}）"
        blocks.append(
            f"[{page['index']}] {page.get('title') or page['domain']}\n"
            f"URL: {page['url']}\n"
            f"内容: {body}"
        )
    return "\n\n".join(blocks)


def _degraded_compare_markdown(focus: str, pages: list[dict[str, Any]]) -> str:
    lines = ["## 多网页对比", ""]
    if focus:
        lines.extend([f"**关注维度**：{focus}", ""])
    lines.extend(
        [
            "> 未配置 fast_text 模型 API Key，已跳过 AI 对比综合，直接返回各页清洗后的纯文本摘录。",
            "",
            "### 各页摘录",
            "",
        ]
    )
    for page in pages:
        lines.extend(
            [
                f"### [{page['index']}] {page.get('title') or page['domain']}",
                f"- 链接: {page['url']}",
                f"- 来源: {page['domain']}",
            ]
        )
        if page.get("fetched"):
            lines.extend(["", page.get("excerpt") or "", ""])
        else:
            lines.extend([f"- 抓取失败: {page.get('error') or '未知原因'}", ""])
    return "\n".join(lines).strip()


def _synthesize_compare(
    focus: str,
    pages: list[dict[str, Any]],
    config: dict[str, Any] | None,
    llm_http_client: Any = None,
) -> str:
    messages = [
        {"role": "system", "content": COMPARE_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"关注维度：{focus or '综合对比'}\n\n"
                f"网页内容：\n{_format_pages_for_llm(pages)}"
            ),
        },
    ]
    return llm_client.call_chat_completion(
        "fast_text",
        messages,
        config=config,
        client=llm_http_client,
        temperature=0.0,
        max_tokens=2048,
    )


def save_compare(
    *,
    title: str = "",
    focus: str = "",
    content: str,
    urls: list[str] | None = None,
    pages: list[dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """把多页对比结果落盘为 data/reports/YYYY-MM-DD_compare_<slug>.md 并索引进知识库。"""
    body_text = (content or "").strip()
    if not body_text:
        raise WebSearchError("对比结果内容不能为空")
    final_title = (title or focus or "多网页对比报告").strip()[:80] or "多网页对比报告"
    knowledge_cfg = doc_indexer.get_knowledge_config(config)
    reports_dir = doc_indexer.get_reports_dir(config)
    reports_dir.mkdir(parents=True, exist_ok=True)

    stamp = date.today().isoformat()
    slug = _slugify(focus or final_title)
    report_path = reports_dir / f"{stamp}_compare_{slug}.md"
    suffix = 2
    while report_path.exists():
        report_path = reports_dir / f"{stamp}_compare_{slug}-{suffix}.md"
        suffix += 1

    markdown = (
        body_text
        if body_text.lstrip().startswith("# ")
        else f"# {final_title}\n\n{body_text}"
    )
    if not markdown.endswith("\n"):
        markdown += "\n"
    report_path.write_text(markdown, encoding="utf-8")

    source_meta = {
        "focus": focus,
        "urls": [str(url) for url in (urls or [])],
        "pages": [
            {
                "index": page.get("index"),
                "url": page.get("url", ""),
                "domain": page.get("domain", ""),
                "title": page.get("title", ""),
                "fetched": bool(page.get("fetched")),
                "error": page.get("error"),
            }
            for page in (pages or [])
            if isinstance(page, dict)
        ],
        "generated_at": now_iso(),
    }
    db.init_db(db_path)
    with db.session(db_path) as conn:
        with db.transaction(conn):
            doc_id, chunk_count = doc_indexer.index_generated_doc(
                conn,
                report_path,
                "web_compare",
                final_title,
                markdown,
                source_meta,
                chunk_size=knowledge_cfg["chunk_size"],
            )
    return {
        "ok": True,
        "doc_id": doc_id,
        "doc_type": "web_compare",
        "title": final_title,
        "path": normalize_path(report_path),
        "filename": report_path.name,
        "chunk_count": chunk_count,
        "file_size": report_path.stat().st_size,
    }


async def compare(
    urls: list[str],
    *,
    focus: str = "",
    auto_save: bool = False,
    config: dict[str, Any] | None = None,
    http_client: httpx.AsyncClient | None = None,
    llm_http_client: Any = None,
) -> dict[str, Any]:
    started_at = time.perf_counter()
    clean_urls = validate_compare_urls(urls)
    focus_text = (focus or "").strip()
    cfg = get_web_search_config(config)
    if not cfg["enabled"]:
        raise WebSearchError("联网搜索已在 config.yaml 中关闭")

    owns_client = http_client is None
    client = http_client if http_client is not None else create_async_client(cfg["proxy"])
    try:
        pages = list(
            await asyncio.gather(
                *(
                    _fetch_compare_page(client, index, url, cfg["fetch_timeout_s"])
                    for index, url in enumerate(clean_urls, start=1)
                )
            )
        )
        successful = [page for page in pages if page["fetched"]]
        llm_ready = is_llm_configured(config)
        degraded = False
        notice = ""
        if not llm_ready:
            degraded = True
            notice = "未配置 fast_text 模型 API Key，已降级返回各页清洗后的纯文本摘录"
            answer = _degraded_compare_markdown(focus_text, pages)
        elif not successful:
            notice = "所有网页抓取失败，未能生成 AI 对比表"
            answer = _degraded_compare_markdown(focus_text, pages)
        else:
            try:
                answer = await asyncio.to_thread(
                    _synthesize_compare,
                    focus_text,
                    pages,
                    config,
                    llm_http_client,
                )
            except llm_client.LLMError as exc:
                degraded = True
                notice = f"模型综合失败，已降级返回各页摘录：{exc}"
                answer = _degraded_compare_markdown(focus_text, pages)

        saved = None
        if auto_save and answer:
            saved = await asyncio.to_thread(
                save_compare,
                title=focus_text[:60] or "多网页对比",
                focus=focus_text,
                content=answer,
                urls=clean_urls,
                pages=pages,
                config=config,
            )

        return {
            "urls": clean_urls,
            "focus": focus_text,
            "degraded_no_llm": degraded,
            "notice": notice,
            "answer": answer,
            "pages": pages,
            "saved": saved,
            "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
        }
    finally:
        if owns_client:
            await client.aclose()

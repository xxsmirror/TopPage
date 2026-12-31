from __future__ import annotations

import base64
import os
import re
import threading
import time
from typing import Any, Callable

import httpx

from .config import load_config

ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.IGNORECASE | re.DOTALL)

POOL_LABELS = {
    "fast_text": "极速文本模型",
    "vision": "视觉模型",
    "stt": "语音转录模型",
}

STRATEGIES = ("round_robin", "fallback")
DEFAULT_STRATEGY = "fallback"
DEFAULT_COOLDOWN_S = 60.0
DEFAULT_TIMEOUT_S = 30.0


class LLMError(Exception):
    """外部模型调用异常基类，异常消息严禁包含 API Key。"""


class LLMConfigError(LLMError):
    """模型配置缺失或不合法。"""


class LLMRequestError(LLMError):
    """模型请求超时、网络错误或响应异常。"""


_pool_lock = threading.Lock()
_cooldowns: dict[tuple[str, str], float] = {}
_rr_cursors: dict[str, int] = {}


def reset_pool_state() -> None:
    """清空内存中的节点冷却与轮询游标（测试或配置热重载时使用）。"""
    with _pool_lock:
        _cooldowns.clear()
        _rr_cursors.clear()


def resolve_env_value(raw: Any) -> str:
    """解析配置值中的 ${ENV_VAR} 占位符；环境变量缺失时替换为空串。"""
    if raw is None:
        return ""
    text = str(raw)

    def _replace(match: re.Match[str]) -> str:
        return os.environ.get(match.group(1), "")

    return ENV_PATTERN.sub(_replace, text)


def strip_think_tags(text: str) -> str:
    """剥离模型输出中的 <think>...</think> 思考块并去除首尾空白。"""
    if not text:
        return ""
    return THINK_BLOCK_RE.sub("", text).strip()


def _normalize_endpoint(raw: dict[str, Any], index: int) -> dict[str, Any]:
    name = str(raw.get("name") or f"endpoint-{index + 1}").strip()
    base_url = resolve_env_value(raw.get("base_url", "")).strip().rstrip("/")
    api_key = resolve_env_value(raw.get("api_key", "")).strip()
    model = resolve_env_value(raw.get("model", "")).strip()
    try:
        timeout_s = float(raw.get("timeout_s", DEFAULT_TIMEOUT_S))
    except (TypeError, ValueError):
        timeout_s = DEFAULT_TIMEOUT_S
    if timeout_s <= 0:
        timeout_s = DEFAULT_TIMEOUT_S
    raw_extra = raw.get("extra_params", {}) or {}
    extra_params = dict(raw_extra) if isinstance(raw_extra, dict) else {}
    return {
        "name": name,
        "key": f"{name}#{index}",
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "timeout_s": timeout_s,
        "extra_params": extra_params,
        "configured": bool(base_url and api_key and model),
        "order": -1,
    }


def get_pool_config(
    pool: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if pool not in POOL_LABELS:
        raise LLMConfigError(f"未知的模型能力池: {pool}")
    cfg = config if config is not None else load_config()
    llm_cfg = cfg.get("llm", {}) or {}
    pools_cfg = llm_cfg.get("pools", {}) or {}
    raw_pool = pools_cfg.get(pool, {}) or {}

    strategy = str(raw_pool.get("strategy", DEFAULT_STRATEGY)).strip().lower()
    if strategy not in STRATEGIES:
        strategy = DEFAULT_STRATEGY
    try:
        cooldown_s = float(raw_pool.get("cooldown_s", DEFAULT_COOLDOWN_S))
    except (TypeError, ValueError):
        cooldown_s = DEFAULT_COOLDOWN_S
    if cooldown_s < 0:
        cooldown_s = 0.0
    strip_think = bool(raw_pool.get("strip_think_tags", False))

    raw_endpoints = raw_pool.get("endpoints", []) or []
    endpoints: list[dict[str, Any]] = []
    if isinstance(raw_endpoints, list):
        for index, item in enumerate(raw_endpoints):
            if isinstance(item, dict):
                endpoints.append(_normalize_endpoint(item, index))
    configured = [endpoint for endpoint in endpoints if endpoint["configured"]]
    for order, endpoint in enumerate(configured):
        endpoint["order"] = order

    return {
        "name": pool,
        "label": POOL_LABELS[pool],
        "strategy": strategy,
        "cooldown_s": cooldown_s,
        "strip_think_tags": strip_think,
        "proxy": str(llm_cfg.get("proxy") or "").strip(),
        "endpoints": endpoints,
        "configured_endpoints": configured,
        "configured": bool(configured),
    }


def ensure_pool_ready(
    pool: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pool_cfg = get_pool_config(pool, config)
    label = pool_cfg["label"]
    endpoints = pool_cfg["endpoints"]
    if not endpoints:
        raise LLMConfigError(
            f"未配置{label}节点：请在 config.yaml 的 llm.pools.{pool}.endpoints 中添加至少一个节点"
        )
    if not pool_cfg["configured_endpoints"]:
        sample = endpoints[0]
        if not sample["api_key"]:
            raise LLMConfigError(
                f"未配置{label} API Key：请在 config.yaml 的 llm.pools.{pool}.endpoints "
                "中填写 api_key，或使用 ${ENV_VAR} 指向已设置的环境变量"
            )
        if not sample["base_url"]:
            raise LLMConfigError(
                f"未配置{label} base_url：请在 config.yaml 的 llm.pools.{pool}.endpoints "
                "中填写 base_url"
            )
        if not sample["model"]:
            raise LLMConfigError(
                f"未配置{label} model：请在 config.yaml 的 llm.pools.{pool}.endpoints "
                "中填写 model"
            )
        raise LLMConfigError(
            f"{label}节点配置不完整：请检查 llm.pools.{pool}.endpoints"
        )
    return pool_cfg


def pool_status(
    pool: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """返回可安全暴露给前端的能力池状态（绝不包含 API Key 明文）。"""
    pool_cfg = get_pool_config(pool, config)
    endpoints = pool_cfg["endpoints"]
    configured = pool_cfg["configured_endpoints"]
    primary = configured[0] if configured else (endpoints[0] if endpoints else None)

    now = time.monotonic()
    endpoint_status: list[dict[str, Any]] = []
    with _pool_lock:
        for endpoint in endpoints:
            until = _cooldowns.get((pool, endpoint["key"]))
            remaining = max(0.0, until - now) if until is not None else 0.0
            endpoint_status.append(
                {
                    "name": endpoint["name"],
                    "base_url": endpoint["base_url"],
                    "model": endpoint["model"],
                    "timeout_s": endpoint["timeout_s"],
                    "configured": endpoint["configured"],
                    "api_key_configured": bool(endpoint["api_key"]),
                    "extra_params": dict(endpoint["extra_params"]),
                    "cooling_down": remaining > 0,
                    "cooldown_remaining_s": round(remaining, 1),
                }
            )

    return {
        "configured": pool_cfg["configured"],
        "api_key_configured": any(bool(endpoint["api_key"]) for endpoint in endpoints),
        "base_url": primary["base_url"] if primary else "",
        "model": primary["model"] if primary else "",
        "timeout_s": primary["timeout_s"] if primary else DEFAULT_TIMEOUT_S,
        "proxy_enabled": bool(pool_cfg["proxy"]),
        "pool": {
            "name": pool,
            "strategy": pool_cfg["strategy"],
            "cooldown_s": pool_cfg["cooldown_s"],
            "strip_think_tags": pool_cfg["strip_think_tags"],
            "endpoint_count": len(endpoints),
            "configured_count": len(configured),
            "endpoints": endpoint_status,
        },
    }


def build_vision_messages(
    prompt: str,
    image_bytes: bytes,
    *,
    mime: str = "image/png",
) -> list[dict[str, Any]]:
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "请按系统要求处理这张截图。"},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{encoded}"},
                },
            ],
        },
    ]


def _extract_content(data: Any) -> str:
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMRequestError("响应缺少结果内容") from exc
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        content = "".join(parts)
    if not isinstance(content, str) or not content.strip():
        raise LLMRequestError("返回结果为空")
    return content


def _create_http_client(timeout_s: float, proxy: str = "") -> httpx.Client:
    kwargs: dict[str, Any] = {"timeout": timeout_s}
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.Client(**kwargs)


def _mark_cooldown(pool: str, endpoint_key: str, cooldown_s: float) -> None:
    if cooldown_s <= 0:
        return
    until = time.monotonic() + cooldown_s
    with _pool_lock:
        key = (pool, endpoint_key)
        existing = _cooldowns.get(key)
        if existing is None or until > existing:
            _cooldowns[key] = until


def _pick_candidates(
    pool: str,
    pool_cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    label = pool_cfg["label"]
    strategy = pool_cfg["strategy"]
    configured = pool_cfg["configured_endpoints"]
    now = time.monotonic()

    with _pool_lock:
        healthy: list[dict[str, Any]] = []
        cooling_remaining: list[float] = []
        for endpoint in configured:
            until = _cooldowns.get((pool, endpoint["key"]))
            if until is not None and until > now:
                cooling_remaining.append(until - now)
                continue
            if until is not None:
                _cooldowns.pop((pool, endpoint["key"]), None)
            healthy.append(endpoint)

        if not healthy:
            earliest = min(cooling_remaining) if cooling_remaining else 0.0
            raise LLMRequestError(
                f"所有{label}节点均在冷却中（最早约 {earliest:.1f}s 后恢复），"
                f"请检查网络或 llm.pools.{pool} 配置"
            )

        if strategy == "round_robin":
            total = len(configured)
            start = _rr_cursors.get(pool, 0) % total
            ordered = configured[start:] + configured[:start]
            healthy_keys = {endpoint["key"] for endpoint in healthy}
            return [endpoint for endpoint in ordered if endpoint["key"] in healthy_keys]
        return healthy


def _post_with_pool(
    pool: str,
    *,
    config: dict[str, Any] | None,
    client: Any,
    send: Callable[[Any, dict[str, Any]], Any],
    parse: Callable[[Any, dict[str, Any]], str],
) -> str:
    """在指定能力池内按策略轮询/回退，统一处理超时、冷却与响应解析。"""
    pool_cfg = ensure_pool_ready(pool, config)
    label = pool_cfg["label"]
    strategy = pool_cfg["strategy"]
    configured = pool_cfg["configured_endpoints"]
    cooldown_s = pool_cfg["cooldown_s"]

    candidates = _pick_candidates(pool, pool_cfg)
    owns_client = client is None
    http_client = client
    last_errors: list[str] = []

    try:
        for endpoint in candidates:
            if strategy == "round_robin":
                with _pool_lock:
                    total = len(configured)
                    _rr_cursors[pool] = (endpoint["order"] + 1) % total
            if owns_client and http_client is None:
                http_client = _create_http_client(endpoint["timeout_s"], pool_cfg["proxy"])

            try:
                response = send(http_client, endpoint)
            except httpx.TimeoutException:
                _mark_cooldown(pool, endpoint["key"], cooldown_s)
                last_errors.append(
                    f"{endpoint['name']}: 请求超时（{endpoint['timeout_s']:g}s）"
                )
                continue
            except httpx.NetworkError as exc:
                _mark_cooldown(pool, endpoint["key"], cooldown_s)
                last_errors.append(f"{endpoint['name']}: 网络异常（{type(exc).__name__}）")
                continue
            except httpx.HTTPError as exc:
                raise LLMRequestError(
                    f"{label}请求失败（节点 {endpoint['name']}）：{type(exc).__name__}"
                ) from exc

            status_code = response.status_code
            if status_code == 429 or status_code >= 500:
                _mark_cooldown(pool, endpoint["key"], cooldown_s)
                last_errors.append(f"{endpoint['name']}: HTTP {status_code}")
                continue
            if status_code >= 400:
                raise LLMRequestError(
                    f"{label}调用失败（节点 {endpoint['name']}，HTTP {status_code}），"
                    f"请检查 llm.pools.{pool} 配置"
                )

            try:
                data = response.json()
            except ValueError as exc:
                raise LLMRequestError(
                    f"{label}返回了无法解析的响应（节点 {endpoint['name']}）"
                ) from exc
            try:
                content = parse(data, endpoint)
            except LLMRequestError as exc:
                raise LLMRequestError(f"{label}{exc}（节点 {endpoint['name']}）") from exc
            if pool_cfg["strip_think_tags"]:
                content = strip_think_tags(content)
                if not content:
                    raise LLMRequestError(
                        f"{label}返回结果为空（已剥离 think 标签，节点 {endpoint['name']}）"
                    )
            return content
    finally:
        if owns_client and http_client is not None:
            http_client.close()

    detail = "；".join(last_errors) or "无可用节点"
    if cooldown_s > 0:
        raise LLMRequestError(f"所有{label}节点均调用失败并已标记冷却：{detail}")
    raise LLMRequestError(f"所有{label}节点均调用失败：{detail}")


def call_chat_completion(
    pool: str,
    messages: list[dict[str, Any]],
    *,
    config: dict[str, Any] | None = None,
    client: Any = None,
    temperature: float = 0.0,
    max_tokens: int | None = None,
) -> str:
    def send(http_client: Any, endpoint: dict[str, Any]) -> Any:
        payload: dict[str, Any] = {
            "model": endpoint["model"],
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        payload.update(endpoint["extra_params"])
        headers = {
            "Authorization": f"Bearer {endpoint['api_key']}",
            "Content-Type": "application/json",
        }
        url = f"{endpoint['base_url']}/chat/completions"
        return http_client.post(
            url, json=payload, headers=headers, timeout=endpoint["timeout_s"]
        )

    def parse(data: Any, _endpoint: dict[str, Any]) -> str:
        return _extract_content(data)

    return _post_with_pool(pool, config=config, client=client, send=send, parse=parse)


def _extract_transcript(data: Any) -> str:
    if isinstance(data, dict):
        text = data.get("text")
        if isinstance(text, str) and text.strip():
            return text
    raise LLMRequestError("响应缺少转录文本")


def _flatten_form_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def transcribe_audio(
    audio_bytes: bytes,
    *,
    filename: str = "audio.wav",
    mime: str = "audio/wav",
    language: str | None = None,
    config: dict[str, Any] | None = None,
    client: Any = None,
) -> str:
    """调用 llm.stt 能力池把 WAV 音频转录为文本（OpenAI 兼容 multipart 协议）。"""
    if not audio_bytes:
        raise LLMRequestError("录音数据为空")

    def send(http_client: Any, endpoint: dict[str, Any]) -> Any:
        form: dict[str, str] = {
            "model": endpoint["model"],
            "response_format": "json",
        }
        if language:
            form["language"] = language
        for key, value in endpoint["extra_params"].items():
            if isinstance(value, (str, int, float, bool)):
                form[str(key)] = _flatten_form_value(value)
        headers = {"Authorization": f"Bearer {endpoint['api_key']}"}
        url = f"{endpoint['base_url']}/audio/transcriptions"
        files = {"file": (filename, audio_bytes, mime)}
        return http_client.post(
            url,
            data=form,
            files=files,
            headers=headers,
            timeout=endpoint["timeout_s"],
        )

    def parse(data: Any, _endpoint: dict[str, Any]) -> str:
        return _extract_transcript(data)

    return _post_with_pool("stt", config=config, client=client, send=send, parse=parse)


def polish_text(
    text: str,
    system_prompt: str,
    *,
    config: dict[str, Any] | None = None,
    client: Any = None,
    max_tokens: int = 1024,
) -> str:
    """调用 llm.fast_text 能力池对转录文本做洗稿，返回清理后的成品文本。"""
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": text},
    ]
    return call_chat_completion(
        "fast_text",
        messages,
        config=config,
        client=client,
        temperature=0.0,
        max_tokens=max_tokens,
    )


def vision_recognize(
    image_bytes: bytes,
    prompt: str,
    *,
    mime: str = "image/png",
    config: dict[str, Any] | None = None,
    client: Any = None,
    max_tokens: int = 2048,
) -> str:
    messages = build_vision_messages(prompt, image_bytes, mime=mime)
    return call_chat_completion(
        "vision",
        messages,
        config=config,
        client=client,
        temperature=0.0,
        max_tokens=max_tokens,
    )

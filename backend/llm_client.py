from __future__ import annotations

import base64
import os
import re
from typing import Any

import httpx

from .config import load_config

ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

SERVICE_LABELS = {
    "vision": "视觉模型",
    "stt": "语音转录模型",
    "polish": "文本洗稿模型",
}

DEFAULT_TIMEOUT_S = 30.0


class LLMError(Exception):
    """外部模型调用异常基类，异常消息严禁包含 API Key。"""


class LLMConfigError(LLMError):
    """模型配置缺失或不合法。"""


class LLMRequestError(LLMError):
    """模型请求超时、网络错误或响应异常。"""


def resolve_env_value(raw: Any) -> str:
    """解析配置值中的 ${ENV_VAR} 占位符；环境变量缺失时替换为空串。"""
    if raw is None:
        return ""
    text = str(raw)

    def _replace(match: re.Match[str]) -> str:
        return os.environ.get(match.group(1), "")

    return ENV_PATTERN.sub(_replace, text)


def get_service_config(
    service: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if service not in SERVICE_LABELS:
        raise LLMConfigError(f"未知的模型服务: {service}")
    cfg = config if config is not None else load_config()
    llm_cfg = cfg.get("llm", {}) or {}
    raw = llm_cfg.get(service, {}) or {}
    base_url = resolve_env_value(raw.get("base_url", "")).strip().rstrip("/")
    api_key = resolve_env_value(raw.get("api_key", "")).strip()
    model = resolve_env_value(raw.get("model", "")).strip()
    try:
        timeout_s = float(raw.get("timeout_s", DEFAULT_TIMEOUT_S))
    except (TypeError, ValueError):
        timeout_s = DEFAULT_TIMEOUT_S
    if timeout_s <= 0:
        timeout_s = DEFAULT_TIMEOUT_S
    return {
        "service": service,
        "label": SERVICE_LABELS[service],
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "timeout_s": timeout_s,
        "proxy": str(llm_cfg.get("proxy") or "").strip(),
        "configured": bool(base_url and api_key and model),
    }


def service_status(
    service: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """返回可安全暴露给前端的服务状态（绝不包含 API Key 明文）。"""
    cfg = get_service_config(service, config)
    return {
        "configured": cfg["configured"],
        "api_key_configured": bool(cfg["api_key"]),
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "timeout_s": cfg["timeout_s"],
        "proxy_enabled": bool(cfg["proxy"]),
    }


def ensure_service_ready(
    service: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = get_service_config(service, config)
    if not cfg["api_key"]:
        raise LLMConfigError(
            f"未配置{cfg['label']} API Key：请在 config.yaml 的 llm.{service}.api_key 填写，"
            "或使用 ${ENV_VAR} 指向已设置的环境变量"
        )
    if not cfg["base_url"]:
        raise LLMConfigError(
            f"未配置{cfg['label']} base_url：请在 config.yaml 的 llm.{service}.base_url 填写"
        )
    if not cfg["model"]:
        raise LLMConfigError(
            f"未配置{cfg['label']} model：请在 config.yaml 的 llm.{service}.model 填写"
        )
    return cfg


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


def call_chat_completion(
    service: str,
    messages: list[dict[str, Any]],
    *,
    config: dict[str, Any] | None = None,
    client: Any = None,
    temperature: float = 0.0,
    max_tokens: int | None = None,
) -> str:
    cfg = ensure_service_ready(service, config)
    url = f"{cfg['base_url']}/chat/completions"
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": temperature,
    }
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    label = cfg["label"]
    timeout_s = cfg["timeout_s"]

    owns_client = client is None
    if owns_client:
        client = _create_http_client(timeout_s, cfg["proxy"])

    try:
        try:
            response = client.post(url, json=payload, headers=headers, timeout=timeout_s)
        except httpx.TimeoutException as exc:
            raise LLMRequestError(
                f"{label}请求超时（{timeout_s:g}s），请检查网络或 llm.proxy 代理配置"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMRequestError(f"{label}请求失败：{type(exc).__name__}") from exc
    finally:
        if owns_client:
            client.close()

    if response.status_code >= 400:
        raise LLMRequestError(
            f"{label}调用失败（HTTP {response.status_code}），请检查 llm.{service} 配置"
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise LLMRequestError(f"{label}返回了无法解析的响应") from exc
    try:
        return _extract_content(data)
    except LLMRequestError as exc:
        raise LLMRequestError(f"{label}{exc}") from exc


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

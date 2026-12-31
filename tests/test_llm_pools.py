from __future__ import annotations

import json

import httpx
import pytest

from backend import llm_client


@pytest.fixture(autouse=True)
def reset_pool_state():
    llm_client.reset_pool_state()
    yield
    llm_client.reset_pool_state()


def make_pool_config(
    pool: str = "fast_text",
    *,
    strategy: str = "fallback",
    cooldown_s: float = 60,
    strip_think_tags: bool = False,
    endpoints: list[dict] | None = None,
    proxy: str = "",
) -> dict:
    return {
        "llm": {
            "proxy": proxy,
            "pools": {
                pool: {
                    "strategy": strategy,
                    "cooldown_s": cooldown_s,
                    "strip_think_tags": strip_think_tags,
                    "endpoints": endpoints or [],
                }
            },
        }
    }


def make_endpoint(
    name: str,
    base_url: str,
    model: str,
    *,
    api_key: str = "test-key",
    timeout_s: float = 5,
    extra_params: dict | None = None,
) -> dict:
    endpoint = {
        "name": name,
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "timeout_s": timeout_s,
    }
    if extra_params is not None:
        endpoint["extra_params"] = extra_params
    return endpoint


def ok_response(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": content}}]},
    )


def test_round_robin_rotates_healthy_nodes_in_order():
    endpoints = [
        make_endpoint("node-a", "https://a.test/v1", "model-a"),
        make_endpoint("node-b", "https://b.test/v1", "model-b"),
    ]
    cfg = make_pool_config(strategy="round_robin", endpoints=endpoints)
    seen_models: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        seen_models.append(payload["model"])
        return ok_response(f"from-{payload['model']}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        results = [
            llm_client.call_chat_completion(
                "fast_text",
                [{"role": "user", "content": "hi"}],
                config=cfg,
                client=client,
            )
            for _ in range(4)
        ]
    finally:
        client.close()

    assert seen_models == ["model-a", "model-b", "model-a", "model-b"]
    assert results == [
        "from-model-a",
        "from-model-b",
        "from-model-a",
        "from-model-b",
    ]


@pytest.mark.parametrize("status_code", [429, 500, 503])
def test_retryable_status_marks_cooldown_and_switches_node(status_code: int):
    endpoints = [
        make_endpoint("limited", "https://limited.test/v1", "model-limited"),
        make_endpoint("healthy", "https://healthy.test/v1", "model-healthy"),
    ]
    cfg = make_pool_config(
        strategy="round_robin",
        cooldown_s=60,
        endpoints=endpoints,
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        calls.append(payload["model"])
        if payload["model"] == "model-limited":
            return httpx.Response(status_code, json={"error": "unavailable"})
        return ok_response("healthy result")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        first = llm_client.call_chat_completion(
            "fast_text",
            [{"role": "user", "content": "hi"}],
            config=cfg,
            client=client,
        )
        second = llm_client.call_chat_completion(
            "fast_text",
            [{"role": "user", "content": "hi"}],
            config=cfg,
            client=client,
        )
    finally:
        client.close()

    assert first == "healthy result"
    assert second == "healthy result"
    assert calls == ["model-limited", "model-healthy", "model-healthy"]

    status = llm_client.pool_status("fast_text", cfg)
    by_name = {ep["name"]: ep for ep in status["pool"]["endpoints"]}
    assert by_name["limited"]["cooling_down"] is True
    assert by_name["limited"]["cooldown_remaining_s"] > 0
    assert by_name["healthy"]["cooling_down"] is False


def test_timeout_marks_cooldown_and_falls_back():
    endpoints = [
        make_endpoint("slow", "https://slow.test/v1", "model-slow", timeout_s=1),
        make_endpoint("backup", "https://backup.test/v1", "model-backup"),
    ]
    cfg = make_pool_config(strategy="fallback", cooldown_s=60, endpoints=endpoints)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        calls.append(payload["model"])
        if payload["model"] == "model-slow":
            raise httpx.ReadTimeout("timed out", request=request)
        return ok_response("backup result")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        first = llm_client.call_chat_completion(
            "fast_text",
            [{"role": "user", "content": "hi"}],
            config=cfg,
            client=client,
        )
        second = llm_client.call_chat_completion(
            "fast_text",
            [{"role": "user", "content": "hi"}],
            config=cfg,
            client=client,
        )
    finally:
        client.close()

    assert first == "backup result"
    assert second == "backup result"
    assert calls == ["model-slow", "model-backup", "model-backup"]

    status = llm_client.pool_status("fast_text", cfg)
    by_name = {ep["name"]: ep for ep in status["pool"]["endpoints"]}
    assert by_name["slow"]["cooling_down"] is True
    assert by_name["backup"]["cooling_down"] is False


def test_all_nodes_cooling_or_failing_raises_clear_error():
    endpoints = [
        make_endpoint("only", "https://only.test/v1", "model-only", timeout_s=1)
    ]
    cfg = make_pool_config(strategy="fallback", cooldown_s=60, endpoints=endpoints)
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("timed out", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(llm_client.LLMRequestError) as first_exc:
            llm_client.call_chat_completion(
                "fast_text",
                [{"role": "user", "content": "hi"}],
                config=cfg,
                client=client,
            )
        assert "only" in str(first_exc.value)
        assert "超时" in str(first_exc.value)

        with pytest.raises(llm_client.LLMRequestError) as cooling_exc:
            llm_client.call_chat_completion(
                "fast_text",
                [{"role": "user", "content": "hi"}],
                config=cfg,
                client=client,
            )
    finally:
        client.close()

    assert len(calls) == 1
    assert "冷却中" in str(cooling_exc.value)
    assert "llm.pools.fast_text" in str(cooling_exc.value)


def test_no_configured_endpoint_raises_clear_error():
    cfg = make_pool_config(
        endpoints=[
            make_endpoint("no-key", "https://x.test/v1", "model-x", api_key="")
        ]
    )
    with pytest.raises(llm_client.LLMConfigError) as exc_info:
        llm_client.call_chat_completion(
            "fast_text",
            [{"role": "user", "content": "hi"}],
            config=cfg,
        )
    message = str(exc_info.value)
    assert "API Key" in message
    assert "llm.pools.fast_text.endpoints" in message

    empty_cfg = make_pool_config(endpoints=[])
    with pytest.raises(llm_client.LLMConfigError) as empty_exc:
        llm_client.call_chat_completion(
            "fast_text",
            [{"role": "user", "content": "hi"}],
            config=empty_cfg,
        )
    assert "llm.pools.fast_text.endpoints" in str(empty_exc.value)


def test_extra_params_are_merged_per_node():
    endpoints = [
        make_endpoint(
            "n1",
            "https://n1.test/v1",
            "model-1",
            extra_params={"enable_thinking": False},
        ),
        make_endpoint(
            "n2",
            "https://n2.test/v1",
            "model-2",
            extra_params={"reasoning_effort": "none", "temperature": 0.3},
        ),
    ]
    cfg = make_pool_config(strategy="round_robin", endpoints=endpoints)
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content.decode("utf-8")))
        return ok_response("ok")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        for _ in range(2):
            llm_client.call_chat_completion(
                "fast_text",
                [{"role": "user", "content": "hi"}],
                config=cfg,
                client=client,
                temperature=0.0,
                max_tokens=128,
            )
    finally:
        client.close()

    assert len(payloads) == 2
    assert payloads[0]["model"] == "model-1"
    assert payloads[0]["enable_thinking"] is False
    assert "reasoning_effort" not in payloads[0]
    assert payloads[0]["temperature"] == 0.0
    assert payloads[0]["max_tokens"] == 128

    assert payloads[1]["model"] == "model-2"
    assert payloads[1]["reasoning_effort"] == "none"
    assert "enable_thinking" not in payloads[1]
    assert payloads[1]["temperature"] == 0.3
    assert payloads[1]["messages"] == [{"role": "user", "content": "hi"}]


def test_strip_think_tags_helper():
    assert (
        llm_client.strip_think_tags("<think>推理过程\n多行</think>\n\n最终答案  ")
        == "最终答案"
    )
    assert llm_client.strip_think_tags("前缀<THINK>思考</THINK>后缀") == "前缀后缀"
    assert llm_client.strip_think_tags("a<think>1</think>b<think>2</think>c") == "abc"
    assert llm_client.strip_think_tags("  普通文本  ") == "普通文本"
    assert llm_client.strip_think_tags("<think>只有思考</think>") == ""


def test_strip_think_tags_applied_when_pool_enabled():
    endpoints = [make_endpoint("n1", "https://n1.test/v1", "model-1")]

    def handler(request: httpx.Request) -> httpx.Response:
        return ok_response("<think>内部推理</think>\n\n干净的成品  ")

    for enabled, expected in (
        (True, "干净的成品"),
        (False, "<think>内部推理</think>\n\n干净的成品  "),
    ):
        cfg = make_pool_config(strip_think_tags=enabled, endpoints=endpoints)
        client = httpx.Client(transport=httpx.MockTransport(handler))
        try:
            result = llm_client.call_chat_completion(
                "fast_text",
                [{"role": "user", "content": "hi"}],
                config=cfg,
                client=client,
            )
        finally:
            client.close()
        assert result == expected


def test_only_think_content_raises_empty_error():
    endpoints = [make_endpoint("n1", "https://n1.test/v1", "model-1")]
    cfg = make_pool_config(strip_think_tags=True, endpoints=endpoints)

    def handler(request: httpx.Request) -> httpx.Response:
        return ok_response("<think>全是思考</think>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(llm_client.LLMRequestError) as exc_info:
            llm_client.call_chat_completion(
                "fast_text",
                [{"role": "user", "content": "hi"}],
                config=cfg,
                client=client,
            )
    finally:
        client.close()
    assert "返回结果为空" in str(exc_info.value)


def test_single_endpoint_degrades_to_direct_mode():
    endpoints = [
        make_endpoint(
            "mimir-gateway",
            "http://127.0.0.1:9000/v1",
            "fast-text-alias",
            extra_params={"enable_thinking": False},
        )
    ]
    cfg = make_pool_config(strategy="round_robin", endpoints=endpoints)
    requests_log: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_log.append(
            {
                "url": str(request.url),
                "payload": json.loads(request.content.decode("utf-8")),
            }
        )
        return ok_response("direct ok")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = llm_client.call_chat_completion(
            "fast_text",
            [{"role": "user", "content": "ping"}],
            config=cfg,
            client=client,
        )
    finally:
        client.close()

    assert result == "direct ok"
    assert len(requests_log) == 1
    assert requests_log[0]["url"] == "http://127.0.0.1:9000/v1/chat/completions"
    assert requests_log[0]["payload"]["model"] == "fast-text-alias"
    assert requests_log[0]["payload"]["enable_thinking"] is False

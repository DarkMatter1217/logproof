"""Groq and Cerebras client against a fake HTTP server (no network, no keys)."""

import json

import httpx
import pytest

from logproof.config import Settings
from logproof.explain.llm import OpenAICompatClient, make_client

SCHEMA = {"type": "object", "properties": {"claims": {"type": "array"}}, "required": ["claims"]}
OK_BODY = {"choices": [{"message": {"content": '{"claims": []}'}}],
           "usage": {"prompt_tokens": 120, "completion_tokens": 30}}


def _settings(**kw):
    return Settings(llm_provider="groq", llm_model="test-model", groq_api_key="gsk-test-secret", **kw)


def _client(handler, provider="groq", **kw):
    settings = _settings(cerebras_api_key="csk-test-secret", **kw)
    return OpenAICompatClient(settings, provider, transport=httpx.MockTransport(handler))


def test_request_carries_key_schema_and_seed_and_reads_usage():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=OK_BODY)

    resp = _client(handler).complete("system text", "user text", SCHEMA)
    assert seen["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert seen["auth"] == "Bearer gsk-test-secret"
    body = seen["body"]
    assert body["model"] == "test-model" and body["temperature"] == 0.0 and body["seed"] == 7
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert body["messages"][0] == {"role": "system", "content": "system text"}
    assert (resp.text, resp.input_tokens, resp.output_tokens) == ('{"claims": []}', 120, 30)


def test_cerebras_uses_its_own_endpoint_and_key():
    seen = {}

    def handler(request):
        seen["url"], seen["auth"] = str(request.url), request.headers["authorization"]
        return httpx.Response(200, json=OK_BODY)

    _client(handler, provider="cerebras").complete("s", "u")
    assert seen == {"url": "https://api.cerebras.ai/v1/chat/completions", "auth": "Bearer csk-test-secret"}


def test_falls_back_to_json_mode_when_structured_output_is_rejected():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        if bodies[-1]["response_format"]["type"] == "json_schema":
            return httpx.Response(400, json={"error": {"message": "json_schema not supported"}})
        return httpx.Response(200, json=OK_BODY)

    assert _client(handler).complete("system text", "u", SCHEMA).text == '{"claims": []}'
    assert [b["response_format"]["type"] for b in bodies] == ["json_schema", "json_object"]
    assert json.dumps(SCHEMA) in bodies[1]["messages"][0]["content"]


def test_waits_and_retries_on_rate_limit(monkeypatch):
    monkeypatch.setattr("logproof.explain.llm.time.sleep", lambda s: None)
    codes = iter([429, 429, 200])

    def handler(request):
        code = next(codes)
        return httpx.Response(code, json=OK_BODY, headers={"retry-after": "1"})

    assert _client(handler).complete("s", "u").input_tokens == 120


def test_other_http_errors_raise_without_showing_the_key():
    client = _client(lambda request: httpx.Response(500, json={"error": "boom"}))
    with pytest.raises(httpx.HTTPStatusError) as info:
        client.complete("s", "u")
    assert "gsk-test-secret" not in str(info.value)


def test_missing_key_and_unknown_provider_are_clear_errors():
    with pytest.raises(ValueError, match="LOGPROOF_CEREBRAS_API_KEY"):
        OpenAICompatClient(Settings(cerebras_api_key=None, _env_file=None), "cerebras")
    with pytest.raises(ValueError, match="unknown"):
        OpenAICompatClient(_settings(), "openai")


def test_make_client_picks_the_provider_and_hides_the_key():
    client = make_client(_settings())
    assert (client.provider, client.model) == ("groq", "test-model")
    assert "gsk-test-secret" not in repr(_settings())

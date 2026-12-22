"""Bedrock mantle client against a fake HTTP server (no network, no AWS calls)."""

import base64
import json
from urllib.parse import parse_qs

import httpx
import pytest

from logproof.config import Settings
from logproof.explain.llm import BedrockMantleClient, make_client

SCHEMA = {"type": "object", "properties": {"claims": {"type": "array"}}, "required": ["claims"]}
OK_BODY = {"choices": [{"message": {"content": '{"claims": []}'}}],
           "usage": {"prompt_tokens": 120, "completion_tokens": 30}}
KEY = "bedrock-api-key-test-secret"
URL = "https://bedrock-mantle.us-west-2.api.aws/v1/chat/completions"


def _mantle_settings():
    return Settings(llm_provider="bedrock-mantle", llm_model="qwen.qwen3-32b", aws_region="us-west-2", _env_file=None)


def _client(handler):
    return BedrockMantleClient(_mantle_settings(), transport=httpx.MockTransport(handler), token_provider=lambda: KEY)


def test_request_carries_key_schema_and_seed_and_reads_usage():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=OK_BODY)

    resp = _client(handler).complete("system text", "user text", SCHEMA)
    assert seen["url"] == URL
    assert seen["auth"] == f"Bearer {KEY}"
    body = seen["body"]
    assert body["model"] == "qwen.qwen3-32b" and body["temperature"] == 0.0 and body["seed"] == 7
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert body["messages"][0] == {"role": "system", "content": "system text"}
    assert (resp.text, resp.input_tokens, resp.output_tokens) == ('{"claims": []}', 120, 30)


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
    assert KEY not in str(info.value)


def test_bedrock_mantle_uses_the_regional_endpoint_and_a_fresh_key_per_request():
    seen = []
    tokens = iter(["bedrock-api-key-one", "bedrock-api-key-two"])

    def handler(request):
        seen.append((str(request.url), request.headers["authorization"], json.loads(request.content)["model"]))
        return httpx.Response(200, json=OK_BODY)

    client = BedrockMantleClient(_mantle_settings(), transport=httpx.MockTransport(handler),
                                 token_provider=lambda: next(tokens))
    assert client.provider == "bedrock-mantle"
    assert client.complete("s", "u", SCHEMA).output_tokens == 30
    client.complete("s", "u")
    assert seen == [(URL, "Bearer bedrock-api-key-one", "qwen.qwen3-32b"),
                    (URL, "Bearer bedrock-api-key-two", "qwen.qwen3-32b")]


def test_bedrock_mantle_key_is_short_lived_and_hides_the_secret(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDTESTONLY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-test-only")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    key = BedrockMantleClient(_mantle_settings())._token_provider()
    assert key.startswith("bedrock-api-key-")
    signed = base64.b64decode(key.removeprefix("bedrock-api-key-")).decode()
    query = parse_qs(signed.split("?", 1)[1])
    assert query["X-Amz-Expires"] == ["3600"]
    assert "/us-west-2/bedrock/" in query["X-Amz-Credential"][0]
    assert "secret-test-only" not in signed


def test_make_client_picks_bedrock_mantle_and_rejects_unknown_providers():
    client = make_client(_mantle_settings())
    assert (client.provider, client.model) == ("bedrock-mantle", "qwen.qwen3-32b")
    with pytest.raises(ValueError, match="unknown LLM provider"):
        make_client(Settings(llm_provider="no-such-provider", _env_file=None))

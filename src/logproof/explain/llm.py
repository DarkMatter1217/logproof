"""LLM clients with one interface and a Postgres-backed cache.

    OllamaClient        local development (free, offline)
    OpenAICompatClient  Groq and Cerebras free tiers during development
    BedrockClient       Amazon Bedrock through the Converse API
    BedrockMantleClient Amazon Bedrock through its OpenAI-compatible endpoint (open models such as Qwen3)
    FakeClient          tests

Every call goes through CachedClient, so the same request is never sent twice
(NFR6: LLM answers cached).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

import httpx

from logproof.config import Settings, get_settings

log = logging.getLogger(__name__)


@dataclass
class LLMResponse:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None
    cached: bool = False


class LLMClient(Protocol):
    provider: str
    model: str

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResponse: ...


class OllamaClient:
    provider = "ollama"

    def __init__(self, settings: Settings):
        self.model = settings.llm_model
        self.url = settings.ollama_url.rstrip("/") + "/api/chat"
        # num_predict caps the answer length: with a JSON schema a small model
        # can otherwise keep emitting whitespace until the timeout.
        self.options = {"temperature": settings.llm_temperature, "seed": settings.llm_seed,
                        "num_ctx": 16384, "num_predict": 800}
        self.timeout = settings.llm_timeout_s

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResponse:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "think": False,
            "options": self.options,
        }
        if schema is not None:
            body["format"] = schema
        started = time.monotonic()
        resp = httpx.post(self.url, json=body, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        return LLMResponse(
            text=data["message"]["content"],
            input_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            latency_ms=int((time.monotonic() - started) * 1000),
        )


class OpenAICompatClient:
    """Groq and Cerebras. Both speak the OpenAI chat completions API.

    The JSON schema is sent as structured output. A model that does not support
    that gets plain JSON mode instead, with the schema written into the system
    message; the explainer validates the answer either way.
    """

    ENDPOINTS = {
        "groq": "https://api.groq.com/openai/v1/chat/completions",
        "cerebras": "https://api.cerebras.ai/v1/chat/completions",
    }
    MAX_RATE_LIMIT_RETRIES = 3

    def __init__(self, settings: Settings, provider: str, transport: httpx.BaseTransport | None = None):
        if provider not in self.ENDPOINTS:
            raise ValueError(f"unknown OpenAI-compatible provider {provider!r}")
        key = getattr(settings, f"{provider}_api_key")
        if key is None or not key.get_secret_value():
            raise ValueError(f"set LOGPROOF_{provider.upper()}_API_KEY to use {provider}")
        self._key = key
        self._setup(settings, provider, self.ENDPOINTS[provider], transport)

    def _setup(self, settings: Settings, provider: str, url: str, transport: httpx.BaseTransport | None) -> None:
        self.provider = provider
        self.model = settings.llm_model
        self.url = url
        self.temperature = settings.llm_temperature
        self.seed = settings.llm_seed
        self._http = httpx.Client(transport=transport, timeout=settings.llm_timeout_s)

    def _auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self._key.get_secret_value()}"}

    def _post(self, body: dict) -> httpx.Response:
        for attempt in range(self.MAX_RATE_LIMIT_RETRIES + 1):
            resp = self._http.post(self.url, json=body, headers=self._auth_headers())
            if resp.status_code != 429 or attempt == self.MAX_RATE_LIMIT_RETRIES:
                return resp
            wait = min(float(resp.headers.get("retry-after", 2 ** attempt)), 30.0)
            log.warning("%s rate limit, waiting %.0f s", self.provider, wait)
            time.sleep(wait)
        raise AssertionError("unreachable")

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResponse:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        body: dict = {"model": self.model, "messages": messages, "temperature": self.temperature,
                      "seed": self.seed, "max_tokens": 2048}
        if schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "claims", "schema": schema}}
        started = time.monotonic()
        resp = self._post(body)
        if schema is not None and resp.status_code == 400:
            log.warning("%s %s rejected structured output, using JSON mode", self.provider, self.model)
            body["response_format"] = {"type": "json_object"}
            body["messages"] = [{"role": "system", "content": f"{system}\n\nReturn JSON that matches this schema: "
                                                               f"{json.dumps(schema)}"}, messages[1]]
            resp = self._post(body)
        resp.raise_for_status()
        data = resp.json()
        usage = data.get("usage") or {}
        return LLMResponse(
            text=data["choices"][0]["message"].get("content") or "",
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            latency_ms=int((time.monotonic() - started) * 1000),
        )


class BedrockClient:
    """Amazon Bedrock through the Converse API.

    For structured output the schema is passed as a tool and the model is
    forced to call it, which is how Converse returns JSON that matches a schema.
    """

    provider = "bedrock"

    def __init__(self, settings: Settings, client=None):
        self.model = settings.llm_model
        self.temperature = settings.llm_temperature
        if client is None:
            import boto3

            client = boto3.client("bedrock-runtime", region_name=settings.aws_region)
        self.client = client

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResponse:
        kwargs = {
            "modelId": self.model,
            "system": [{"text": system}],
            "messages": [{"role": "user", "content": [{"text": user}]}],
            "inferenceConfig": {"temperature": self.temperature, "maxTokens": 2048},
        }
        if schema is not None:
            kwargs["toolConfig"] = {
                "tools": [{"toolSpec": {"name": "submit", "description": "Return the answer.",
                                        "inputSchema": {"json": schema}}}],
                "toolChoice": {"tool": {"name": "submit"}},
            }
        started = time.monotonic()
        resp = self.client.converse(**kwargs)
        latency = int((time.monotonic() - started) * 1000)
        text = ""
        for block in resp["output"]["message"]["content"]:
            if "toolUse" in block:
                text = json.dumps(block["toolUse"]["input"])
                break
            if "text" in block:
                text += block["text"]
        usage = resp.get("usage", {})
        return LLMResponse(text=text, input_tokens=usage.get("inputTokens"),
                           output_tokens=usage.get("outputTokens"), latency_ms=latency)


class BedrockMantleClient(OpenAICompatClient):
    """Amazon Bedrock through bedrock-mantle, its OpenAI-compatible endpoint.

    Some models, open ones such as qwen.qwen3-32b among them, are served here
    with the same chat completions API that Groq and Cerebras use. Each request
    carries a short-term Bedrock API key signed on this machine with the
    current AWS credentials. It lasts an hour, so no long-term key exists
    anywhere, and making it changes nothing in IAM.
    """

    TOKEN_LIFETIME = timedelta(hours=1)

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None,
                 token_provider: Callable[[], str] | None = None):
        url = f"https://bedrock-mantle.{settings.aws_region}.api.aws/v1/chat/completions"
        self._setup(settings, "bedrock-mantle", url, transport)
        if token_provider is None:
            from aws_bedrock_token_generator import provide_token

            region = settings.aws_region

            def token_provider() -> str:
                return provide_token(region=region, expiry=self.TOKEN_LIFETIME)
        self._token_provider = token_provider

    def _auth_headers(self) -> dict:
        # A fresh key per request: signing is local and fast, and a long run
        # never outlives its key or the login behind it.
        return {"Authorization": f"Bearer {self._token_provider()}"}


class FakeClient:
    """Returns scripted answers in order. For tests."""

    provider = "fake"

    def __init__(self, answers: list[str], model: str = "fake-model"):
        self.answers = list(answers)
        self.model = model
        self.calls: list[tuple[str, str, dict | None]] = []

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResponse:
        self.calls.append((system, user, schema))
        return LLMResponse(text=self.answers.pop(0), input_tokens=len(user) // 4, output_tokens=50, latency_ms=1)


def cache_key(provider: str, model: str, system: str, user: str, schema: dict | None, settings: Settings) -> str:
    payload = json.dumps(
        [provider, model, system, user, schema, settings.llm_temperature, settings.llm_seed],
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


class CachedClient:
    """Wraps any client and stores answers in the llm_cache table."""

    def __init__(self, inner: LLMClient, conn=None, settings: Settings | None = None):
        self.inner = inner
        self.conn = conn
        self.settings = settings or get_settings()
        self.provider = inner.provider
        self.model = inner.model

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResponse:
        key = cache_key(self.provider, self.model, system, user, schema, self.settings)
        if self.conn is not None:
            row = self.conn.execute(
                "SELECT response, input_tokens, output_tokens, latency_ms FROM llm_cache WHERE cache_key = %s",
                (key,),
            ).fetchone()
            if row:
                return LLMResponse(text=row[0], input_tokens=row[1], output_tokens=row[2],
                                   latency_ms=row[3], cached=True)
        resp = self.inner.complete(system, user, schema)
        if self.conn is not None:
            self.conn.execute(
                "INSERT INTO llm_cache (cache_key, provider, model, request, response, input_tokens, "
                "output_tokens, latency_ms) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (cache_key) DO NOTHING",
                (key, self.provider, self.model, json.dumps({"system": system, "user": user, "schema": schema}),
                 resp.text, resp.input_tokens, resp.output_tokens, resp.latency_ms),
            )
            self.conn.commit()
        return resp


def make_client(settings: Settings | None = None, conn=None) -> CachedClient:
    settings = settings or get_settings()
    if settings.llm_provider == "ollama":
        inner: LLMClient = OllamaClient(settings)
    elif settings.llm_provider in OpenAICompatClient.ENDPOINTS:
        inner = OpenAICompatClient(settings, settings.llm_provider)
    elif settings.llm_provider == "bedrock":
        inner = BedrockClient(settings)
    elif settings.llm_provider == "bedrock-mantle":
        inner = BedrockMantleClient(settings)
    else:
        raise ValueError(f"unknown LLM provider {settings.llm_provider!r}")
    return CachedClient(inner, conn=conn, settings=settings)

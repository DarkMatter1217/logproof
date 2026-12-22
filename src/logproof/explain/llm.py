"""LLM clients with one interface and a Postgres-backed cache.

    OllamaClient        local development (free, offline)
    BedrockMantleClient Amazon Bedrock through its OpenAI-compatible endpoint (open models such as Qwen3)
    FakeClient          tests

Every call goes through CachedClient, so the same request is never sent twice
(NFR6: LLM answers cached).
"""

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Protocol

import httpx
from psycopg.rows import class_row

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
        resp = httpx.post(self.url, json=body, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        return LLMResponse(data["message"]["content"], data.get("prompt_eval_count"), data.get("eval_count"))


class BedrockMantleClient:
    """Amazon Bedrock through bedrock-mantle, its OpenAI-compatible endpoint.

    Open models such as qwen.qwen3-32b are served here with the OpenAI chat
    completions API. Each request carries a short-term Bedrock API key signed
    on this machine with the current AWS credentials. It lasts an hour, so no
    long-term key exists anywhere, and making it changes nothing in IAM.

    The JSON schema is sent as structured output. A model that does not support
    that gets plain JSON mode instead, with the schema written into the system
    message; the explainer validates the answer either way.
    """

    provider = "bedrock-mantle"
    TOKEN_LIFETIME = timedelta(hours=1)
    MAX_RATE_LIMIT_RETRIES = 3

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None,
                 token_provider: Callable[[], str] | None = None):
        self.model = settings.llm_model
        self.url = f"https://bedrock-mantle.{settings.aws_region}.api.aws/v1/chat/completions"
        self.temperature = settings.llm_temperature
        self.seed = settings.llm_seed
        self._http = httpx.Client(transport=transport, timeout=settings.llm_timeout_s, auth=self._add_key)
        if token_provider is None:
            from aws_bedrock_token_generator import provide_token

            token_provider = partial(provide_token, region=settings.aws_region, expiry=self.TOKEN_LIFETIME)
        self._token_provider = token_provider

    def _add_key(self, request: httpx.Request) -> httpx.Request:
        """httpx calls this for every request. Signing a new key each time is local and fast,
        and a long run never outlives its key or the login behind it."""
        request.headers["Authorization"] = f"Bearer {self._token_provider()}"
        return request

    def _post(self, body: dict) -> httpx.Response:
        resp = self._http.post(self.url, json=body)
        for attempt in range(self.MAX_RATE_LIMIT_RETRIES):
            if resp.status_code != 429:
                break
            wait = min(float(resp.headers.get("retry-after", 2 ** attempt)), 30.0)
            log.warning("%s rate limit, waiting %.0f s", self.provider, wait)
            time.sleep(wait)
            resp = self._http.post(self.url, json=body)
        return resp

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResponse:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        body: dict = {"model": self.model, "messages": messages, "temperature": self.temperature,
                      "seed": self.seed, "max_tokens": 2048}
        if schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "claims", "schema": schema}}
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
        text = data["choices"][0]["message"].get("content") or ""
        return LLMResponse(text, usage.get("prompt_tokens"), usage.get("completion_tokens"))


class FakeClient:
    """Returns scripted answers in order. For tests."""

    provider = "fake"

    def __init__(self, answers: list[str], model: str = "fake-model"):
        self.answers = list(answers)
        self.model = model
        self.calls: list[tuple[str, str, dict | None]] = []

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResponse:
        self.calls.append((system, user, schema))
        return LLMResponse(self.answers.pop(0), input_tokens=len(user) // 4, output_tokens=50)


def cache_key(provider: str, model: str, system: str, user: str, schema: dict | None, settings: Settings) -> str:
    payload = json.dumps(
        [provider, model, system, user, schema, settings.llm_temperature, settings.llm_seed],
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


class CachedClient:
    """Wraps any client: times each call and stores the answer in the llm_cache table."""

    def __init__(self, inner: LLMClient, conn=None, settings: Settings | None = None):
        self.inner = inner
        self.conn = conn
        self.settings = settings or get_settings()
        self.provider = inner.provider
        self.model = inner.model

    def complete(self, system: str, user: str, schema: dict | None = None) -> LLMResponse:
        key = cache_key(self.provider, self.model, system, user, schema, self.settings)
        if self.conn is not None:
            stored = self.conn.cursor(row_factory=class_row(LLMResponse)).execute(
                "SELECT response AS text, input_tokens, output_tokens, latency_ms, true AS cached "
                "FROM llm_cache WHERE cache_key = %s", (key,),
            ).fetchone()
            if stored:
                return stored
        started = time.monotonic()
        resp = self.inner.complete(system, user, schema)
        resp.latency_ms = int((time.monotonic() - started) * 1000)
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
    clients = {"ollama": OllamaClient, "bedrock-mantle": BedrockMantleClient}
    if settings.llm_provider not in clients:
        raise ValueError(f"unknown LLM provider {settings.llm_provider!r}")
    return CachedClient(clients[settings.llm_provider](settings), conn=conn, settings=settings)

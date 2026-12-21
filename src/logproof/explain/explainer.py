"""Explain a flagged session in four variants and check every claim (FR8, FR9).

    plain           free text, split into sentences, checked against the whole session
    cited           JSON claims with line citations, checked against the cited lines, all shown
    cited_checked   same claims as "cited", only supported ones are shown
    cited_repaired  claims that fail are sent back to the LLM once with the checker's reasons;
                    the rewritten claims are checked again and only supported ones are shown
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from logproof.check.checker import CheckResult, EvidenceLine, check_claim
from logproof.explain import prompts
from logproof.explain.llm import CachedClient, LLMResponse

log = logging.getLogger(__name__)

VARIANTS = ("plain", "cited", "cited_checked", "cited_repaired")
MAX_RETRIES = 2


@dataclass
class Claim:
    claim: str
    cited_line_ids: list[int]
    check: CheckResult
    kept: bool = True
    repaired_from: str | None = None


@dataclass
class Explanation:
    block_id: str
    variant: str
    provider: str
    model: str
    raw_output: str
    valid_json: bool
    retries: int
    claims: list[Claim] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0

    @property
    def shown(self) -> list[Claim]:
        return [c for c in self.claims if c.kept]


class InvalidOutput(ValueError):
    pass


def fetch_session(conn, block_id: str) -> list[EvidenceLine]:
    rows = conn.execute(
        "SELECT line_id, ts, level, component, content FROM lines WHERE block_id = %s ORDER BY line_id",
        (block_id,),
    ).fetchall()
    if not rows:
        raise KeyError(f"no lines for {block_id}")
    return [EvidenceLine(*r) for r in rows]


def parse_claims(text: str) -> list[tuple[str, list[int]]]:
    """Parse and validate the JSON answer. Raises InvalidOutput on any problem."""
    cleaned = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise InvalidOutput(f"not valid JSON ({exc.msg})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("claims"), list):
        raise InvalidOutput("expected an object with a 'claims' list")
    out = []
    for item in data["claims"]:
        if not isinstance(item, dict) or not isinstance(item.get("claim"), str):
            raise InvalidOutput("each claim needs a 'claim' string")
        ids = []
        for raw in item.get("cited_line_ids", []):
            m = re.fullmatch(r"L?(\d+)", str(raw).strip())
            if not m:
                raise InvalidOutput(f"bad line ID {raw!r}")
            ids.append(int(m.group(1)))
        if item["claim"].strip():
            out.append((item["claim"].strip(), ids))
    return out


class Explainer:
    def __init__(self, client: CachedClient):
        self.client = client

    # -- LLM calls -----------------------------------------------------------

    def _call(self, user: str, schema: dict | None, totals: dict) -> LLMResponse:
        resp = self.client.complete(prompts.SYSTEM, user, schema)
        totals["input_tokens"] += resp.input_tokens or 0
        totals["output_tokens"] += resp.output_tokens or 0
        totals["latency_ms"] += 0 if resp.cached else (resp.latency_ms or 0)
        return resp

    def _json_call(self, user: str, totals: dict) -> tuple[str, list[tuple[str, list[int]]], int, bool]:
        """Ask for JSON; on invalid output, retry with the error (logged)."""
        prompt = user
        last_text = ""
        for attempt in range(MAX_RETRIES + 1):
            resp = self._call(prompt, prompts.CLAIMS_SCHEMA, totals)
            last_text = resp.text
            try:
                return resp.text, parse_claims(resp.text), attempt, True
            except InvalidOutput as exc:
                log.warning("invalid JSON from %s (attempt %d): %s", self.client.model, attempt + 1, exc)
                prompt = (f"{user}\n\nYour previous answer could not be used: {exc}. "
                          "Answer again with JSON only, matching the format exactly.")
        return last_text, [], MAX_RETRIES, False

    # -- variants ------------------------------------------------------------

    def explain(self, block_id: str, lines: list[EvidenceLine]) -> dict[str, Explanation]:
        session = {ln.line_id: ln for ln in lines}
        text = prompts.render_session(block_id, lines)
        common = {"block_id": block_id, "provider": self.client.provider, "model": self.client.model}

        # plain
        totals = {"input_tokens": 0, "output_tokens": 0, "latency_ms": 0}
        resp = self._call(prompts.plain_prompt(text), None, totals)
        plain = Explanation(variant="plain", raw_output=resp.text, valid_json=True, retries=0, **common, **totals)
        for sentence in prompts.split_sentences(resp.text):
            plain.claims.append(Claim(sentence, [], check_claim(sentence, None, session, mode="session")))

        # cited
        totals = {"input_tokens": 0, "output_tokens": 0, "latency_ms": 0}
        raw, parsed, retries, valid = self._json_call(prompts.cited_prompt(text), totals)
        cited = Explanation(variant="cited", raw_output=raw, valid_json=valid, retries=retries, **common, **totals)
        for claim, ids in parsed:
            cited.claims.append(Claim(claim, ids, check_claim(claim, ids, session, mode="cited")))

        # cited_checked: same answer, unsupported claims hidden
        checked = Explanation(variant="cited_checked", raw_output=raw, valid_json=valid, retries=retries,
                              **common, input_tokens=0, output_tokens=0, latency_ms=0)
        for c in cited.claims:
            checked.claims.append(Claim(c.claim, c.cited_line_ids, c.check, kept=c.check.supported))

        # cited_repaired: one repair round for claims that failed
        repaired = self._repair(text, session, cited, common)
        return {"plain": plain, "cited": cited, "cited_checked": checked, "cited_repaired": repaired}

    def _repair(self, text: str, session: dict[int, EvidenceLine], cited: Explanation, common: dict) -> Explanation:
        totals = {"input_tokens": 0, "output_tokens": 0, "latency_ms": 0}
        good = [c for c in cited.claims if c.check.supported]
        bad = [c for c in cited.claims if not c.check.supported]
        result = Explanation(variant="cited_repaired", raw_output="", valid_json=cited.valid_json,
                             retries=cited.retries, **common, **totals)
        for c in good:
            result.claims.append(Claim(c.claim, c.cited_line_ids, c.check, kept=True))
        if not bad:
            result.raw_output = cited.raw_output
            return result
        failed = []
        for c in bad:
            problems = [r.detail for r in c.check.failures()] or ["nothing in the claim can be checked against the lines"]
            failed.append((c.claim, c.cited_line_ids, problems))
        raw, parsed, retries, valid = self._json_call(prompts.repair_prompt(text, failed), totals)
        result.raw_output = raw
        result.retries += retries
        result.input_tokens, result.output_tokens, result.latency_ms = (
            totals["input_tokens"], totals["output_tokens"], totals["latency_ms"])
        for claim, ids in parsed:
            check = check_claim(claim, ids, session, mode="cited")
            result.claims.append(Claim(claim, ids, check, kept=check.supported, repaired_from="repair"))
        return result


class HandLabelsInTheWay(RuntimeError):
    """Replacing these explanations would delete hand labels on their claims."""


def save_explanations(conn, explanations: dict[str, Explanation], prompt_version: str = prompts.PROMPT_VERSION,
                      replace: bool = True) -> dict[str, int]:
    """Store explanations and their claims.

    replace=True (the evaluation) swaps out an older row for the same block,
    variant, model and prompt version, but refuses if its claims carry hand
    labels, since deleting the row would delete the labels too.
    replace=False (the API) keeps a stored row as it is, so a demo request can
    never change evaluation results.
    """
    ids = {}
    key = "block_id = %s AND variant = %s AND model = %s AND prompt_version = %s"
    for variant, exp in explanations.items():
        params = (exp.block_id, variant, exp.model, prompt_version)
        if replace:
            labelled = conn.execute(
                f"SELECT count(*) FROM hand_labels JOIN claims USING (claim_id) JOIN explanations e "
                f"USING (explanation_id) WHERE {key.replace('block_id', 'e.block_id')}", params,
            ).fetchone()[0]
            if labelled:
                conn.rollback()
                raise HandLabelsInTheWay(
                    f"{exp.block_id} {variant}: {labelled} hand-labelled claims would be deleted; "
                    "clear hand_labels first if a new run is really wanted")
            conn.execute(f"DELETE FROM explanations WHERE {key}", params)
        row = conn.execute(
            "INSERT INTO explanations (block_id, variant, provider, model, prompt_version, raw_output, valid_json, "
            "retries, input_tokens, output_tokens, latency_ms) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (block_id, variant, model, prompt_version) DO NOTHING RETURNING explanation_id",
            (exp.block_id, variant, exp.provider, exp.model, prompt_version, exp.raw_output, exp.valid_json,
             exp.retries, exp.input_tokens, exp.output_tokens, exp.latency_ms),
        ).fetchone()
        if row is None:  # replace=False and a stored row exists: keep it
            continue
        exp_id = row[0]
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO claims (explanation_id, position, claim, cited_line_ids, verdict, reasons, kept) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [(exp_id, i, c.claim, c.cited_line_ids, c.check.verdict, json.dumps(c.check.reasons()), c.kept)
                 for i, c in enumerate(exp.claims)],
            )
        ids[variant] = exp_id
    conn.commit()
    return ids

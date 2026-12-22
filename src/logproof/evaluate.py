"""Grounding evaluation harness (FR10).

1. Pick N failed sessions the detector caught on the chronological test split.
2. Explain each one in all four variants and check every claim.
3. Report, per variant, how many shown claims the checker supports and how
   many unsupported claims a reader would see per explanation.
4. Make a blind sheet of claims for hand labelling. Once it is filled in,
   report the checker's precision and recall and the corrected rates.
"""

import csv
import json
import logging
import math
import random
import time
from collections import Counter, defaultdict
from pathlib import Path

from logproof.config import get_settings
from logproof.db import connect, connect_reader, fetch_dicts
from logproof.explain.explainer import (
    VARIANTS,
    Explainer,
    fetch_session,
    save_explanations,
)
from logproof.explain.llm import make_client
from logproof.explain.prompts import PROMPT_VERSION, render_line
from logproof.reports import refuse_to_overwrite_filled, table, write_result

log = logging.getLogger(__name__)

VARIANT_LABELS = {
    "plain": "Plain LLM (no citations)",
    "cited": "Cited (all claims shown)",
    "cited_checked": "Cited + checker",
    "cited_repaired": "Cited + checker + repair",
}
# "cited_checked" repeats the claims of "cited", so it is left out when claims are counted or labelled.
LABELLED_VARIANTS = ("plain", "cited", "cited_repaired")


def pick_sessions(conn, n: int, seed: int, detector: str = "decision_tree") -> list[str]:
    rows = conn.execute(
        """
        SELECT p.block_id
        FROM predictions p
        JOIN detector_runs r USING (run_id)
        JOIN sessions s USING (block_id)
        WHERE r.model = %s AND r.split_name = 'chronological' AND p.predicted AND s.is_anomaly
        ORDER BY p.block_id
        """,
        (detector,),
    ).fetchall()
    pool = [r[0] for r in rows]
    if len(pool) < n:
        raise ValueError(f"only {len(pool)} caught failures available, asked for {n}")
    return random.Random(seed).sample(pool, n)


def run_evaluation(n: int = 100, detector: str = "decision_tree") -> dict:
    settings = get_settings()
    # Evidence lines are read through the read-only database user (NFR7); the
    # writer connection is only used for the LLM cache and for saving results.
    with connect() as conn, connect_reader() as reader:
        blocks = pick_sessions(conn, n, settings.seed, detector)
        # Written first, so a run that stops halfway still says which sessions it covers.
        write_result("eval_sessions.json", [json.dumps(blocks, indent=2)])
        client = make_client(settings, conn=conn)
        explainer = Explainer(client)
        started = time.monotonic()
        for i, block_id in enumerate(blocks, start=1):
            with reader.transaction():
                lines = fetch_session(reader, block_id)
            out = explainer.explain(block_id, lines)
            save_explanations(conn, out)
            shown = ", ".join(f"{variant}={len(e.shown)}/{len(e.claims)}" for variant, e in out.items())
            log.info("[%d/%d] %s: %s (%.0f s elapsed)", i, n, block_id, shown, time.monotonic() - started)
    m = compute_metrics(client.provider, client.model, blocks)
    write_grounding_report(m)
    return m


def _load_claims(conn, model: str, blocks: list[str]) -> list[dict]:
    return fetch_dicts(
        conn,
        """
        SELECT e.block_id, e.variant, e.valid_json, e.retries, e.input_tokens, e.output_tokens, e.latency_ms,
               e.explanation_id, c.claim_id, c.claim, c.verdict, c.kept, h.supported AS label, h.labeled_by
        FROM explanations e
        LEFT JOIN claims c USING (explanation_id)
        LEFT JOIN hand_labels h USING (claim_id)
        WHERE e.model = %s AND e.prompt_version = %s AND e.block_id = ANY(%s)
        """,
        (model, PROMPT_VERSION, blocks),
    )


def _share(flags: list[bool]) -> float | None:
    """Share of True values, or None for an empty list."""
    return sum(flags) / len(flags) if flags else None


def wilson_interval(yes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% range for a rate measured on a small sample."""
    if n == 0:
        return 0.0, 1.0
    p = yes / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    scale = 1 + z * z / n
    return max(0.0, (centre - half) / scale), min(1.0, (centre + half) / scale)


def _checker_quality(rows: list[dict]) -> dict | None:
    """Precision and recall of the checker against hand labels.

    The label sheet is sampled in two groups, claims the checker supports and
    claims it does not. So the rates are computed per group and then weighted by
    how common each group is among all claims.
    """
    claims = [r for r in rows if r["claim_id"] is not None and r["variant"] in LABELLED_VARIANTS]
    labelled = [r for r in claims if r["label"] is not None]
    if not labelled:
        return None

    # The hand labels (True = really supported) of the claims the checker accepted, and of those it rejected.
    accepted = [r["label"] for r in labelled if r["verdict"] == "supported"]
    rejected = [r["label"] for r in labelled if r["verdict"] != "supported"]
    accepted_ok, rejected_ok = accepted.count(True), rejected.count(False)  # the checker was right
    precision = _share(accepted)
    missed = _share(rejected)  # share of rejected claims that are really supported

    recall = None
    if precision is not None and missed is not None:
        share_accepted = sum(r["verdict"] == "supported" for r in claims) / len(claims)
        found, lost = share_accepted * precision, (1 - share_accepted) * missed
        recall = found / (found + lost) if found + lost else None

    # The groups per variant are tiny, so these are only shown next to the
    # pooled rates and never used to correct anything.
    per_variant = {}
    for variant in LABELLED_VARIANTS:
        yes = [r["label"] for r in labelled if r["variant"] == variant and r["verdict"] == "supported"]
        no = [r["label"] for r in labelled if r["variant"] == variant and r["verdict"] != "supported"]
        per_variant[variant] = {"supported_n": len(yes), "supported_agree": yes.count(True),
                                "rejected_n": len(no), "rejected_agree": no.count(False)}
    return {
        "n": len(labelled),
        "labeled_by": sorted({r["labeled_by"] for r in labelled}),
        "precision": precision,
        "rejection_precision": None if missed is None else 1 - missed,
        "recall_weighted": recall,
        "raw_agreement": (accepted_ok + rejected_ok) / len(labelled),
        "precision_range": wilson_interval(accepted_ok, len(accepted)),
        "rejection_precision_range": wilson_interval(rejected_ok, len(rejected)),
        "raw_agreement_range": wilson_interval(accepted_ok + rejected_ok, len(labelled)),
        "per_variant": per_variant,
        # How often a claim is really supported, in each of the two groups.
        "group_rate": {"supported": precision, "not_supported": missed},
    }


def compute_metrics(provider: str, model: str, blocks: list[str]) -> dict:
    settings = get_settings()
    with connect() as conn:
        rows = _load_claims(conn, model, blocks)
    quality = _checker_quality(rows)
    price_in, price_out = settings.llm_price_input_per_mtok, settings.llm_price_output_per_mtok
    out = {"provider": provider, "model": model, "prompt_version": PROMPT_VERSION, "sessions": len(blocks),
           "variants": {}, "checker_quality": quality,
           "price_usd_per_million_tokens": {"input": price_in, "output": price_out}}
    for variant in VARIANTS:
        # one row per claim, so the same explanation appears several times
        claims = [r for r in rows if r["variant"] == variant]
        explanations = list({r["explanation_id"]: r for r in claims}.values())
        claims = [r for r in claims if r["claim_id"] is not None]
        shown = [r for r in claims if r["kept"]]
        verdicts = Counter(r["verdict"] for r in claims)
        shown_supported = sum(r["verdict"] == "supported" for r in shown)
        input_tokens = sum(e["input_tokens"] or 0 for e in explanations)
        output_tokens = sum(e["output_tokens"] or 0 for e in explanations)
        # A cached answer is stored with 0 ms, so it must not pull the average down.
        times = [e["latency_ms"] for e in explanations if e["latency_ms"]]
        n = len(explanations) or 1
        metrics = {
            "explanations": len(explanations),
            "valid_json_rate": sum(e["valid_json"] for e in explanations) / n,
            "explanations_with_retry": sum(e["retries"] > 0 for e in explanations),
            "claims_generated": len(claims),
            "claims_shown": len(shown),
            "supported_generated_rate": verdicts["supported"] / len(claims) if claims else 0,
            "supported_shown_rate": shown_supported / len(shown) if shown else 0,
            "unsupported_shown_per_explanation": (len(shown) - shown_supported) / n,
            "claims_shown_per_explanation": len(shown) / n,
            "explanations_with_a_shown_claim": len({r["explanation_id"] for r in shown}) / n,
            "verdicts_generated": {v: verdicts[v] for v in ("supported", "unsupported", "unverifiable")},
            "input_tokens_per_explanation": input_tokens / n,
            "output_tokens_per_explanation": output_tokens / n,
            "explanations_timed": len(times),
            "latency_ms_per_timed_explanation": sum(times) / len(times) if times else None,
            # tokens of cached answers count too: this is what the call costs when it is not cached
            "cost_usd_per_explanation": (input_tokens * price_in + output_tokens * price_out) / 1e6 / n,
        }
        if quality and None not in quality["group_rate"].values():
            # how many shown claims are really supported, going by the hand labels of their group
            rate = quality["group_rate"]
            really = shown_supported * rate["supported"] + (len(shown) - shown_supported) * rate["not_supported"]
            metrics["estimated_true_supported_shown_rate"] = really / len(shown) if shown else 0
            metrics["estimated_unsupported_shown_per_explanation"] = (len(shown) - really) / n
        out["variants"][variant] = metrics
    return out


def _pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def _range(r) -> str:
    return f"{100 * r[0]:.0f}% to {100 * r[1]:.0f}%"


def write_grounding_report(m: dict) -> Path:
    claim_rows, cost_rows, corrected_rows = [], [], []
    for key, label in VARIANT_LABELS.items():
        x = m["variants"][key]
        claim_rows.append((label, x["claims_generated"], x["claims_shown"], _pct(x["supported_generated_rate"]),
                           _pct(x["supported_shown_rate"]), f"{x['unsupported_shown_per_explanation']:.2f}",
                           _pct(x["explanations_with_a_shown_claim"])))
        ms = x["latency_ms_per_timed_explanation"]
        if ms is not None:
            timed = f"{ms / 1000:.1f} s ({x['explanations_timed']})"
        else:
            timed = "all cached" if x["input_tokens_per_explanation"] else "no extra call"
        cost_rows.append((label, *x["verdicts_generated"].values(), _pct(x["valid_json_rate"]),
                          x["explanations_with_retry"], f"{x['input_tokens_per_explanation']:.0f}",
                          f"{x['output_tokens_per_explanation']:.0f}", timed, f"${x['cost_usd_per_explanation']:.5f}"))
        unsupported = x.get("estimated_unsupported_shown_per_explanation")
        corrected_rows.append((label, _pct(x["supported_shown_rate"]), _pct(x.get("estimated_true_supported_shown_rate")),
                               "n/a" if unsupported is None else f"{unsupported:.2f}"))
    price = m["price_usd_per_million_tokens"]
    lines = [
        "# Grounding results",
        "",
        f"Produced by `logproof evaluate`. Model: `{m['model']}` ({m['provider']}), prompt {m['prompt_version']}, "
        f"{m['sessions']} failed sessions caught by the decision tree on the chronological test split.",
        "",
        "A claim is one sentence. Plain claims are checked against the whole session, cited claims against the "
        "lines they cite. \"Shown\" counts the claims a reader would see. The checked variants hide claims the "
        "checker does not support.",
        "",
        *table(["Variant", "Claims generated", "Claims shown", "Supported (of generated)", "Supported (of shown)",
                "Unsupported shown per explanation", "Explanations with at least one shown claim"], claim_rows),
        "",
        "## Verdict breakdown and cost",
        "",
        *table(["Variant", "Supported", "Unsupported", "Unverifiable", "Valid JSON", "Retries", "Input tokens / expl.",
                "Output tokens / expl.", "LLM time / expl. (number timed)", "Cost / expl."], cost_rows),
        "",
        f"Cost uses ${price['input']:g} per million input tokens and ${price['output']:g} per million "
        "output tokens (settings `LOGPROOF_LLM_PRICE_INPUT_PER_MTOK` and `LOGPROOF_LLM_PRICE_OUTPUT_PER_MTOK`). "
        "Tokens of cached answers are counted, so this is the cost without the cache. "
        "LLM time is averaged over explanations that made a fresh call; answers served from the cache are left "
        "out, and the number timed is in brackets. The last variant's tokens and time are for the repair call "
        "alone and come on top of the cited call.",
        "",
        "## Checker quality against hand labels",
        "",
    ]
    q = m["checker_quality"]
    if not q:
        lines.append("Pending: fill in `results/hand_labels.csv` and run `logproof import-labels`.")
    else:
        lines += [
            f"{q['n']} claims, each read against its evidence lines and labelled on a sheet that hides the checker's verdict. "
            f"Labelled by: {', '.join(q['labeled_by'])}. The rule is in [labelling_rule.md](labelling_rule.md).",
            "",
            *table(["Measure", "Value", "95% range"], [
                ("Precision (claims the checker supports that the labeller also supports)",
                 _pct(q["precision"]), _range(q["precision_range"])),
                ("Rejection precision (claims the checker rejects that the labeller also rejects)",
                 _pct(q["rejection_precision"]), _range(q["rejection_precision_range"])),
                ("Recall, weighted by how common each verdict is", _pct(q["recall_weighted"]), "not computed"),
                ("Raw agreement on the labelled sample", _pct(q["raw_agreement"]), _range(q["raw_agreement_range"])),
            ]),
            "",
            "The same agreement per variant. These groups are very small, so they only give a hint.",
            "",
            *table(["Claims from", "Checker says supported, labeller agrees", "Checker rejects, labeller agrees"],
                   [(VARIANT_LABELS[k].split(" (")[0], f"{c['supported_agree']} of {c['supported_n']}",
                     f"{c['rejected_agree']} of {c['rejected_n']}") for k, c in q["per_variant"].items()]),
            "",
            "The table below corrects every variant with the same pooled rates from the first table.",
            "",
            *table(["Variant", "Supported of shown, by the checker",
                    "Estimated supported of shown, corrected with hand labels",
                    "Estimated unsupported shown per explanation"], corrected_rows),
        ]
    write_result("grounding.json", [json.dumps(m, indent=2)])
    return write_result("grounding.md", lines)


# ---------------------------------------------------------------------------
# Hand labels


LABEL_COLUMN = "supported (yes/no)"


def write_label_sheet(n: int = 50) -> Path:
    """Blind sheet: claims spread over variants and verdicts, with the verdict left out."""
    settings = get_settings()
    path = settings.results_dir / "hand_labels.csv"
    refuse_to_overwrite_filled(path, LABEL_COLUMN)
    blocks = json.loads((settings.results_dir / "eval_sessions.json").read_text())
    with connect() as conn, connect_reader() as reader:
        claims = fetch_dicts(
            conn,
            """
            SELECT c.claim_id, e.variant, e.block_id, c.claim, c.cited_line_ids, c.verdict
            FROM claims c JOIN explanations e USING (explanation_id)
            WHERE e.variant = ANY(%s) AND e.block_id = ANY(%s) AND e.prompt_version = %s AND e.model = %s
              -- a claim that the repair round kept is already there as a "cited" claim
              AND NOT (e.variant = 'cited_repaired' AND c.claim IN (
                    SELECT c2.claim FROM claims c2 JOIN explanations e2 USING (explanation_id)
                    WHERE e2.variant = 'cited' AND e2.block_id = e.block_id AND e2.model = e.model))
            ORDER BY c.claim_id
            """,
            (list(LABELLED_VARIANTS), blocks, PROMPT_VERSION, settings.llm_model),
        )
        # The same number from every group (variant, supported or not), then random ones to fill the sheet.
        groups = defaultdict(list)
        for c in claims:
            groups[c["variant"], "supported" if c["verdict"] == "supported" else "not_supported"].append(c)
        rng = random.Random(settings.seed)
        per_group = max(1, n // max(len(groups), 1))
        picked = []
        for _, group in sorted(groups.items()):
            picked += rng.sample(group, min(per_group, len(group)))
        rest = [c for _, group in sorted(groups.items()) for c in group if c not in picked]
        rng.shuffle(rest)
        picked += rest[: max(0, n - len(picked))]
        rng.shuffle(picked)

        with path.open("w", newline="") as handle:
            w = csv.writer(handle)
            w.writerow(["claim_id", "block_id", "claim", "cited_line_ids", "evidence_lines", LABEL_COLUMN, "note"])
            for c in picked[:n]:
                cited = c["cited_line_ids"]
                with reader.transaction():
                    lines = fetch_session(reader, c["block_id"])
                evidence = "\n".join(render_line(ln) for ln in lines if not cited or ln.line_id in cited)
                if not cited:
                    evidence = "(no citations: judge against the whole session)\n" + evidence
                w.writerow([c["claim_id"], c["block_id"], c["claim"], " ".join(map(str, cited)), evidence, "", ""])
    return path


def _read_sheet(path: Path, labeled_by: str) -> list[dict]:
    """The rows of a label sheet that have a yes or no."""
    model = get_settings().llm_model
    labels = []
    with path.open(newline="") as handle:
        for row in csv.DictReader(handle):
            answer = (row[LABEL_COLUMN] or "").strip().lower()
            if answer in {"yes", "no", "y", "n"}:
                labels.append({"model": model, "block_id": row["block_id"], "claim": row["claim"],
                               "cited_line_ids": [int(x) for x in row["cited_line_ids"].split()],
                               "supported": answer.startswith("y"), "labeled_by": labeled_by,
                               "note": row.get("note") or None})
    return labels


def import_labels(path: Path, labeled_by: str) -> int:
    """Load a filled-in sheet (CSV) or the committed results/hand_labels.json.

    Claims are matched on block, text and cited lines, not on claim_id: IDs
    start again at 1 in a fresh database, so an ID could point at another claim.
    """
    if path.suffix == ".json":
        labels = json.loads(path.read_text())
    else:
        labels = _read_sheet(path, labeled_by)
        if labels:  # a copy without raw log lines, so the labels can be committed (NFR10)
            path.with_suffix(".json").write_text(json.dumps(labels, indent=2) + "\n")
    matched = 0
    with connect() as conn:
        for item in labels:
            saved = conn.execute(
                """
                INSERT INTO hand_labels (claim_id, supported, labeled_by, note)
                SELECT c.claim_id, %(supported)s, %(labeled_by)s, %(note)s
                FROM claims c JOIN explanations e USING (explanation_id)
                WHERE e.block_id = %(block_id)s AND c.claim = %(claim)s AND c.cited_line_ids = %(cited_line_ids)s::bigint[]
                  AND e.prompt_version = %(prompt_version)s AND e.model = %(model)s AND e.variant = ANY(%(variants)s)
                ORDER BY c.claim_id LIMIT 1
                ON CONFLICT (claim_id) DO UPDATE SET supported = EXCLUDED.supported,
                    labeled_by = EXCLUDED.labeled_by, note = EXCLUDED.note, labeled_at = now()
                """,
                {**item, "prompt_version": PROMPT_VERSION, "variants": list(LABELLED_VARIANTS)},
            ).rowcount
            matched += saved
            if not saved:
                log.warning("no stored claim matches this label: %s: %s", item["block_id"], item["claim"][:80])
        conn.commit()
    if matched < len(labels):
        log.warning("%d of %d labels match no stored claim (the model answered differently in this database)",
                    len(labels) - matched, len(labels))
    return matched

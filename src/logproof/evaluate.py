"""Grounding evaluation harness (FR10).

1. Pick N failed sessions the detector caught on the chronological test split.
2. Explain each one in all four variants and check every claim.
3. Report, per variant, how many shown claims the checker supports and how
   many unsupported claims a reader would see per explanation.
4. Make a blind sheet of claims for hand labelling. Once it is filled in,
   report the checker's precision and recall and the corrected rates.
"""

from __future__ import annotations

import csv
import json
import logging
import math
import random
import time
from collections import defaultdict
from pathlib import Path

from logproof.config import get_settings
from logproof.db import connect, connect_reader
from logproof.explain.explainer import (
    VARIANTS,
    Explainer,
    fetch_session,
    save_explanations,
)
from logproof.explain.llm import make_client
from logproof.explain.prompts import PROMPT_VERSION, render_line

log = logging.getLogger(__name__)

VARIANT_LABELS = {
    "plain": "Plain LLM (no citations)",
    "cited": "Cited (all claims shown)",
    "cited_checked": "Cited + checker",
    "cited_repaired": "Cited + checker + repair",
}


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
        settings.results_dir.mkdir(parents=True, exist_ok=True)
        (settings.results_dir / "eval_sessions.json").write_text(json.dumps(blocks, indent=2))
        client = make_client(settings, conn=conn)
        explainer = Explainer(client)
        started = time.monotonic()
        for i, block_id in enumerate(blocks, start=1):
            with reader.transaction():
                lines = fetch_session(reader, block_id)
            out = explainer.explain(block_id, lines)
            save_explanations(conn, out)
            elapsed = time.monotonic() - started
            log.info("[%d/%d] %s: %s (%.0f s elapsed)", i, n, block_id,
                     ", ".join(f"{v}={sum(c.kept for c in e.claims)}/{len(e.claims)}" for v, e in out.items()),
                     elapsed)
    return compute_metrics(client.provider, client.model, blocks)


def _load_claims(conn, model: str, blocks: list[str]) -> list[dict]:
    rows = conn.execute(
        """
        SELECT e.block_id, e.variant, e.valid_json, e.retries, e.input_tokens, e.output_tokens, e.latency_ms,
               e.explanation_id, c.claim_id, c.claim, c.verdict, c.kept, h.supported, h.labeled_by
        FROM explanations e
        LEFT JOIN claims c USING (explanation_id)
        LEFT JOIN hand_labels h USING (claim_id)
        WHERE e.model = %s AND e.prompt_version = %s AND e.block_id = ANY(%s)
        """,
        (model, PROMPT_VERSION, blocks),
    ).fetchall()
    cols = ["block_id", "variant", "valid_json", "retries", "input_tokens", "output_tokens", "latency_ms",
            "explanation_id", "claim_id", "claim", "verdict", "kept", "label", "labeled_by"]
    return [dict(zip(cols, r, strict=True)) for r in rows]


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

    The hand-label sample is stratified by verdict, so rates are computed per
    verdict and then weighted by how common each verdict is among all claims.
    """
    labelled = [r for r in rows if r["claim_id"] is not None and r["label"] is not None]
    # each claim once (cited and cited_checked share claims text but have their own rows)
    seen, unique = set(), []
    for r in labelled:
        if r["claim_id"] not in seen:
            seen.add(r["claim_id"])
            unique.append(r)
    if not unique:
        return None
    by_verdict = defaultdict(list)
    for r in unique:
        by_verdict[r["verdict"]].append(bool(r["label"]))
    rate = {v: sum(xs) / len(xs) for v, xs in by_verdict.items()}
    all_claims = [r for r in rows if r["claim_id"] is not None and r["variant"] in ("plain", "cited", "cited_repaired")]
    prevalence = defaultdict(int)
    for r in all_claims:
        prevalence[r["verdict"]] += 1
    total = sum(prevalence.values()) or 1
    p_sup = prevalence["supported"] / total
    p_not = 1 - p_sup
    prec = rate.get("supported")
    yes_given_not = None
    not_sup = by_verdict.get("unsupported", []) + by_verdict.get("unverifiable", [])
    if not_sup:
        yes_given_not = sum(not_sup) / len(not_sup)
    recall = None
    if prec is not None and yes_given_not is not None and (p_sup * prec + p_not * yes_given_not) > 0:
        recall = p_sup * prec / (p_sup * prec + p_not * yes_given_not)
    tp = sum(by_verdict.get("supported", []))
    raw = {
        "labelled_claims": len(unique),
        "agree": tp + sum(not x for x in not_sup),
    }
    # Same two counts per variant. The groups are tiny, so these are only shown
    # next to the pooled rates and never used to correct anything.
    per_variant = {}
    for variant in ("plain", "cited", "cited_repaired"):
        mine = [r for r in unique if r["variant"] == variant]
        sup = [bool(r["label"]) for r in mine if r["verdict"] == "supported"]
        rej = [not r["label"] for r in mine if r["verdict"] != "supported"]
        per_variant[variant] = {"supported_n": len(sup), "supported_agree": sum(sup),
                                "rejected_n": len(rej), "rejected_agree": sum(rej)}
    n_sup = len(by_verdict.get("supported", []))
    return {
        "n": len(unique),
        "labeled_by": sorted({r["labeled_by"] for r in unique}),
        "per_verdict": {v: {"n": len(xs), "labelled_supported_rate": rate[v]} for v, xs in by_verdict.items()},
        "precision": prec,
        "rejection_precision": None if yes_given_not is None else 1 - yes_given_not,
        "recall_weighted": recall,
        "raw_agreement": raw["agree"] / raw["labelled_claims"],
        "precision_range": wilson_interval(tp, n_sup),
        "rejection_precision_range": wilson_interval(sum(not x for x in not_sup), len(not_sup)),
        "raw_agreement_range": wilson_interval(raw["agree"], len(unique)),
        "per_variant": per_variant,
        "rate": rate,
        # The sheet is sampled in these two groups, so corrections use them too.
        "group_rate": {"supported": prec, "not_supported": yes_given_not},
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
        vrows = [r for r in rows if r["variant"] == variant]
        exps = {r["explanation_id"]: r for r in vrows}
        claims = [r for r in vrows if r["claim_id"] is not None]
        shown = [r for r in claims if r["kept"]]
        n_exp = len(exps) or 1
        # A cached answer is stored with 0 ms, so it must not pull the average down.
        fresh = [e["latency_ms"] for e in exps.values() if e["latency_ms"]]
        sup_shown = sum(r["verdict"] == "supported" for r in shown)
        unsup_shown = len(shown) - sup_shown
        metrics = {
            "explanations": len(exps),
            "valid_json_rate": sum(e["valid_json"] for e in exps.values()) / n_exp,
            "explanations_with_retry": sum(e["retries"] > 0 for e in exps.values()),
            "claims_generated": len(claims),
            "claims_shown": len(shown),
            "supported_generated_rate": (sum(r["verdict"] == "supported" for r in claims) / len(claims)) if claims else 0,
            "supported_shown_rate": sup_shown / len(shown) if shown else 0,
            "unsupported_shown_per_explanation": unsup_shown / n_exp,
            "claims_shown_per_explanation": len(shown) / n_exp,
            "explanations_with_a_shown_claim": sum(
                any(r["kept"] for r in claims if r["explanation_id"] == eid) for eid in exps) / n_exp,
            "verdicts_generated": {v: sum(r["verdict"] == v for r in claims) for v in ("supported", "unsupported", "unverifiable")},
            "input_tokens_per_explanation": sum(e["input_tokens"] or 0 for e in exps.values()) / n_exp,
            "output_tokens_per_explanation": sum(e["output_tokens"] or 0 for e in exps.values()) / n_exp,
            "explanations_timed": len(fresh),
            "latency_ms_per_timed_explanation": sum(fresh) / len(fresh) if fresh else None,
            # tokens of cached answers count too: this is what the call costs when it is not cached
            "cost_usd_per_explanation": sum((e["input_tokens"] or 0) * price_in + (e["output_tokens"] or 0) * price_out
                                            for e in exps.values()) / 1e6 / n_exp,
        }
        group = quality["group_rate"] if quality else {}
        if group.get("supported") is not None and group.get("not_supported") is not None:
            # chance that a shown claim is really supported, from the hand labels of its group
            really = [group["supported"] if r["verdict"] == "supported" else group["not_supported"] for r in shown]
            metrics["estimated_true_supported_shown_rate"] = sum(really) / len(shown) if shown else 0
            metrics["estimated_unsupported_shown_per_explanation"] = sum(1 - x for x in really) / n_exp
        out["variants"][variant] = metrics
    write_grounding_report(out)
    return out


def _pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def _range(r) -> str:
    return f"{100 * r[0]:.0f}% to {100 * r[1]:.0f}%"


def write_grounding_report(m: dict) -> Path:
    settings = get_settings()
    v = m["variants"]
    lines = [
        "# Grounding results",
        "",
        f"Produced by `logproof evaluate`. Model: `{m['model']}` ({m['provider']}), prompt {m['prompt_version']}, "
        f"{m['sessions']} failed sessions caught by the decision tree on the chronological test split.",
        "",
        "A claim is one sentence. Plain claims are checked against the whole session; cited claims against the "
        "lines they cite. \"Shown\" means what a reader would see: the checked variants hide claims the checker "
        "does not support.",
        "",
        "| Variant | Claims generated | Claims shown | Supported (of generated) | Supported (of shown) | "
        "Unsupported shown per explanation | Explanations with at least one shown claim |",
        "|---|---|---|---|---|---|---|",
    ]
    for key in VARIANTS:
        x = v[key]
        lines.append(
            f"| {VARIANT_LABELS[key]} | {x['claims_generated']} | {x['claims_shown']} | "
            f"{_pct(x['supported_generated_rate'])} | {_pct(x['supported_shown_rate'])} | "
            f"{x['unsupported_shown_per_explanation']:.2f} | {_pct(x['explanations_with_a_shown_claim'])} |"
        )
    lines += ["", "## Verdict breakdown and cost", "",
              "| Variant | Supported | Unsupported | Unverifiable | Valid JSON | Retries | Input tokens / expl. | "
              "Output tokens / expl. | LLM time / expl. (number timed) | Cost / expl. |", "|---|---|---|---|---|---|---|---|---|---|"]
    for key in VARIANTS:
        x = v[key]
        d = x["verdicts_generated"]
        ms = x["latency_ms_per_timed_explanation"]
        if ms is not None:
            timed = f"{ms / 1000:.1f} s ({x['explanations_timed']})"
        else:
            timed = "all cached" if x["input_tokens_per_explanation"] else "no extra call"
        lines.append(
            f"| {VARIANT_LABELS[key]} | {d['supported']} | {d['unsupported']} | {d['unverifiable']} | "
            f"{_pct(x['valid_json_rate'])} | {x['explanations_with_retry']} | {x['input_tokens_per_explanation']:.0f} | "
            f"{x['output_tokens_per_explanation']:.0f} | {timed} | "
            f"${x['cost_usd_per_explanation']:.5f} |"
        )
    price = m["price_usd_per_million_tokens"]
    lines += ["", f"Cost uses ${price['input']:g} per million input tokens and ${price['output']:g} per million "
              "output tokens (settings `LOGPROOF_LLM_PRICE_INPUT_PER_MTOK` and `LOGPROOF_LLM_PRICE_OUTPUT_PER_MTOK`). "
              "Tokens of cached answers are counted, so this is the cost without the cache. "
              "LLM time is averaged over explanations that made a fresh call; answers served from the cache are left "
              "out, and the number timed is in brackets. The last variant's tokens and time are for the repair call "
              "alone and come on top of the cited call."]
    q = m.get("checker_quality")
    lines += ["", "## Checker quality against hand labels", ""]
    if not q:
        lines.append("Pending: fill in `results/hand_labels.csv` and run `logproof import-labels`.")
    else:
        lines += [
            f"{q['n']} claims, each read against its evidence lines and labelled on a sheet that hides the checker's verdict. "
            f"Labelled by: {', '.join(q['labeled_by'])}. The rule is in [labelling_rule.md](labelling_rule.md).",
            "",
            "| Measure | Value | 95% range |",
            "|---|---|---|",
            f"| Precision (claims the checker supports that the labeller also supports) | {_pct(q['precision'])} | {_range(q['precision_range'])} |",
            f"| Rejection precision (claims the checker rejects that the labeller also rejects) | {_pct(q['rejection_precision'])} | {_range(q['rejection_precision_range'])} |",
            f"| Recall, weighted by how common each verdict is | {_pct(q['recall_weighted'])} | not computed |",
            f"| Raw agreement on the labelled sample | {_pct(q['raw_agreement'])} | {_range(q['raw_agreement_range'])} |",
            "",
            "The same agreement per variant. The groups are very small, so read these as a hint, not a result.",
            "",
            "| Claims from | Checker says supported, labeller agrees | Checker rejects, labeller agrees |",
            "|---|---|---|",
            *[f"| {VARIANT_LABELS[k].split(' (')[0]} | {c['supported_agree']} of {c['supported_n']} | "
              f"{c['rejected_agree']} of {c['rejected_n']} |" for k, c in q["per_variant"].items()],
            "",
            "The table below corrects every variant with the same pooled rates from the first table.",
            "",
            "| Variant | Supported of shown, by the checker | Estimated supported of shown, corrected with hand labels | "
            "Estimated unsupported shown per explanation |",
            "|---|---|---|---|",
        ]
        for key in VARIANTS:
            x = v[key]
            est_unsup = x.get("estimated_unsupported_shown_per_explanation")
            lines.append(f"| {VARIANT_LABELS[key]} | {_pct(x['supported_shown_rate'])} | "
                         f"{_pct(x.get('estimated_true_supported_shown_rate'))} | "
                         f"{'n/a' if est_unsup is None else f'{est_unsup:.2f}'} |")
    path = settings.results_dir / "grounding.md"
    settings.results_dir.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    (settings.results_dir / "grounding.json").write_text(json.dumps(m, indent=2, default=str))
    return path


# ---------------------------------------------------------------------------
# Hand labels


LABEL_COLUMN = "supported (yes/no)"


def refuse_to_overwrite_filled(path: Path, column: str) -> None:
    """Stop before a sheet that someone has filled in is replaced by a blank one."""
    if path.exists():
        with path.open(newline="") as handle:
            if any((row.get(column) or "").strip() for row in csv.DictReader(handle)):
                raise FileExistsError(f"{path} is already filled in; move it away first to make a new sheet")


def write_label_sheet(n: int = 50) -> Path:
    """Blind sheet: claims spread over variants and verdicts, verdict hidden."""
    settings = get_settings()
    rng = random.Random(settings.seed)
    blocks = json.loads((settings.results_dir / "eval_sessions.json").read_text())
    with connect() as conn, connect_reader() as reader:
        rows = conn.execute(
            """
            SELECT c.claim_id, e.variant, e.block_id, c.claim, c.cited_line_ids, c.verdict
            FROM claims c JOIN explanations e USING (explanation_id)
            WHERE e.variant IN ('plain', 'cited', 'cited_repaired') AND e.block_id = ANY(%s)
              AND e.prompt_version = %s AND e.model = %s
              AND NOT (e.variant = 'cited_repaired' AND c.claim IN (
                    SELECT c2.claim FROM claims c2 JOIN explanations e2 USING (explanation_id)
                    WHERE e2.variant = 'cited' AND e2.block_id = e.block_id AND e2.model = e.model))
            ORDER BY c.claim_id
            """,
            (blocks, PROMPT_VERSION, settings.llm_model),
        ).fetchall()
        strata = defaultdict(list)
        for r in rows:
            group = "supported" if r[5] == "supported" else "not_supported"
            strata[(r[1], group)].append(r)
        keys = sorted(strata)
        picked = []
        per = max(1, n // max(len(keys), 1))
        for k in keys:
            picked += rng.sample(strata[k], min(per, len(strata[k])))
        rest = [r for k in keys for r in strata[k] if r not in picked]
        rng.shuffle(rest)
        picked += rest[: max(0, n - len(picked))]
        rng.shuffle(picked)

        path = settings.results_dir / "hand_labels.csv"
        refuse_to_overwrite_filled(path, LABEL_COLUMN)
        with path.open("w", newline="") as handle:
            w = csv.writer(handle)
            w.writerow(["claim_id", "block_id", "claim", "cited_line_ids", "evidence_lines",
                        LABEL_COLUMN, "note"])
            for claim_id, _variant, block_id, claim, cited, _verdict in picked[:n]:
                with reader.transaction():
                    lines = fetch_session(reader, block_id)
                shown = [ln for ln in lines if ln.line_id in set(cited)] if cited else lines
                evidence = "\n".join(render_line(ln) for ln in shown)
                if not cited:
                    evidence = "(no citations: judge against the whole session)\n" + evidence
                w.writerow([claim_id, block_id, claim, " ".join(map(str, cited)), evidence, "", ""])
    return path


def import_labels(path: Path, labeled_by: str) -> int:
    """Load a filled-in sheet (CSV) or the committed results/hand_labels.json.

    Claims are matched on block, text and cited lines, not on claim_id: IDs
    start again at 1 in a fresh database, so an ID could point at another claim.
    """
    if path.suffix == ".json":
        labels = json.loads(path.read_text())
    else:
        model = get_settings().llm_model
        labels = []
        with path.open(newline="") as handle:
            for row in csv.DictReader(handle):
                value = (row[LABEL_COLUMN] or "").strip().lower()
                if value in {"yes", "no", "y", "n"}:
                    labels.append({"model": model, "block_id": row["block_id"], "claim": row["claim"],
                                   "cited_line_ids": [int(x) for x in row["cited_line_ids"].split()],
                                   "supported": value.startswith("y"), "labeled_by": labeled_by,
                                   "note": row.get("note") or None})
    matched = 0
    with connect() as conn:
        for item in labels:
            found = conn.execute(
                "SELECT c.claim_id FROM claims c JOIN explanations e USING (explanation_id) "
                "WHERE e.block_id = %s AND c.claim = %s AND c.cited_line_ids = %s::bigint[] AND e.prompt_version = %s AND e.model = %s "
                "AND e.variant IN ('plain', 'cited', 'cited_repaired') ORDER BY c.claim_id LIMIT 1",
                (item["block_id"], item["claim"], item["cited_line_ids"], PROMPT_VERSION, item["model"]),
            ).fetchone()
            if not found:
                log.warning("no stored claim matches this label: %s: %s", item["block_id"], item["claim"][:80])
                continue
            matched += 1
            conn.execute(
                "INSERT INTO hand_labels (claim_id, supported, labeled_by, note) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (claim_id) DO UPDATE SET supported = EXCLUDED.supported, "
                "labeled_by = EXCLUDED.labeled_by, note = EXCLUDED.note, labeled_at = now()",
                (found[0], item["supported"], item["labeled_by"], item["note"]),
            )
        conn.commit()
    if labels and path.suffix != ".json":
        # A copy without raw log lines, so the labels can be committed (NFR10).
        path.with_suffix(".json").write_text(json.dumps(labels, indent=2) + "\n")
    if matched < len(labels):
        log.warning("%d of %d labels match no stored claim (the model answered differently in this database)",
                    len(labels) - matched, len(labels))
    return matched

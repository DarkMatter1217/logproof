"""Prompts and session rendering for the explainer.

All variants share the same system prompt and the same rendering of the
session, so the only thing that changes between "plain" and "cited" is the
request for line citations and JSON output.
"""

from __future__ import annotations

import re
from collections import Counter

from logproof.check.checker import EvidenceLine

PROMPT_VERSION = "v1"
MAX_LINES_SHOWN = 60

SYSTEM = (
    "You help on-call engineers find the root cause of failures in Hadoop HDFS logs. "
    "A detector has flagged one block session (all log lines that mention one block ID) as abnormal. "
    "Base everything you say on the log lines you are given. Each line starts with its line ID, "
    "for example L28069."
)

PLAIN_TASK = (
    "Explain in 3 to 5 sentences why this block session looks like a failure and what the most likely "
    "root cause is. Write plain prose, no lists, no headings."
)

CITED_TASK = (
    "Explain why this block session looks like a failure and what the most likely root cause is. "
    "Answer as JSON with 3 to 5 claims. Each claim is one sentence that states one thing, and "
    "cited_line_ids lists the IDs (numbers only, without the L) of the lines that directly show it. "
    "Only say what the cited lines show: if you mention a block ID, a node IP, an exception, an event, "
    "a time, an order (before/after) or a count, it must be visible in the cited lines."
)

REPAIR_TASK = (
    "An automatic checker compared some of your claims with the log lines and found problems. "
    "For each claim below, either rewrite it so that everything it mentions (block IDs, node IPs, "
    "exceptions, events, times, order, counts) is visible in the lines it cites, or leave it out if the "
    "lines cannot support it. Do not add new claims. Answer as JSON in the same format."
)

CLAIMS_SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim": {"type": "string"},
                    "cited_line_ids": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["claim", "cited_line_ids"],
            },
        }
    },
    "required": ["claims"],
}


def render_line(ln: EvidenceLine) -> str:
    return f"L{ln.line_id} | {ln.ts:%Y-%m-%d %H:%M:%S} | {ln.level} | {ln.component} | {ln.content}"


def render_session(block_id: str, lines: list[EvidenceLine], templates: dict[int, int] | None = None) -> str:
    """Show the session to the model. Long sessions are shortened: every
    unusual line is kept and long runs of repeated routine lines are summarised
    (the summary still gives the line ID range so they can be cited)."""
    header = f"Block session {block_id}: {len(lines)} lines, " \
             f"{lines[0].ts:%Y-%m-%d %H:%M:%S} to {lines[-1].ts:%Y-%m-%d %H:%M:%S}.\n"
    if len(lines) <= MAX_LINES_SHOWN:
        return header + "\n".join(render_line(ln) for ln in lines)

    def shape(ln: EvidenceLine) -> str:
        return re.sub(r"blk_-?\d+|\d+(\.\d+)*(:\d+)?", "#", ln.content)

    counts = Counter(shape(ln) for ln in lines)
    keep = set()
    for i, ln in enumerate(lines):
        if i < 8 or i >= len(lines) - 8 or ln.level != "INFO" or counts[shape(ln)] <= 3:
            keep.add(i)
    out, run = [], []

    def flush():
        if run:
            first, last = lines[run[0]], lines[run[-1]]
            out.append(f"... {len(run)} more routine lines like L{first.line_id} "
                       f"(\"{first.content[:80]}\"), L{first.line_id} to L{last.line_id} ...")
            run.clear()

    for i, ln in enumerate(lines):
        if i in keep:
            flush()
            out.append(render_line(ln))
        else:
            run.append(i)
    flush()
    return header + "\n".join(out)


def plain_prompt(session_text: str) -> str:
    return f"{PLAIN_TASK}\n\n{session_text}"


def cited_prompt(session_text: str) -> str:
    return f"{CITED_TASK}\n\n{session_text}"


def repair_prompt(session_text: str, failed: list[tuple[str, list[int], list[str]]]) -> str:
    items = []
    for i, (claim, cited, problems) in enumerate(failed, start=1):
        items.append(f"{i}. Claim: {claim}\n   Cited: {cited}\n   Problems: " + "; ".join(problems))
    return f"{REPAIR_TASK}\n\nClaims to fix:\n" + "\n".join(items) + f"\n\n{session_text}"


SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'(])")


def split_sentences(text: str) -> list[str]:
    """Split plain prose into sentences. One sentence counts as one claim."""
    text = re.sub(r"^\s*(?:[-*#>]+|\d+[.)])\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*|__|`", "", text)
    text = " ".join(text.split())
    return [s.strip() for s in SENTENCE_RE.split(text) if len(s.strip()) > 3]

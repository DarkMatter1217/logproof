"""Rule-based claim checker (FR9).

A claim is a single sentence about a session. The checker pulls out the
things a claim says that can be checked against log lines, and checks each one:

    R1 citations   cited line IDs exist and belong to this session
    R2 entities    block IDs, IPs (nodes), exception names, log levels,
                   components, line IDs and long numbers named in the claim
                   appear in the evidence lines
    R3 events      HDFS events the claim describes (deleted, timed out,
                   interrupted, replicated, ...) appear in the evidence lines
    R4 absence     events the claim says did NOT happen are missing from the
                   whole session
    R5 order       "A before B" / "after A, B" claims match the timestamps
                   (and line order) of the evidence lines
    R6 times       clock times, dates and durations in the claim match the
                   evidence lines
    R7 counts      "N times" / "three exceptions" / "two datanodes" match

Evidence is the cited lines for cited explanations, and the whole session for
plain explanations (which have no citations). Absence is always checked
against the whole session, because "X never happened" is a session fact.

Verdicts:
    supported     at least one check applied and every check passed
    unsupported   at least one check failed
    unverifiable  nothing in the claim could be checked (for example pure
                  speculation such as "this suggests a configuration issue")
Only "supported" claims are shown in the checked output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

# ---------------------------------------------------------------------------
# Data types


@dataclass(frozen=True)
class EvidenceLine:
    line_id: int
    ts: datetime
    level: str
    component: str
    content: str

    @property
    def text(self) -> str:
        return f"{self.level} {self.component}: {self.content}"


@dataclass
class RuleResult:
    rule: str
    passed: bool
    detail: str


@dataclass
class CheckResult:
    verdict: str
    results: list[RuleResult] = field(default_factory=list)

    @property
    def supported(self) -> bool:
        return self.verdict == "supported"

    def reasons(self) -> list[dict]:
        return [{"rule": r.rule, "passed": r.passed, "detail": r.detail} for r in self.results]

    def failures(self) -> list[RuleResult]:
        return [r for r in self.results if not r.passed]


# ---------------------------------------------------------------------------
# Vocabulary

BLOCK_RE = re.compile(r"blk_-?\d+")
IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})(?::(\d+))?\b")
EXC_RE = re.compile(r"\b(?:[a-z]+\.)*([A-Z][A-Za-z]*(?:Exception|Error))\b")
LINE_REF_RE = re.compile(r"\b(?:line|lines|L)\s?#?(\d{1,8})\b", re.IGNORECASE)
LEVEL_RE = re.compile(r"\b(INFO|WARN|WARNING|ERROR|FATAL)\b")
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?\b")
DATE_RE = re.compile(r"\b(2008)-(\d{2})-(\d{2})\b|\bNov(?:ember)?\.? (\d{1,2})\b", re.IGNORECASE)
DURATION_RE = re.compile(
    r"\b(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)\s*"
    r"(milliseconds?|ms|seconds?|secs?|minutes?|mins?|hours?|hrs?)\b",
    re.IGNORECASE,
)
BIG_NUMBER_RE = re.compile(r"(?<![\w.:/-])(\d{4,})(?![\w:]|\.\d)")

COMPONENTS = {
    # FSDataset and DataBlockScanner are DataNode classes; every IP in HDFS_v1 is a datanode
    "datanode": r"datanode|fsdataset|datablockscanner|\d+\.\d+\.\d+\.\d+",
    "namenode": r"fsnamesystem|namesystem|namenode",
    "namesystem": r"namesystem",
    "packetresponder": r"packetresponder",
    "dataxceiver": r"dataxceiver",
    "datablockscanner": r"datablockscanner",
    "pendingreplicationmonitor": r"pendingreplicationmonitor",
    "fsdataset": r"fsdataset",
}

# concept name -> (pattern that finds it in a claim, pattern that finds it in a log line)
CONCEPTS: dict[str, tuple[str, str]] = {
    "exception":       (r"\bexceptions?\b|\berrors?\b", r"exception|error"),
    # "failed" is an interpretation; any line that shows something going wrong backs it.
    "failure":         (r"\bfail(?:s|ed|ing|ures?)?\b|\bunsuccessful\b|\brejected\b",
                        r"exception|error|fail|does not belong|not found|timed out|timeout|interrupt|cannot|"
                        r"could not|broken|reset|unexpected|no route|redundant|already existing|empty packet"),
    "interrupted":     (r"\binterrupt\w*", r"interrupt|interruped"),
    "timeout":         (r"\btime(?:d)?[ -]?outs?\b|\btimeouts?\b", r"timeout|timed out"),
    "terminating":     (r"\bterminat\w*", r"terminating"),
    "deleted":         (r"\bdelet\w*|\bremov\w*", r"delet|removing"),
    # A block written to several datanodes through the pipeline is replicated,
    # so receiving/stored lines back "replicated to N nodes" as well.
    "replication":     (r"\breplicat\w*", r"replicat|receiving block|received block|blockmap updated"),
    "allocated":       (r"\balloca\w*", r"allocateblock"),
    "received":        (r"\breceiv\w*", r"receiv"),
    "served":          (r"\bserv(?:ed|ing|e)\b", r"served|serving"),
    "verified":        (r"\bverif\w*", r"verification"),
    "transfer":        (r"\btransfer\w*|\btransmit\w*", r"transfer|transmitted|serv|receiv|writ"),
    "redundant":       (r"\bredundant\b|\bduplicate\w*", r"redundant"),
    "orphan":          (r"\b(?:does(?: not|n't)|do not|did not|no longer|not) belong\w*|\borphan\w*|"
                        r"\bno (?:owning |parent )?file\b",
                        r"does not belong"),
    "empty_packet":    (r"\bempty packets?\b", r"empty packet"),
    "invalidated":     (r"\binvalid(?:set|ated| set)?\b", r"invalidset"),
    "connection_reset": (r"\bconnection (?:was )?reset\b|\breset by peer\b", r"connection reset"),
    "broken_pipe":     (r"\bbroken pipe\b", r"broken pipe"),
    "eof":             (r"\beof\b|\bend[ -]of[ -](?:file|stream)\b", r"eofexception"),
    "not_found":       (r"\b(?:not|no longer) (?:be |being |been )?(?:found|present|located)\b|\bvolume ?maps?\b|\bblock ?info\b|"
                        r"\bmissing (?:from )?(?:the |its |their )?(?:volume ?maps?|block ?info)\b|\bmissing from\b",
                        r"not found"),
    "mirror":          (r"\bmirror\w*", r"mirror"),
    "already_exists":  (r"\balready exist\w*", r"already existing"),
    "reopen":          (r"\breopen\w*", r"reopen"),
    "offset":          (r"\boffsets?\b", r"offset"),
    "stored":          (r"\bblockmap\b|\baddstoredblock\b|\bstored\b|\bblock ?map\b", r"addstoredblock|blockmap"),
    "could_not_read":  (r"\bcould not read\b|\bunable to read\b", r"could not read"),
    "no_route":        (r"\bno route\b|\bunreachable\b", r"no route"),
    "closed":          (r"\bclosed\b", r"closed"),
    # DataXceiver logs "Receiving block" from inside writeBlock, so receiving lines show a write too.
    "write":           (r"\bwrit(?:e|es|ing|ten)\b|\bwriteblock\b", r"write|writing|written|receiving block|received block"),
    "socket":          (r"\bsocket\w*|\bchannel\w*", r"socket|channel"),
    "network":         (r"\bnetwork\w*|\bconnectivity\b", r"socket|connection|channel|route|peer"),
    # Causes that HDFS_v1 never logs. A claim that asserts one of these is
    # unsupported unless the evidence really says so.
    "disk":            (r"\bdisks? (?:failure|fault|error|problem|issue|full|space|corruption|usage|quota|i/?o)\w*|"
                        r"\bdisks? (?:is|was|were|are|became|got|being) (?:nearly |almost )?(?:full|failing|faulty|bad)\b|"
                        r"\b(?:full|failing|failed|faulty|bad|broken|corrupt(?:ed)?|slow) (?:local )?disks?\b|"
                        r"\bdisk[- ](?:full|related)\b|\blow disk\b|"
                        r"\bout of (?:disk|space)\b|\bstorage (?:failure|fault|error|full|space)\b", r"\bdisk\b|no space"),
    "memory":          (r"\bmemory\b|\bheap\b|\boom\b", r"memory"),
    "cpu_load":        (r"\bcpu\b|\boverload\w*|\bcongest\w*|\bhigh load\b", r"\bcpu\b|overload|congest"),
    "hardware":        (r"\bhardware\b|\bpower\b", r"hardware|power"),
    "garbage_collection": (r"\bgarbage collect\w*|\bgc pause\b", r"\bgc\b|garbage"),
    "permission":      (r"\bpermissions?\b|\bunauthori[sz]ed\b|\baccess denied\b", r"permission|denied"),
    "configuration":   (r"\bmisconfigur\w*|\bconfiguration (?:error|issue|problem)\b", r"config"),
    "crash":           (r"\bcrash\w*", r"crash"),
    "corrupt":         (r"\bcorrupt\w*", r"corrupt"),
    "restart":         (r"\brestart\w*|\breboot\w*", r"restart|reboot"),
    "race_condition":  (r"\brace conditions?\b|\btiming (?:issue|problem|error)s?\b", r"\brace\b"),
    "integrity":       (r"\bintegrity\b|\bchecksum\w*", r"integrity|checksum"),
    "exhaustion":      (r"\bexhaust\w*", r"exhaust"),
}
_CLAIM_CONCEPTS = {k: re.compile(v[0], re.IGNORECASE) for k, v in CONCEPTS.items()}
_EVID_CONCEPTS = {k: re.compile(v[1], re.IGNORECASE) for k, v in CONCEPTS.items()}
# Some evidence patterns are broad on purpose ("replicated" is backed by the
# pipeline's receiving lines). For "X never happened" a narrower pattern is
# used, so a claim like "no replication status update" is judged on the
# replication lines only.
_ABSENCE_CONCEPTS = {
    "replication": re.compile(r"replicat|blockmap updated|addstoredblock", re.IGNORECASE),
    "transfer": re.compile(r"transfer|transmitted", re.IGNORECASE),
    "failure": re.compile(r"exception|error|fail|timed out|timeout|interrupt|cannot|could not|broken|reset|unexpected",
                          re.IGNORECASE),
}

NEGATION_RE = re.compile(
    r"\b(?:no|not|never|without|missing|absent|absence of|lack(?:s|ed|ing)?(?: of)?|"
    r"did not|didn't|does not|doesn't|was not|wasn't|were not|weren't|has not|hasn't|"
    r"have not|haven't|none|rather than|instead of)\b",
    re.IGNORECASE,
)
# A concept is negated if a negation word appears shortly before it in the same clause.
NEGATION_WINDOW = 6
CLAUSE_BREAK_RE = re.compile(r"[,;:]| but | and then | while | whereas | although | because ", re.IGNORECASE)
# "could not be deleted" says a deletion was tried and went wrong, not that no
# deletion shows up in the log. Such a concept is checked as present, and the
# evidence must also show something going wrong.
INABILITY_RE = re.compile(r"\b(?:could not|couldn't|cannot|can not|can't|(?:was |were )?unable to)\b", re.IGNORECASE)

BEFORE_RE = re.compile(r"\b(before|prior to|preceding|preceded)\b", re.IGNORECASE)
AFTER_RE = re.compile(r"\b(after|followed by|then|subsequently|later|afterwards|following)\b", re.IGNORECASE)
# Adverbs that often point back to an earlier sentence ("were subsequently
# deleted"). If one side of the claim names nothing checkable, the order part is
# skipped instead of failed.
ORDER_ADVERBS = {"then", "subsequently", "later", "afterwards"}
# "Approximately two hours after A, B" has the same shape as "After A, B".
LEAD_DURATION_RE = re.compile(
    r"^(?:(?:approximately|about|around|roughly|nearly|almost|over|under|more than|less than|just|only|some)\s+)?"
    r"(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)\s*"
    r"(?:milliseconds?|ms|seconds?|secs?|minutes?|mins?|hours?|hrs?)$",
    re.IGNORECASE,
)

NUMBER_WORDS = {"once": 1, "one": 1, "single": 1, "twice": 2, "two": 2, "three": 3, "thrice": 3,
                "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
COUNT_RE = re.compile(
    r"\b(\d{1,3}|once|twice|thrice|single|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:(?:separate|different|distinct|consecutive|more|additional|further)\s+)?"
    r"(times|lines|log lines|exceptions|errors|attempts|retries|warnings|"
    r"datanodes|data nodes|nodes|replicas|hosts|machines|events|messages)\b",
    re.IGNORECASE,
)
_COUNT_TIMES_ONLY = re.compile(r"\b(once|twice|thrice)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Helpers


def _norm(text: str) -> str:
    return text.lower()


def _concept_spans(claim: str) -> list[tuple[str, int, int]]:
    spans = []
    for name, pattern in _CLAIM_CONCEPTS.items():
        for m in pattern.finditer(claim):
            spans.append((name, m.start(), m.end()))
    return spans


def _hide_built_in_negations(claim: str) -> str:
    """Blank out concept phrases that carry their own negation word.

    "not found", "missing from", "could not read" and "does not belong" name
    something that did happen. Their "not" or "missing" must not negate the
    next concept in the clause ("BlockInfo was not found in the volumeMap" says
    nothing is absent).
    """
    chars = list(claim)
    for _name, s, e in _concept_spans(claim):
        if NEGATION_RE.search(claim[s:e]):
            chars[s:e] = "_" * (e - s)
    return "".join(chars)


def _window_before(claim: str, start: int) -> str:
    """The few words before a concept, inside the same clause."""
    before = _hide_built_in_negations(claim)[:start]
    parts = CLAUSE_BREAK_RE.split(before)
    clause = parts[-1] if parts else before
    return " ".join(clause.split()[-NEGATION_WINDOW:])


def _is_inability(claim: str, start: int) -> bool:
    return bool(INABILITY_RE.search(_window_before(claim, start)))


def _is_negated(claim: str, start: int) -> bool:
    window = INABILITY_RE.sub(lambda m: "_" * len(m.group(0)), _window_before(claim, start))
    return bool(NEGATION_RE.search(window))


def _lines_matching(pattern: re.Pattern[str], lines: list[EvidenceLine]) -> list[EvidenceLine]:
    return [ln for ln in lines if pattern.search(ln.text)]


def _side_matchers(text: str) -> list[re.Pattern[str]]:
    """Patterns describing what one side of an order claim talks about."""
    matchers: list[re.Pattern[str]] = []
    for name, pattern in _CLAIM_CONCEPTS.items():
        if pattern.search(text) and name not in {"exception", "network", "failure"}:
            matchers.append(_EVID_CONCEPTS[name])
    for exc in EXC_RE.findall(text):
        matchers.append(re.compile(re.escape(exc), re.IGNORECASE))
    if not matchers:
        for broad in ("exception", "failure"):
            if _CLAIM_CONCEPTS[broad].search(text):
                matchers.append(_EVID_CONCEPTS[broad])
                break
    for ip, _port in IP_RE.findall(text):
        matchers.append(re.compile(re.escape(ip)))
    for ref in LINE_REF_RE.findall(text):
        matchers.append(re.compile(rf"^__line_{ref}__$"))  # resolved by line ID below
    return matchers


def _line_hits(matchers: list[re.Pattern[str]], lines: list[EvidenceLine]) -> list[EvidenceLine]:
    hits = []
    for ln in lines:
        for m in matchers:
            if m.pattern.startswith("^__line_"):
                if m.pattern == f"^__line_{ln.line_id}__$":
                    hits.append(ln)
                    break
            elif m.search(ln.text):
                hits.append(ln)
                break
    return hits


def _number(token: str) -> float:
    token = token.lower()
    return float(NUMBER_WORDS.get(token, token))


# ---------------------------------------------------------------------------
# Rules


def rule_citations(cited: list[int], session: dict[int, EvidenceLine]) -> RuleResult:
    if not cited:
        return RuleResult("R1_citations", False, "the claim cites no lines")
    missing = [i for i in cited if i not in session]
    if missing:
        return RuleResult("R1_citations", False, f"cited lines not in this session: {missing[:5]}")
    return RuleResult("R1_citations", True, f"{len(cited)} cited lines found in the session")


def rule_entities(claim: str, evidence: list[EvidenceLine], session: dict[int, EvidenceLine]) -> list[RuleResult]:
    out = []
    blob = "\n".join(ln.text for ln in evidence)
    low = _norm(blob)
    for blk in sorted(set(BLOCK_RE.findall(claim))):
        ok = re.search(re.escape(blk) + r"(?!\d)", blob) is not None
        out.append(RuleResult("R2_block_id", ok, f"{blk} {'appears' if ok else 'does not appear'} in the evidence"))
    for ip, port in sorted(set(IP_RE.findall(claim))):
        needle = f"{ip}:{port}" if port else ip
        ok = re.search(re.escape(needle) + r"(?!\d)", blob) is not None
        out.append(RuleResult("R2_node", ok, f"node {needle} {'appears' if ok else 'does not appear'} in the evidence"))
    for exc in sorted(set(EXC_RE.findall(claim))):
        ok = exc.lower() in low
        out.append(RuleResult("R2_exception", ok, f"{exc} {'appears' if ok else 'does not appear'} in the evidence"))
    for level in sorted(set(LEVEL_RE.findall(claim))):
        want = "WARN" if level == "WARNING" else level
        ok = any(ln.level == want for ln in evidence)
        out.append(RuleResult("R2_level", ok, f"{want} level {'found' if ok else 'not found'} in the evidence"))
    for word, pattern in COMPONENTS.items():
        if re.search(rf"\b{word}s?\b", claim, re.IGNORECASE) or (word == "namenode" and re.search(r"\bname ?node\b", claim, re.IGNORECASE)):
            ok = re.search(pattern, low) is not None
            out.append(RuleResult("R2_component", ok, f"{word} {'appears' if ok else 'does not appear'} in the evidence"))
    for ref in sorted(set(LINE_REF_RE.findall(claim)), key=int):
        ok = int(ref) in session
        out.append(RuleResult("R2_line_ref", ok, f"line {ref} {'is' if ok else 'is not'} in this session"))
    # Long numbers (sizes, ports, millis) must be copied from the evidence.
    cleaned = BLOCK_RE.sub(" ", claim)
    cleaned = IP_RE.sub(" ", cleaned)
    cleaned = LINE_REF_RE.sub(" ", cleaned)
    cleaned = TIME_RE.sub(" ", cleaned)
    cleaned = DATE_RE.sub(" ", cleaned)
    for num in sorted(set(BIG_NUMBER_RE.findall(cleaned))):
        if num == "2008":
            continue
        ok = re.search(rf"(?<!\d){num}(?!\d)", blob) is not None
        out.append(RuleResult("R2_number", ok, f"value {num} {'appears' if ok else 'does not appear'} in the evidence"))
    return out


def rule_events(claim: str, evidence: list[EvidenceLine], session_lines: list[EvidenceLine]) -> list[RuleResult]:
    out = []
    seen: set[tuple[str, bool]] = set()
    spans = _concept_spans(claim)
    # "exception" is implied by any named exception, so do not double count it.
    for name, start, _end in sorted(spans, key=lambda s: s[1]):
        negated = _is_negated(claim, start)
        if (name, negated) in seen:
            continue
        seen.add((name, negated))
        pattern = _ABSENCE_CONCEPTS.get(name, _EVID_CONCEPTS[name]) if negated else _EVID_CONCEPTS[name]
        if negated:
            hits = _lines_matching(pattern, session_lines)
            ok = not hits
            detail = (f"claim says '{name}' did not happen and no line in the session shows it" if ok else
                      f"claim says '{name}' did not happen but line {hits[0].line_id} shows it")
            out.append(RuleResult("R4_absence", ok, detail))
        else:
            hits = _lines_matching(pattern, evidence)
            ok = bool(hits)
            detail = (f"'{name}' shown by line {hits[0].line_id}" if ok else
                      f"no evidence line shows '{name}'")
            out.append(RuleResult("R3_event", ok, detail))
    if ("failure", False) not in seen and any(_is_inability(claim, start) for _name, start, _end in spans):
        hits = _lines_matching(_EVID_CONCEPTS["failure"], evidence)
        detail = (f"claim says something could not be done; line {hits[0].line_id} shows trouble" if hits else
                  "claim says something could not be done but no evidence line shows trouble")
        out.append(RuleResult("R3_event", bool(hits), detail))
    return out


def rule_order(claim: str, evidence: list[EvidenceLine]) -> list[RuleResult]:
    """Check "A before B" style claims against timestamps and line order."""
    before = BEFORE_RE.search(claim)
    after = AFTER_RE.search(claim)
    if not before and not after:
        return []
    m = before or after
    keyword = m.group(1).lower()
    left, right = claim[: m.start()], claim[m.end():]
    # "After A, B" / "Before A, B": the keyword starts the sentence (maybe after a duration).
    lead = left.strip(" ,.")
    if (not lead or LEAD_DURATION_RE.match(lead)) and "," in right:
        first_part, second_part = right.split(",", 1)
        if before:
            earlier_text, later_text = second_part, first_part   # "Before A, B" -> B earlier
        else:
            earlier_text, later_text = first_part, second_part   # "After A, B" -> A earlier
    elif keyword in {"before", "prior to", "preceding"}:
        earlier_text, later_text = left, right
    elif keyword == "preceded":
        earlier_text, later_text = right, left
    else:  # after, followed by, then, subsequently, later, following
        if keyword in {"after", "following"}:
            earlier_text, later_text = right, left
        else:
            earlier_text, later_text = left, right
    early_m, late_m = _side_matchers(earlier_text), _side_matchers(later_text)
    if (not early_m or not late_m) and keyword in ORDER_ADVERBS:
        return []
    if not early_m or not late_m:
        return [RuleResult("R5_order", False, f"order claim ('{keyword}') names events that cannot be located in the lines")]
    early_hits = _line_hits(early_m, evidence)
    late_hits = _line_hits(late_m, evidence)
    if not early_hits or not late_hits:
        return [RuleResult("R5_order", False, f"order claim ('{keyword}'): one side has no matching evidence line")]
    distinct_pairs = [(a, b) for a in early_hits for b in late_hits if a.line_id != b.line_id]
    if not distinct_pairs and keyword in ORDER_ADVERBS:
        return []  # both sides describe the same line; the adverb points elsewhere
    ok = any((a.ts, a.line_id) < (b.ts, b.line_id) for a, b in distinct_pairs)
    first_a = min(early_hits, key=lambda x: x.line_id)
    last_b = max(late_hits, key=lambda x: x.line_id)
    detail = (f"order holds (line {first_a.line_id} comes before line {last_b.line_id})" if ok else
              "the evidence lines are in the opposite order")
    return [RuleResult("R5_order", ok, detail)]


def rule_times(claim: str, evidence: list[EvidenceLine]) -> list[RuleResult]:
    out = []
    for hh, mm, ss in TIME_RE.findall(claim):
        h, mi = int(hh), int(mm)
        ok = any(ln.ts.hour == h and ln.ts.minute == mi and (not ss or ln.ts.second == int(ss)) for ln in evidence)
        stamp = f"{h:02d}:{mi:02d}" + (f":{ss}" if ss else "")
        out.append(RuleResult("R6_time", ok, f"time {stamp} {'matches' if ok else 'matches no'} evidence line"))
    for y, mo, d, nov_day in DATE_RE.findall(claim):
        if y:
            ok = any(ln.ts.year == 2008 and ln.ts.month == int(mo) and ln.ts.day == int(d) for ln in evidence)
            label = f"{y}-{mo}-{d}"
        else:
            ok = any(ln.ts.month == 11 and ln.ts.day == int(nov_day) for ln in evidence)
            label = f"Nov {nov_day}"
        out.append(RuleResult("R6_date", ok, f"date {label} {'matches' if ok else 'matches no'} evidence line"))
    for value, unit in DURATION_RE.findall(claim):
        seconds = _number(value)
        u = unit.lower()
        if u.startswith("m") and (u.startswith("ms") or u.startswith("milli")):
            seconds /= 1000.0
        elif u.startswith("min"):
            seconds *= 60
        elif u.startswith("h"):
            seconds *= 3600
        raw_value = value if value.replace(".", "").isdigit() else None
        # A duration copied from a message (for example "60000 millis timeout") is fine.
        copied = raw_value and re.search(
            rf"(?<![\d.]){re.escape(raw_value)}\s*(?:millis|ms|msec|milliseconds?|seconds?|secs?|minutes?|mins?)\b",
            "\n".join(ln.content for ln in evidence), re.IGNORECASE)
        if copied:
            out.append(RuleResult("R6_duration", True, f"{value} {unit} appears in an evidence line"))
            continue
        stamps = sorted(ln.ts for ln in evidence)
        diffs = {abs((b - a).total_seconds()) for a in stamps for b in stamps}
        tolerance = max(1.0, 0.1 * seconds)
        ok = any(abs(d - seconds) <= tolerance for d in diffs)
        span = (stamps[-1] - stamps[0]).total_seconds() if stamps else 0
        if not ok and re.search(r"\b(within|under|less than|in under)\b", claim, re.IGNORECASE):
            ok = span <= seconds + 1
        out.append(RuleResult("R6_duration", ok, f"duration {value} {unit} {'matches' if ok else 'does not match'} "
                                                 f"the time between evidence lines (span {span:.0f} s)"))
    return out


def rule_counts(claim: str, evidence: list[EvidenceLine], session_lines: list[EvidenceLine],
                cited: list[int]) -> list[RuleResult]:
    out = []
    for token, noun in COUNT_RE.findall(claim):
        n = int(_number(token))
        noun = noun.lower()
        if noun in {"datanodes", "data nodes", "nodes", "hosts", "machines", "replicas"}:
            ips = {ip for ln in evidence for ip, _ in IP_RE.findall(ln.content)}
            session_ips = {ip for ln in session_lines for ip, _ in IP_RE.findall(ln.content)}
            # nodes named on the lines that show what the claim talks about
            topical = [_EVID_CONCEPTS[name] for name, start, _ in _concept_spans(claim)
                       if name not in {"exception", "failure", "network"}]
            topical_ips = {ip for ln in _line_hits(topical, evidence) for ip, _ in IP_RE.findall(ln.content)}
            # "all three replicas were marked invalid": the nodes on the invalidSet lines alone
            per_concept = {len({ip for ln in _lines_matching(p, evidence) for ip, _ in IP_RE.findall(ln.content)})
                           for p in topical}
            ok = n in (len(ips), len(session_ips), len(topical_ips)) or n in per_concept or any(
                len(IP_RE.findall(ln.content)) == n for ln in evidence)
            out.append(RuleResult("R7_count", ok, f"{n} {noun}: evidence names {len(ips)} distinct nodes"))
            continue
        # Count the lines that show what the claim talks about.
        concept_patterns = [_EVID_CONCEPTS[name] for name, start, _ in _concept_spans(claim)
                            if not _is_negated(claim, start)]
        exc_patterns = [re.compile(re.escape(e), re.IGNORECASE) for e in EXC_RE.findall(claim)]
        patterns = exc_patterns or concept_patterns
        candidates = {len(cited), len(evidence)}
        if patterns:
            candidates.add(len(_line_hits(patterns, session_lines)))
            candidates.add(len(_line_hits(patterns, evidence)))
            for p in patterns:
                candidates.add(len(_lines_matching(p, session_lines)))
        ok = n in candidates
        out.append(RuleResult("R7_count", ok, f"count {n} {noun} {'matches' if ok else 'does not match'} the evidence"))
    for word in _COUNT_TIMES_ONLY.findall(claim):
        if COUNT_RE.search(claim):
            break
        n = NUMBER_WORDS[word.lower()]
        patterns = [_EVID_CONCEPTS[name] for name, _, _ in _concept_spans(claim)]
        counts = {len(cited)} | {len(_lines_matching(p, session_lines)) for p in patterns}
        ok = n in counts
        out.append(RuleResult("R7_count", ok, f"'{word}' {'matches' if ok else 'does not match'} the evidence"))
    return out


# ---------------------------------------------------------------------------
# Entry point


def check_claim(
    claim: str,
    cited: list[int] | None,
    session: dict[int, EvidenceLine],
    mode: str = "cited",
) -> CheckResult:
    """Check one claim against a session.

    mode="cited": evidence is the cited lines (used for cited explanations).
    mode="session": evidence is the whole session (used for plain explanations).
    """
    session_lines = sorted(session.values(), key=lambda ln: ln.line_id)
    results: list[RuleResult] = []
    cited = list(dict.fromkeys(cited or []))
    if mode == "cited":
        r1 = rule_citations(cited, session)
        results.append(r1)
        evidence = [session[i] for i in cited if i in session]
    elif mode == "session":
        evidence = session_lines
    else:
        raise ValueError(f"unknown mode {mode!r}")

    checks: list[RuleResult] = []
    checks += rule_entities(claim, evidence, session)
    checks += rule_events(claim, evidence, session_lines)
    checks += rule_order(claim, evidence)
    checks += rule_times(claim, evidence)
    checks += rule_counts(claim, evidence, session_lines, cited)
    results += checks

    if any(not r.passed for r in results):
        verdict = "unsupported"
    elif not checks:
        verdict = "unverifiable"
    else:
        verdict = "supported"
    return CheckResult(verdict=verdict, results=results)

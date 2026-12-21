"""Template mining with Drain3.

The header is removed and variable values are masked (see hdfs.mask_content)
before a message reaches Drain3. Identical masked messages always land in the
same cluster, so a small cache skips the Drain3 tree search for repeats. The
result is the same as feeding every line to Drain3, only faster.
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from pathlib import Path

from drain3 import TemplateMiner
from drain3.file_persistence import FilePersistence
from drain3.template_miner_config import TemplateMinerConfig

from logproof.hdfs import mask_content

UNKNOWN_TEMPLATE = -1


def make_config() -> TemplateMinerConfig:
    config = TemplateMinerConfig()
    # Masking is done by mask_content, so Drain3 does not need its own rules.
    config.masking_instructions = []
    # With block IDs, IPs, paths and numbers already masked, the words left in
    # a message carry meaning. A high threshold keeps "PacketResponder ...
    # terminating" and "PacketResponder ... Interrupted." apart; the default
    # 0.4 merges them.
    config.drain_sim_th = 0.85
    config.drain_depth = 4
    config.parametrize_numeric_tokens = True
    config.snapshot_interval_minutes = 10_000  # we save once, at the end
    config.snapshot_compress_state = True
    return config


class TemplateMinerCache:
    """Drain3 plus a cache from masked message to cluster ID."""

    def __init__(self, state_path: Path | None = None):
        persistence = FilePersistence(str(state_path)) if state_path else None
        self.miner = TemplateMiner(persistence, make_config())
        self._cache: dict[str, int] = {}
        self.counts: Counter[int] = Counter()

    def add(self, content: str) -> int:
        masked = mask_content(content)
        cluster_id = self._cache.get(masked)
        if cluster_id is None:
            result = self.miner.add_log_message(masked)
            cluster_id = int(result["cluster_id"])
            if len(self._cache) < 2_000_000:
                self._cache[masked] = cluster_id
        self.counts[cluster_id] += 1
        return cluster_id

    def match(self, content: str) -> int:
        """Find the template for a new line without changing the model."""
        masked = mask_content(content)
        cluster_id = self._cache.get(masked)
        if cluster_id is not None:
            return cluster_id
        cluster = self.miner.match(masked, full_search_strategy="fallback")
        return int(cluster.cluster_id) if cluster else UNKNOWN_TEMPLATE

    def templates(self) -> dict[int, str]:
        return {c.cluster_id: c.get_template() for c in self.miner.drain.clusters}

    def save(self) -> None:
        self.miner.save_state("final")


def load_miner(state_path: Path) -> TemplateMinerCache:
    """Load a saved Drain3 model (FilePersistence restores it on init)."""
    if not state_path.exists():
        raise FileNotFoundError(f"no Drain3 state at {state_path}; run `logproof ingest` first")
    return TemplateMinerCache(state_path)


def load_loghub_templates(path: Path) -> list[tuple[str, re.Pattern[str]]]:
    """Read Loghub's 29 templates and turn each one into a regex."""
    patterns = []
    with path.open(newline="") as handle:
        for row in csv.DictReader(handle):
            parts = [re.escape(p) for p in row["EventTemplate"].strip().split("[*]")]
            patterns.append((row["EventId"], re.compile("^" + ".*".join(parts) + "$", re.DOTALL)))
    return patterns


def match_loghub(content: str, patterns: list[tuple[str, re.Pattern[str]]]) -> str | None:
    hits = [event for event, pattern in patterns if pattern.match(content)]
    if not hits:
        return None
    # Several Loghub templates can match one line (for example E9 and E6 overlap);
    # the longest template is the most specific one.
    return max(hits, key=lambda e: len(next(p.pattern for ev, p in patterns if ev == e)))

"""Development helper: explain a few failed sessions from the chronological
TRAIN split (never the evaluation sessions, which come from the test split) and
print every claim with the checker's verdict. Used to tune checker rules
without looking at evaluation data."""

import random
import sys

from logproof.db import connect, connect_reader
from logproof.explain.explainer import Explainer, fetch_session
from logproof.explain.llm import make_client

n = int(sys.argv[1]) if len(sys.argv) > 1 else 5
offset = int(sys.argv[2]) if len(sys.argv) > 2 else 0
with connect() as conn, connect_reader() as reader:
    pool = [r[0] for r in conn.execute(
        "SELECT s.block_id FROM sessions s JOIN splits sp USING (block_id) "
        "WHERE sp.split_name = 'chronological' AND sp.part = 'train' AND s.is_anomaly ORDER BY s.block_id")]
    blocks = random.Random(123).sample(pool, offset + n)[offset:]
    ex = Explainer(make_client(conn=conn))
    for bid in blocks:
        with reader.transaction():
            lines = fetch_session(reader, bid)
        out = ex.explain(bid, lines)
        print(f"\n######## {bid}")
        for v in ("plain", "cited", "cited_repaired"):
            print(f"== {v}")
            for c in out[v].claims:
                print(f"  [{c.check.verdict}{'' if c.kept else ' HIDDEN'}] {c.claim} {c.cited_line_ids}")
                for r in c.check.failures():
                    print(f"      - {r.rule}: {r.detail}")
        sys.stdout.flush()

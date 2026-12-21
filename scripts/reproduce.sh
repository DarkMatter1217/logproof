#!/usr/bin/env bash
# Rebuild every result table from a fresh clone (NFR8).
#
#   ./scripts/reproduce.sh            data, parsing, detectors, SQL, hand-check sheet
#   ./scripts/reproduce.sh --llm      also the grounding evaluation (needs an LLM;
#                                     answers already in llm_cache are reused)
#
# Needs: uv, Docker. Seeds are fixed in logproof/config.py, dependencies are
# pinned in uv.lock.
set -euo pipefail
cd "$(dirname "$0")/.."

# Your own settings, if you made any. Without .env the defaults match docker-compose.yml.
if [ -f .env ]; then set -a; . ./.env; set +a; fi

./scripts/download_data.sh
uv sync --locked

docker compose up -d --wait db

uv run logproof ingest        # FR1 to FR4 -> results/ingest_report.md
uv run logproof queries       # FR3        -> results/sql_queries.md
# FR2 -> results/handcheck_200_lines.csv (kept if it is already there, it may be filled in)
[ -f results/handcheck_200_lines.csv ] || uv run logproof handcheck
uv run logproof train         # FR5 to FR7 -> results/detection.md

if [ "${1:-}" = "--llm" ]; then
  uv run logproof evaluate --n 100   # FR10 -> results/grounding.md
  if [ -f results/hand_labels.json ]; then   # labels made on the original run, matched by claim text
    uv run logproof import-labels results/hand_labels.json
    uv run logproof report
  fi
fi

echo "Done. See results/."

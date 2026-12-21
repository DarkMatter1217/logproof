#!/bin/sh
# First start on a new machine: download HDFS_v1, load it into Postgres and train
# the detectors. Later starts find everything in place and exit straight away.
set -eu

ready() {
  python - <<'PY'
import sys
from logproof.config import get_settings
from logproof.db import connect
s = get_settings()
with connect() as conn:
    loaded = conn.execute("SELECT EXISTS (SELECT 1 FROM detector_runs)").fetchone()[0]
model = s.artifacts_dir / "models" / "decision_tree-chronological.joblib"
sys.exit(0 if loaded and model.exists() and s.drain_state_path.exists() else 1)
PY
}

if ready; then
  echo "Data and detectors are already in place."
  exit 0
fi
bash scripts/download_data.sh
logproof ingest
logproof train

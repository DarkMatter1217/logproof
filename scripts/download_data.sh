#!/usr/bin/env bash
# Download HDFS_v1 from Zenodo and check its MD5 (NFR8, NFR10).
# The raw data is never committed; it lives in data/raw (gitignored).
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
RAW="${LOGPROOF_RAW_DIR:-$HERE/data/raw}"
URL="https://zenodo.org/records/8196385/files/HDFS_v1.zip?download=1"
MD5="76a24b4d9a6164d543fb275f89773260"

mkdir -p "$RAW"
cd "$RAW"

if [ -f HDFS_v1/HDFS.log ] && [ -f HDFS_v1/preprocessed/anomaly_label.csv ]; then
  echo "HDFS_v1 already present in $RAW"
  exit 0
fi

if [ ! -f HDFS_v1.zip ]; then
  echo "Downloading HDFS_v1.zip (186.6 MB) from Zenodo..."
  curl -L --fail -o HDFS_v1.zip.part "$URL"
  mv HDFS_v1.zip.part HDFS_v1.zip
fi

if command -v md5sum >/dev/null; then got=$(md5sum HDFS_v1.zip | cut -d' ' -f1); else got=$(md5 -q HDFS_v1.zip); fi
if [ "$got" != "$MD5" ]; then
  echo "MD5 mismatch: expected $MD5, got $got" >&2
  exit 1
fi
echo "MD5 ok"

unzip -q -o HDFS_v1.zip -d HDFS_v1
echo "Unzipped to $RAW/HDFS_v1"

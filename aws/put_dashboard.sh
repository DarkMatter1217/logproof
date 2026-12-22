#!/usr/bin/env bash
# Create or update the CloudWatch dashboard (NFR5).
# Usage: aws/put_dashboard.sh [region]
set -euo pipefail

region="${1:-us-west-2}"
here="$(cd "$(dirname "$0")" && pwd)"
aws cloudwatch put-dashboard --region "$region" --dashboard-name LogProof \
  --dashboard-body "$(sed "s/__REGION__/$region/g" "$here/cloudwatch_dashboard.json")"

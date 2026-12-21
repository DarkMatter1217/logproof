#!/usr/bin/env bash
# Create the $5 a month budget with email alerts at 80% and 100% (NFR6).
# Usage: aws/setup_budget.sh you@example.com
set -euo pipefail

email="${1:?usage: $0 <alert-email>}"
account="$(aws sts get-caller-identity --query Account --output text)"

alert() {
  printf '{"Notification":{"NotificationType":"ACTUAL","ComparisonOperator":"GREATER_THAN","Threshold":%s,"ThresholdType":"PERCENTAGE"},"Subscribers":[{"SubscriptionType":"EMAIL","Address":"%s"}]}' "$1" "$email"
}

aws budgets create-budget \
  --account-id "$account" \
  --budget '{"BudgetName":"logproof-monthly","BudgetLimit":{"Amount":"5","Unit":"USD"},"TimeUnit":"MONTHLY","BudgetType":"COST"}' \
  --notifications-with-subscribers "[$(alert 80),$(alert 100)]"

echo 'Created the $5 a month budget "logproof-monthly" with alerts at 80% and 100%.'

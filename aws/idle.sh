#!/usr/bin/env bash
# Stop the paid parts between demos, or start them again (NFR6).
#
#   ECS_CLUSTER=... ECS_SERVICE=... RDS_INSTANCE=... aws/idle.sh stop
#   ECS_CLUSTER=... ECS_SERVICE=... RDS_INSTANCE=... aws/idle.sh start
#
# Leave a variable out to skip that part. Two things to know:
#   - AWS starts a stopped RDS instance again by itself after 7 days.
#   - A load balancer in front of the service is billed even with 0 tasks.
set -euo pipefail

action="${1:-}"
case "$action" in
  stop) tasks=0; rds_command=stop-db-instance ;;
  start) tasks=1; rds_command=start-db-instance ;;
  *) echo "usage: $0 stop|start" >&2; exit 2 ;;
esac

if [ -n "${RDS_INSTANCE:-}" ]; then
  aws rds "$rds_command" --db-instance-identifier "$RDS_INSTANCE" --query DBInstance.DBInstanceStatus --output text
fi
if [ -n "${ECS_SERVICE:-}" ]; then
  aws ecs update-service --cluster "${ECS_CLUSTER:?set ECS_CLUSTER}" --service "$ECS_SERVICE" \
    --desired-count "$tasks" --query service.desiredCount --output text
fi

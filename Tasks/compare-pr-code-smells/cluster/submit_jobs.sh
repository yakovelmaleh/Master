#!/usr/bin/env bash
set -euo pipefail
TASK_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
LOG_DIR="$TASK_DIR/cluster_runs/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$LOG_DIR"
cd "$TASK_DIR"
JOB_ID=$(sbatch --parsable --job-name=master-pr-smell-delta --partition=main \
  --cpus-per-task=4 --mem=32G --time=2-00:00:00 \
  --mail-user="${OSS_MAIL_USER:-yakovelm@post.bgu.ac.il}" --mail-type=ALL \
  --output="$LOG_DIR/job-%j.out" --error="$LOG_DIR/job-%j.err" \
  "$TASK_DIR/cluster/job.sh" "$@")
printf '%s\n' "$JOB_ID" > "$LOG_DIR/job-id.txt"
printf 'Job: %s\nLogs: %s\n' "$JOB_ID" "$LOG_DIR"

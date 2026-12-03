#!/usr/bin/env bash
set -euo pipefail
: "${SLURM_SUBMIT_DIR:?Submit from the task directory}"
unset GITHUB_TOKEN GH_TOKEN
PYTHON_BIN="${OSS_PYTHON:-$HOME/.conda/envs/master-smells/bin/python}"
exec "$PYTHON_BIN" -B "$SLURM_SUBMIT_DIR/run_task.py" "$@"

#!/usr/bin/env bash
set -euo pipefail
: "${SLURM_SUBMIT_DIR:?Submit from the comparison task directory}"
STAGE=""
PREVIOUS=""
for ARGUMENT in "$@"; do
  if [[ "$PREVIOUS" == "--stage" ]]; then STAGE="$ARGUMENT"; fi
  PREVIOUS="$ARGUMENT"
done
if [[ "$STAGE" != "prepare" ]]; then unset GITHUB_TOKEN GH_TOKEN; fi
exec "${OSS_PYTHON:-$HOME/.conda/envs/master-smells/bin/python}" -B \
  "$SLURM_SUBMIT_DIR/run_comparison.py" "$@"

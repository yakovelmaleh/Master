"""Standard-library-only contracts for CPU clustering of saved story vectors."""

from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
REPO = TASK.parents[1]
ORIGINAL = REPO / "Tasks/cluster-labeled-instability-stories"
UNSTABLE = REPO / "Tasks/cluster-unstable-instability-stories"
sys.path.insert(0, str(ORIGINAL))
from contracts import (  # noqa: E402
    PROJECTS, LEVELS, digest, exclusive_lock, external_path, file_hash, read_json,
    separate_output, slug, source_hash, validate_config, write_json,
)

COUNTS = {"all": (4, 16), "unstable-k5": (4, 8, 16)}
SILHOUETTE_ROWS = 500


def task_for(population):
    return TASK if population == "all" else UNSTABLE


def storage_for(population):
    name = "story-cluster-comparisons" if population == "all" else "unstable-story-clusters"
    return Path.home() / "master-hf" / name


def code_hash():
    paths = sorted(p for root in (TASK, UNSTABLE) for p in root.rglob("*.py")
                   if not {"tests", "__pycache__", "cluster_runs"}.intersection(p.parts))
    return digest({"reused_code": source_hash(),
                   "new_code": {str(p.relative_to(REPO)): file_hash(p) for p in paths}})


def scope_for(population):
    return f"exploratory_{population}_all_splits_per_project_not_independent_evaluation"

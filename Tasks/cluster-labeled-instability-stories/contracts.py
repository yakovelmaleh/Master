"""Standard-library-only contracts shared by the launcher and worker."""

from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
REPO = TASK.parents[1]
HF = REPO / "Tasks/train-hf-instability-within-project"
DIAG = REPO / "Tasks/diagnose-instability-models"
sys.path.insert(0, str(HF))
from common import (  # noqa: E402
    PROJECTS, LEVELS, digest, exclusive_lock, external_path, file_hash,
    model_registry, read_json, slug, write_json,
)


def validate_config(config):
    fixed = {
        "schema": "all-labeled-story-clustering-v1", "encoder": "modernbert",
        "model_id": "answerdotai/ModernBERT-base",
        "revision": "8949b909ec900327062f0ebf497f51aef5e6f0c8",
        "pooling": "mean", "dtype": "float32", "max_length": 512, "batch_size": 1,
    }
    if any(config.get(key) != value for key, value in fixed.items()):
        raise ValueError("Use the approved pinned frozen ModernBERT configuration.")
    bounds = {
        "seed": (0, 2**32 - 2), "clusters": (2, 16), "cluster_iterations": (1, 100),
        "stability_seed_offset": (1, 1), "representatives": (1, 5),
        "maximum_rows": (1, 30000), "maximum_embedding_dimensions": (1, 8192),
        "minimum_slice_rows": (1, 30000), "minimum_slice_positives": (1, 30000),
        "minimum_slice_negatives": (1, 30000),
    }
    if set(config) != set(fixed) | set(bounds):
        raise ValueError("Unknown or missing all-row configuration fields.")
    for key, (low, high) in bounds.items():
        if type(config[key]) is not int or not low <= config[key] <= high:
            raise ValueError(f"Invalid bounded configuration: {key}")
    entry = model_registry()["modernbert"]
    if (entry["id"], entry["revision"], entry["pooling"], entry["quantize"]) != (
            config["model_id"], config["revision"], config["pooling"], False):
        raise ValueError("Registry differs from the approved frozen encoder.")


def source_hash():
    roots = [TASK, DIAG / "scripts", HF,
             REPO / "Tasks/jira-url-to-instability-model/unstable_model",
             REPO / "Tasks/verify-refactored-instability-model"]
    paths = {p for root in roots for p in root.rglob("*.py")
             if not {"cluster_runs", "__pycache__", "tests"}.intersection(p.parts)}
    paths |= {HF / "reference_contract.json",
              REPO / "Tasks/research-hf-instability-models/models.json"}
    return digest({str(p.relative_to(REPO)): file_hash(p) for p in sorted(paths)})


def separate_output(source, output):
    source, output = external_path(source), external_path(output)
    if source == output or source in output.parents or output in source.parents:
        raise ValueError("New run must be separate from its source run.")
    return source, output

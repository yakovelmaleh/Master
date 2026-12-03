"""Standard-library-only contracts for the December edit-diff experiment."""

from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
REPO = TASK.parents[1]
COMPARISON = REPO / "Tasks/compare-story-cluster-counts"
sys.path.insert(0, str(COMPARISON))
from comparison_contracts import (  # noqa: E402
    ORIGINAL, PROJECTS, LEVELS, code_hash as reused_code_hash, digest, exclusive_lock,
    external_path, file_hash, read_json, slug, validate_config, write_json,
)

HF = REPO / "Tasks/train-hf-instability-within-project"
COUNTS = (4, 8, 16)
FIELDS = ("summary", "description", "acceptance_criteria")
SCHEMA = "sprint-entry-to-export-edit-diff-v1"
SCOPE = "exploratory_edit_outcomes_per_project_per_K_all_splits"
MAX_FIELD_TOKENS = 20000


def configuration():
    encoder = read_json(ORIGINAL / "configuration.json")
    validate_config(encoder)
    return {
        "schema": SCHEMA, "fields": list(FIELDS), "levels": list(LEVELS),
        "cluster_counts": list(COUNTS), "encoder": encoder,
        "density": {
            "algorithm": "sklearn.cluster.HDBSCAN", "metric": "cosine",
            "min_cluster_size": 10, "min_samples": 5,
            "cluster_selection_method": "eom", "allow_single_cluster": True,
            "maximum_rows_per_fit": 5000,
        },
        "before": "original_<field>_sprint", "after": "<field> in the same frozen export",
        "diff": "Case-sensitive Unicode word/punctuation tokens; SequenceMatcher autojunk=False; "
                "field-tagged REMOVED/ADDED spans in source order; unchanged spans omitted; "
                "whitespace-only differences ignored.",
        "missing": "CSV missing values rendered empty with explicit before/after missing flags; "
                   "not proof of historical deletion or field availability.",
        "empty_diff": "Retained in population/assignments, not embedded or fitted.",
        "maximum_field_tokens": MAX_FIELD_TOKENS,
    }


def code_hash():
    paths = sorted(p for p in TASK.rglob("*.py")
                   if not {"tests", "cluster_runs", "__pycache__"}.intersection(p.parts))
    return digest({"reused": reused_code_hash(),
                   "new": {str(p.relative_to(REPO)): file_hash(p) for p in paths}})


def run_contract(run_id):
    reference = read_json(HF / "reference_contract.json")
    return {
        "schema": SCHEMA, "scope": SCOPE, "run_id": slug(run_id),
        "configuration": configuration(), "code_sha256": code_hash(),
        "reference_sha256": file_hash(HF / "reference_contract.json"),
        "datasets": {p: {"path": f"Data/{p}/features_labels_table_os.csv",
                          "sha256": reference["projects"][p]["input_sha256"]} for p in PROJECTS},
    }


def verify_inputs(run):
    if run_contract(run["run_id"]) != run:
        raise ValueError("Code, reference or configuration changed; use a new run ID.")
    for record in run["datasets"].values():
        if file_hash(REPO / record["path"]) != record["sha256"]:
            raise ValueError(f"Frozen dataset changed: {record['path']}")

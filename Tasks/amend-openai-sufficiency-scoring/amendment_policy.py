"""Experimental, versioned scoring and prospective I/O bounds; no network access."""

import copy
import math
from pathlib import Path
import sys
from types import SimpleNamespace as NS

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "inspect-openai-sufficiency-pilot-retry"))
import numeric_evaluation as numeric_runner
from cloud_control import ControlError
from cost_control import control_requests
from protocol import CELLS, PILOT, cell_key, digest, file_hash, read_json
from sufficiency import frozen_study

evaluation = numeric_runner.evaluation
numeric = numeric_runner.numeric
POLICY = {
    "schema": "sufficiency-common-offset-v1", "epsilon": "0.0001",
    "experimental": True, "provider_tolerance_verified": False,
    "normalization": "subtract-max-zero-and-both-binary-logweights",
    "reject_original_conflicts_before_offset": True,
    "preserve_raw_evidence": True,
    "score_interpretation": "normalized reported binary weights, not calibrated event probability",
}


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def adjust(response, model):
    """Copy only after checking the raw values; never hide duplicate conflicts."""
    raw = numeric.response_evidence(response, model)
    if (not raw["capture_complete"] or not raw["expected_model_match"]
            or raw["choice_count"] != 1 or raw["scored_token_count"] != 1
            or raw["output_label"] not in ("0", "1") or raw["refused"]
            or raw["finish_reason"] not in ("stop", "length")
            or type(raw["top_logprobs_count"]) is not int
            or not 0 <= raw["top_logprobs_count"] <= 20):
        raise ControlError("Response structure/model is outside the amendment.")
    token = response.choices[0].logprobs.content[0]
    if token.token != raw["output_label"]:
        raise ControlError("Original output and scored token disagree.")
    values = {}
    for item in [token, *token.top_logprobs]:
        if item.token not in ("0", "1"):
            continue
        value = item.logprob
        if (type(value) not in (int, float) or not math.isfinite(value)
                or value > float(POLICY["epsilon"])):
            raise ControlError("Original class value exceeds the experimental tolerance.")
        if item.token in values and values[item.token] != value:
            raise ControlError("Conflicting original class values; normalization is forbidden.")
        values[item.token] = value
    if set(values) != {"0", "1"}:
        raise ControlError("Both original class values are required.")
    offset = max(0.0, *values.values())
    result = copy.deepcopy(response)
    adjusted = result.choices[0].logprobs.content[0]
    for item in [adjusted, *adjusted.top_logprobs]:
        if offset > 0 and item.token in values:
            item.logprob -= offset
    # Preserve every other frozen parsing/accounting check, including token usage.
    scored = numeric.positive_score(result)
    annotation = {"policy_sha256": digest(POLICY), "offset_hex": float(offset).hex(),
                  "adjusted": offset > 0, "raw_numeric_sha256": digest(raw),
                  "original_class_values": {k: numeric.numeric_value(v) for k, v in values.items()},
                  "score": scored["score"]}
    return result, raw, annotation


def reconstruct(raw, model):
    """Reconstruct scoring fields only, without inventing a provider request ID."""
    count = raw["top_logprobs_count"]
    if type(count) is not int or not 0 <= count <= 20:
        raise ControlError("Invalid numeric capture size.")
    top = [NS(token="not-captured", logprob=0) for _ in range(count)]
    generated, seen = None, set()
    for entry in raw["class_logprobs"]:
        saved = entry["logprob"]
        if saved.get("type") != "float" or not isinstance(saved.get("hex"), str):
            raise ControlError("Unsupported captured number.")
        number = float.fromhex(saved["hex"])
        if numeric.numeric_value(number) != saved or entry["label"] not in ("0", "1"):
            raise ControlError("Captured numeric representation differs.")
        token = NS(token=entry["label"], logprob=number)
        if entry["source"] == "generated" and entry["index"] is None and generated is None:
            generated = token
        elif (entry["source"] == "top_logprobs" and type(entry["index"]) is int
              and 0 <= entry["index"] < count and entry["index"] not in seen):
            top[entry["index"]] = token
            seen.add(entry["index"])
        else:
            raise ControlError("Ambiguous numeric capture.")
    if generated is None:
        raise ControlError("Missing generated token.")
    generated.top_logprobs = top
    response = NS(
        choices=[NS(message=NS(content=raw["output_label"], refusal=raw["refused"]),
                    finish_reason=raw["finish_reason"], logprobs=NS(content=[generated]))],
        usage=NS(prompt_tokens=raw["usage"]["input_tokens"], completion_tokens=raw["usage"]["output_tokens"]),
        model=model, id=None,
    )
    if numeric.response_evidence(response, model) != raw:
        raise ControlError("Reconstruction does not reproduce the recorded scoring evidence.")
    return response


def batches(prepared, config):
    result = []
    for split in ("validation", "test"):
        for cell in CELLS:
            key = cell_key(*cell)
            rows = prepared["entries"][key]["partitions"][split]["rows"]
            if type(rows) is not int or rows <= 0:
                raise ControlError("Invalid frozen partition size.")
            for start in range(0, rows, config["batch_rows"]):
                result.append({"split": split, "cell": key, "start": start,
                               "rows": min(config["batch_rows"], rows - start)})
    return result


def batch_limit(prepared, config, batch):
    if (not isinstance(batch, dict) or type(batch.get("start")) is not int
            or type(batch.get("rows")) is not int or batch not in batches(prepared, config)):
        raise ControlError("Not an exact frozen batch.")
    original = control_requests("validate", prepared, config)
    # Only replace the per-row term; all startup/global-scan terms remain.
    return original - (config["batch_rows"] - batch["rows"]) * config["request_attempts"] * 40


def schedule(prepared, config, after_pilot=False):
    jobs = batches(prepared, config)
    if after_pilot:
        pilot = {cell_key(*c) for c in PILOT}
        jobs = [b for b in jobs if not (b["split"] == "validation" and b["cell"] in pilot)]
    limits = [batch_limit(prepared, config, b) for b in jobs]
    stages = ("seal", "report") if after_pilot else ("preflight", "seal", "report")
    limits += [control_requests(stage, prepared, config) for stage in stages]
    return {"requests": sum(limits), "sessions": len(limits), "max_session_requests": max(limits)}


def manifest(root):
    config = frozen_study(root)
    prepared = read_json(root / "prepared.json")
    if config["request_attempts"] != 3:
        raise ControlError("The unchanged three-attempt ceiling is required.")
    return {
        "schema": "sufficiency-numeric-amendment-v1", "policy": POLICY,
        "study_sha256": digest(read_json(root / "study.json")),
        "prepared_sha256": file_hash(root / "prepared.json"),
        "implementation_sha256": implementation_hash(),
        "frozen_helpers": numeric_runner.policy.helper_hashes(),
        "report_helpers": {
            name: file_hash(TASK.parent / name / filename) for name, filename in (
                ("resolve-openai-sufficiency-pilot-retry", "pilot_resolution.py"),
                ("resolve-openai-sufficiency-validation", "validation_resolution.py"),
            )
        },
        "future_schedule": schedule(prepared, config),
        "historical_reservations_released": False,
    }

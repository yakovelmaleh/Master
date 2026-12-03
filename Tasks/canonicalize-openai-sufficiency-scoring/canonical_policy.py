"""Experimental canonical top-list scoring; original evidence is never mutated."""

import copy
import math
from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "amend-openai-sufficiency-scoring"))
import amendment_policy as previous
import amended_runtime as previous_runtime
from cloud_control import ControlError
from protocol import digest, file_hash

POLICY = {
    **previous.POLICY, "schema": "sufficiency-canonical-top-pair-v2",
    "canonical_class_source": "top_logprobs",
    "generated_top_absolute_tolerance": "0.0001",
    "reject_original_conflicts_before_offset": False,
    "reject_top_list_conflicts_before_offset": True,
    "generated_token_identity_required": True,
}


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def manifest(root):
    base = previous.manifest(root)
    return {**base, "schema": "sufficiency-canonical-amendment-v2", "policy": POLICY,
            "previous_manifest_sha256": digest(base), "implementation_sha256": implementation_hash()}


def adjust(response, model):
    raw = previous.numeric.response_evidence(response, model)
    if (not raw["capture_complete"] or not raw["expected_model_match"]
            or raw["choice_count"] != 1 or raw["scored_token_count"] != 1
            or raw["output_label"] not in ("0", "1") or raw["refused"]
            or raw["finish_reason"] not in ("stop", "length")
            or type(raw["top_logprobs_count"]) is not int or not 0 <= raw["top_logprobs_count"] <= 20):
        raise ControlError("Response structure/model is outside the canonical policy.")
    token = response.choices[0].logprobs.content[0]
    if token.token != raw["output_label"]:
        raise ControlError("Output and generated token disagree.")

    def checked(value):
        if type(value) not in (int, float) or not math.isfinite(value) or value > float(POLICY["epsilon"]):
            raise ControlError("Original class value is outside the finite positive tolerance.")
        return value

    generated = checked(token.logprob)
    values = {}
    for item in token.top_logprobs:
        if item.token not in ("0", "1"):
            continue
        value = checked(item.logprob)
        if item.token in values and values[item.token] != value:
            raise ControlError("Conflicting original top-list class values.")
        values[item.token] = value
    if set(values) != {"0", "1"}:
        raise ControlError("Both classes must be present in the top list; no fallback.")
    difference = abs(generated - values[token.token])
    if difference > float(POLICY["generated_top_absolute_tolerance"]):
        raise ControlError("Generated/top discrepancy exceeds the experimental tolerance.")
    canonical = copy.deepcopy(response)
    canonical.choices[0].logprobs.content[0].logprob = values[token.token]
    adjusted, _, old = previous.adjust(canonical, model)
    annotation = {
        "policy_sha256": digest(POLICY), "canonical_class_source": "top_logprobs",
        "raw_numeric_sha256": digest(raw), "score": old["score"], "offset_hex": old["offset_hex"],
        "common_offset_applied": old["adjusted"], "generated_value_replaced": difference != 0,
        "adjusted": old["adjusted"] or difference != 0,
        "original_generated_value": previous.numeric.numeric_value(generated),
        "original_top_values": {k: previous.numeric.numeric_value(v) for k, v in values.items()},
        "generated_top_difference": previous.numeric.numeric_value(difference),
    }
    return adjusted, raw, annotation

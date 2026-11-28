"""Storage-only acceptance of one explicitly reviewed, recorded validation sample."""

import argparse
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace as NS

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "diagnose-openai-sufficiency-validation"))
import validation_diagnostic as diagnostic
from cloud_control import ControlError, unexpired
from cost_control import control_requests, estimate, money
from inspection_auth import InspectionStore
from ledger import SufficiencyLedger
from protocol import PILOT, cell_key, digest, external_path, file_hash, read_json, write_json

STAGE = "resolve-validation"
CHECKS = (
    "old_workers_stopped_and_exact_diagnostic_reviewed",
    "accept_only_recorded_attempt2_without_score_selection",
    "original_unresolved_and_all_reservations_retained",
    "known_plus_unresolved_accounting_reviewed",
    "receipt_fences_and_pending_resolution_approved",
    "current_credit_and_remaining_capacity_reviewed",
    "report_replacement_and_no_continuation_authorized",
)
exclusive_json = diagnostic.exclusive_json


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def verify_numeric(value, model):
    """Recheck the retained binary entries through the unchanged scorer."""
    numeric = value["numeric_evidence"]
    count = numeric["top_logprobs_count"]
    if type(count) is not int or not 0 <= count <= 20:
        raise ControlError("Invalid numeric alternative count.")
    top = [NS(token="other", logprob=0) for _ in range(count)]
    generated, seen = None, set()
    for entry in numeric["class_logprobs"]:
        saved = entry["logprob"]
        text = saved.get("value")
        if not isinstance(text, str) or len(text) > 400 or saved["type"] not in ("float", "int"):
            raise ControlError("Unsupported numeric evidence.")
        number = float.fromhex(saved["hex"]) if saved["type"] == "float" else int(text)
        if diagnostic.numeric.numeric_value(number) != saved or entry["label"] not in ("0", "1"):
            raise ControlError("Numeric representation changed.")
        item = NS(token=entry["label"], logprob=number)
        if entry["source"] == "generated" and entry["index"] is None and generated is None:
            generated = item
        elif (entry["source"] == "top_logprobs" and type(entry["index"]) is int
              and 0 <= entry["index"] < count and entry["index"] not in seen):
            seen.add(entry["index"])
            top[entry["index"]] = item
        else:
            raise ControlError("Numeric entry origin is ambiguous.")
    if generated is None:
        raise ControlError("Missing generated binary token.")
    generated.top_logprobs = top
    response = NS(
        choices=[NS(message=NS(content=numeric["output_label"], refusal=None),
                    finish_reason=numeric["finish_reason"], logprobs=NS(content=[generated]))],
        usage=NS(prompt_tokens=numeric["usage"]["input_tokens"],
                 completion_tokens=numeric["usage"]["output_tokens"]),
        model=model, id="not-recovered",
    )
    if diagnostic.numeric.response_evidence(response, model) != numeric:
        raise ControlError("Numeric capture is incomplete or inconsistent.")
    scored = diagnostic.numeric.positive_score(response)
    saved = value["valid_response"]
    if (set(saved) != {"score", "usage", "response_model", "request_id_sha256"}
            or type(saved["score"]) not in (int, float)
            or any(scored[key] != saved[key] for key in ("score", "usage", "response_model"))
            or not isinstance(saved["request_id_sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", saved["request_id_sha256"])
            or diagnostic.one_shot.response_summary(response, model) != value["response_summary"]):
        raise ControlError("Recorded response differs from unchanged scoring.")


def inputs(root, path):
    original = read_json(path)
    context = diagnostic.validate_review(root, original)
    data, _, inspection, _, _ = context
    directory = root / "jobs" / diagnostic.STAGE
    names = ("worker-status.json", "diagnostic.json", "local-diagnostic.json", "response-summary.json",
             "numeric-response.json", "authentication.json", "submission.json", "submit.sbatch",
             "worker.started", "diagnostic.started")
    paths = {name: directory / name for name in names}
    value, status, submission = (read_json(paths[name]) for name in (
        "diagnostic.json", "worker-status.json", "submission.json",
    ))
    captured = value["captured"]
    identity = original["context"]
    expected = {"run": identity["run"], "operation": identity["operation"], "attempt": 2,
                "epoch": captured["epoch"], "request_sha256": identity["request_sha256"][identity["operation"]],
                "review_sha256": digest(original)}
    if (value.get("schema") != "sufficiency-validation-diagnostic-v1"
            or captured != expected or not isinstance(captured["epoch"], str) or not captured["epoch"]
            or value.get("phase") != "scoring" or value.get("reason") != "valid_diagnostic_response"
            or value.get("original_outcome") != "UNRESOLVED"
            or type(value.get("model_requests")) is not int or value["model_requests"] != 1
            or value.get("http_status") is not None
            or any(value.get(key) is not expected for key, expected in {
                "scorable_response": True, "diagnostic_only": True, "pending_retained": True,
                "study_response_accepted": False, "original_numeric_values_recovered": False,
                "authorizes_continuation": False,
            }.items())
            or type(value.get("storage_requests_used")) is not int
            or not 0 <= value["storage_requests_used"] <= 100
            or status.get("status") != "succeeded" or status.get("diagnostic_recorded") is not True
            or status.get("scorable_response") is not True or status.get("model_requests") != 1
            or status.get("pending_retained") is not True or status.get("study_response_accepted") is not False
            or status.get("authorizes_continuation") is not False
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or read_json(paths["worker.started"]) != {"job_id": status["job_id"]}
            or read_json(paths["diagnostic.started"]) != {"review_sha256": digest(original)}
            or read_json(paths["authentication.json"]).get("authenticated") is not True
            or submission.get("job_id") != status["job_id"] or submission.get("status") != "submitted"
            or submission.get("stage") != diagnostic.STAGE
            or submission.get("validation_diagnostic_approved") is not True
            or submission.get("script_sha256") != file_hash(paths["submit.sbatch"])
            or submission.get("validation_diagnostic_review") != diagnostic.queued_review(root, path)
            or (directory / "failure.json").exists()):
        raise ControlError("Only the exact successful recorded validation diagnostic may be accepted.")
    cloud = {k: v for k, v in value.items() if k != "storage_requests_used"}
    if (read_json(paths["local-diagnostic.json"]) != cloud
            or read_json(paths["response-summary.json"]) != {"captured": captured, "summary": value["response_summary"]}
            or read_json(paths["numeric-response.json"]) != {"captured": captured, "response": value["numeric_evidence"]}):
        raise ControlError("Diagnostic files disagree.")
    verify_numeric(value, data[0]["model"])
    return original, data, inspection, cloud, {name: file_hash(p) for name, p in paths.items()}


def accounting(original, value, approval):
    usage, rates = value["valid_response"]["usage"], approval["rates"]
    known = (money(usage["input_tokens"]) * money(rates["input_per_million"])
             + money(usage["output_tokens"]) * money(rates["output_per_million"])) / 1000000
    unresolved = money(original["original_attempt_allowance_usd"])
    retained = money(original["operation_reservation_retained_usd"])
    if (known > money(original["new_diagnostic_allowance_usd"]) or known + unresolved > retained
            or money(original["original_reported_usage_usd"]) > unresolved):
        raise ControlError("Recorded usage exceeds reviewed retained allowances; separate accounting review required.")
    return {"known_diagnostic_actual_usd": str(known), "unresolved_attempt_bound_usd": str(unresolved),
            "original_reported_usage_usd": original["original_reported_usage_usd"],
            "accounted_bound_usd": str(known + unresolved), "reserved_usd_retained": str(retained),
            "actual_complete": False, "original_outcome": "UNRESOLVED"}


def remaining_plan(root, data):
    config, approval = data[:2]
    prepared = read_json(root / "prepared.json")
    bounds = estimate(prepared, config, approval)
    envelope = bounds["control_requests"]["full"]
    requests = envelope["requests"] - control_requests("smoke", prepared, config)
    sessions = envelope["sessions"] - 1
    # Include full preflight, pilot report and terminal scope checks; no partial-batch credit.
    for stage in ("preflight", "report", "validate", "validate", "test"):
        requests += control_requests(stage, prepared, config)
        sessions += 1
    pilot_batches = sum(
        (prepared["entries"][cell_key(*cell)]["partitions"]["validation"]["rows"] + config["batch_rows"] - 1)
        // config["batch_rows"] for cell in PILOT
    )
    prefix = (pilot_batches + 1) * control_requests("validate", prepared, config)
    prefix += control_requests("report", prepared, config) + control_requests("preflight", prepared, config)
    gate_requests = prefix + envelope["requests"]
    gate_sessions = pilot_batches + 3 + envelope["sessions"]
    return {"full_allocation_excluding_storage_usd": str(money(bounds["full"]) - money(bounds["storage"])),
            "requests": max(requests, gate_requests), "sessions": max(sessions, gate_sessions),
            "command_requests": requests, "command_sessions": sessions,
            "preflight_gate_requests": gate_requests, "preflight_gate_sessions": gate_sessions,
            "max_session_requests": envelope["max_session_requests"],
            "basis": "all remaining commands and the unchanged full-preflight capacity gate after pilot completion"}


def template(root, path):
    original, data, _, value, hashes = inputs(root, path)
    return {
        "schema": "sufficiency-validation-resolution-review-v1",
        "diagnostic_review_path": str(path), "diagnostic_review_sha256": file_hash(path),
        "diagnostic_sha256": digest(value), "diagnostic_files": hashes,
        "captured": value["captured"], "implementation_sha256": implementation_hash(),
        "diagnostic_helper_sha256": diagnostic.implementation_hash(),
        "accounting": accounting(original, value, data[1]), "remaining_full_scope": remaining_plan(root, data),
        "storage_request_limit": 100, "storage_sessions": 1, "model_requests": 0, "token_acquisitions": 2,
        "remaining_credit_usd": "0", "expires_at": "", "execution_approved": False,
        "checks": {key: False for key in CHECKS},
    }


def validate_review(root, review):
    path = external_path(review["diagnostic_review_path"])
    expected = template(root, path)
    editable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected)
            or any(review[k] != v for k, v in expected.items() if k not in editable)
            or review["execution_approved"] is not True or review["checks"] != {k: True for k in CHECKS}
            or any(review["checks"][k] is not True for k in CHECKS)):
        raise ControlError("A separate exact replacement-policy review is required.")
    unexpired(review["expires_at"])
    result = inputs(root, path)
    if datetime.fromisoformat(review["expires_at"].replace("Z", "+00:00")) > datetime.fromisoformat(
        result[0]["expires_at"].replace("Z", "+00:00")
    ):
        raise ControlError("Resolution cannot outlive existing diagnostic approvals.")
    if money(review["remaining_credit_usd"]) <= money(result[1][0]["credit_reserve_usd"]):
        raise ControlError("Current reviewed credit is required.")
    return result


def queued_review(root, path):
    validate_review(root, read_json(path))
    return {"review_path": str(path), "review_sha256": file_hash(path),
            "implementation_sha256": implementation_hash()}


def rows_at(ledger, original):
    run, name = original["context"]["run"], original["context"]["operation"]
    keys = {
        "allocation": "run:" + run,
        "renewal": "sufficiency-storage-renewal:" + original["storage_approval_sha256"],
        "historical_recovery": "inference-recovery:" + ledger.recovery_hash,
        "job_grant": ledger._key(run, "validate:pilot-01", "sufficiency-evaluation-job"),
    }
    for index, operation in enumerate(diagnostic.inspection.OPERATIONS):
        keys.update({f"operation_{index}": ledger._key(run, operation),
                     f"attempt_{index}": ledger._key(run, operation + ":1", "attempt"),
                     f"receipt_{index}": ledger._key(run, operation + ":1", "receipt")})
    for kind, prefix in (("attempt2", "attempt"), ("receipt2", "receipt"),
                         ("grant", "sufficiency-validation-grant"), ("diagnostic", "sufficiency-validation-diagnostic"),
                         ("resolution", "sufficiency-validation-resolution")):
        keys[kind] = ledger._key(run, name + ":2", prefix)
    keys["unresolved"] = ledger._key(run, name + ":1", "sufficiency-validation-unresolved")
    return keys, {kind: ledger.store.get(key) for kind, key in keys.items()}


def validate_rows(ledger, state, rows, original, data, inspection, value, review):
    snapshot = inspection["entities"]
    for kind in set(snapshot) - {"operation_1", "receipt_1"}:
        row, etag = rows[kind]
        if snapshot[kind] != {"sha256": digest(row), "etag_sha256": digest(etag)}:
            raise ControlError("Preserved inspection entity changed.")
    note = rows["unresolved"][0]
    captured = value["captured"]
    if (not isinstance(note, dict)
            or any(rows[k][0] is not None for k in ("receipt_1", "receipt2", "resolution"))
            or rows["diagnostic"][0] != value
            or rows["grant"][0] != {"captured": captured, "review": original}
            or note != {
                "outcome": "UNRESOLVED", "response_status": "unscorable", "operation_before": note.get("operation_before"),
                "attempt_sha256": snapshot["attempt_1"]["sha256"],
                "inspection_sha256": original["inspection_files"]["inspection.json"],
                "review_sha256": digest(original), "allowance_usd": original["original_attempt_allowance_usd"],
                "reported_usage_usd": original["original_reported_usage_usd"],
            }
            or digest(note["operation_before"]) != snapshot["operation_1"]["sha256"]
            or rows["operation_1"][0] != {**note["operation_before"], "attempts": 2, "epoch": captured["epoch"]}
            or rows["attempt2"][0] != {"status": "dispatched", "epoch": captured["epoch"],
                                       "request_sha256": captured["request_sha256"]}):
        raise ControlError("Recorded diagnostic, unresolved attempt, grant or receipt conflicts.")
    config = data[0]
    reserve = money(state["storage"]["reserve_usd"])
    credit = min(ledger.remaining_credit, money(review["remaining_credit_usd"]), money(data[1]["remaining_credit_usd"]))
    if (state["pending"] != [captured["run"], captured["operation"]] or state["breached"]
            or money(state["total"]) + reserve != money(inspection["cumulative_reserved_usd"])
            or money(state["total"]) + reserve > money(config["total_limit_usd"])
            or money(state["pilot_total"]) + reserve > money(config["pilot_limit_usd"])
            or money(state["total"]) + reserve + money(config["credit_reserve_usd"]) > credit
            or money(rows["operation_1"][0]["reserved"]) != money(original["operation_reservation_retained_usd"])):
        raise ControlError("Pending identity or retained financial bounds prevent resolution.")


def capacity(state, allocation, config, review, credit):
    plan = review["remaining_full_scope"]
    additional = max(money(0), money(plan["full_allocation_excluding_storage_usd"]) - money(allocation["reserved"]))
    full = money(state["total"]) + money(state["storage"]["reserve_usd"]) + additional
    requests = state["storage"]["max_requests"] - state["io_reserved"]
    sessions = state["storage"]["max_sessions"] - state["sessions"]
    return {
        "projected_cumulative_full_bound_usd": str(full),
        "full_financial_bound_fits": full <= money(config["total_limit_usd"])
        and full + money(config["credit_reserve_usd"]) <= credit,
        "requests_remaining": requests, "sessions_remaining": sessions,
        "remaining_full_scope": plan,
        "full_storage_envelope_fits": requests >= plan["requests"] and sessions >= plan["sessions"]
        and state["storage"]["session_requests"] >= plan["max_session_requests"],
        "scope_approved": False, "authorizes_continuation": False,
    }


def resolve(ledger, evidence, review, previous_rows):
    original, data, inspection, value, _ = evidence
    unexpired(review["expires_at"])
    ledger.renew()
    state, etag = ledger._root()
    keys, rows = rows_at(ledger, original)
    if state["epoch"] != ledger.owner or rows != previous_rows:
        raise ControlError("Resolution snapshot changed or ownership was lost.")
    validate_rows(ledger, state, rows, original, data, inspection, value, review)
    ledger.store.budget.require_tail(20)
    costs = accounting(original, value, data[1])
    captured = value["captured"]
    result = {**value["valid_response"], "attempts": 2, "unresolved_attempts": [1], "actual_complete": False,
              "replacement_policy": "single-recorded-diagnostic-no-score-selection",
              "resolution_review_sha256": digest(review)}
    operation = {**rows["operation_1"][0], "status": "succeeded", "result": result,
                 "actual_usd": costs["known_diagnostic_actual_usd"],
                 "unresolved_attempt_bound_usd": costs["unresolved_attempt_bound_usd"],
                 "accounted_bound_usd": costs["accounted_bound_usd"], "actual_complete": False}
    report = {
        "operation": captured["operation"], "accepted_attempt": 2, "unresolved_attempts": [1],
        "original_outcome": "UNRESOLVED", "original_numeric_values_recovered": False,
        "policy": result["replacement_policy"], "diagnostic_sha256": digest(value),
        "resolution_review_sha256": digest(review), "accounting": costs,
        "limitation": "One invalid-logprob response replaced by the single recorded diagnostic; no row omitted. "
                      "The original numeric value is unavailable; the diagnostic did not reproduce the failure.",
    }
    credit = min(ledger.remaining_credit, money(data[1]["remaining_credit_usd"]))
    output = {
        "schema": "sufficiency-validation-resolution-v1", "captured": captured,
        "review_sha256": digest(review), "diagnostic_sha256": digest(value), "accounting": costs,
        "resolved": True, "breached": False, "pending_retained": False, "study_response_accepted": True,
        "original_outcome": "UNRESOLVED", "model_calls": 0, "authorizes_continuation": False,
        "resolution_epoch": ledger.owner, "report_annotation": report,
        "full_scope_check": capacity(state, rows["allocation"][0], data[0], review, credit),
    }
    changes = [
        (keys["resolution"], {"review": review, "value": output}, None),
        (keys["operation_1"], operation, rows["operation_1"][1]),
        (keys["attempt2"], {**rows["attempt2"][0], "status": "succeeded", "result_sha256": digest(result)},
         rows["attempt2"][1]),
    ]
    # Create-only fences also reject receipts arriving after the final snapshot.
    for number, key in ((1, "receipt_1"), (2, "receipt2")):
        changes.append((keys[key], {
            "schema": "sufficiency-validation-receipt-fence-v1", "request_sha256": None,
            "blocked_request_sha256": captured["request_sha256"], "attempt": number,
            "resolution_review_sha256": digest(review),
        }, None))
    state["pending"] = None
    ledger._write(state, etag, changes)
    return output


def execute(root, review, directory):
    evidence = validate_review(root, review)
    original, data, inspection, value, _ = evidence
    config, _, binding, storage = data[:4]
    with closing(InspectionStore(binding, diagnostic.inspection.InspectionBudget(100))) as store:
        try:
            store.authenticate()
        except Exception as error:
            exclusive_json(directory / "authentication.json", {"authenticated": False, "model_calls": 0,
                           "reason": diagnostic.failure_reason(error)})
            raise
        exclusive_json(directory / "authentication.json", {"authenticated": True, "model_calls": 0,
                       "token_acquisitions": 2, "process_timeout_seconds": 60})
        store.verify_account()
        ledger = SufficiencyLedger(store, binding, storage["storage"],
                                   remaining_credit=min(money(storage["remaining_credit_usd"]),
                                                        money(review["remaining_credit_usd"])),
                                   access_expires=storage["expires_at"])
        ledger.bind(root, config)
        snapshot = {}

        def envelope():
            state, _ = ledger._root()
            if state["epoch"] != value["captured"]["epoch"]:
                raise ControlError("Authority changed after the diagnostic.")
            ledger.recovery_hash = state["inference_recovery"]
            _, rows = rows_at(ledger, original)
            validate_rows(ledger, state, rows, original, data, inspection, value, review)
            snapshot.update(rows)
            return 100

        with ledger.session(requests=envelope):
            result = resolve(ledger, evidence, review, snapshot)
            exclusive_json(directory / "local-resolution.json", result)
    result["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "resolution.json", result)
    return result


def annotate_report(root):
    directory = root / "jobs" / STAGE
    if not directory.exists():
        return
    value = read_json(directory / "resolution.json")
    local = read_json(directory / "local-resolution.json")
    if ({k: v for k, v in value.items() if k != "storage_requests_used"} != local
            or value.get("resolved") is not True or value.get("study_response_accepted") is not True
            or value.get("model_calls") != 0 or value.get("authorizes_continuation") is not False):
        raise ControlError("Confirmed resolution evidence is required for reporting.")
    annotation = value["report_annotation"]
    diagnostic_value = read_json(root / "jobs" / diagnostic.STAGE / "local-diagnostic.json")
    if (value.get("schema") != "sufficiency-validation-resolution-v1"
            or value["diagnostic_sha256"] != digest(diagnostic_value)
            or value["captured"] != diagnostic_value["captured"]
            or annotation["diagnostic_sha256"] != value["diagnostic_sha256"]
            or annotation["accounting"] != value["accounting"]
            or annotation["resolution_review_sha256"] != value["review_sha256"]
            or annotation["operation"] != value["captured"]["operation"]):
        raise ControlError("Resolution report binding changed.")
    path = root / "llm_report.json"
    report = read_json(path)
    annotations = [annotation]
    if report.get("validation_replacements", annotations) != annotations:
        raise ControlError("Report contains conflicting replacement evidence.")
    report["validation_replacements"] = annotations
    if annotation["limitation"] not in report["limitations"]:
        report["limitations"].append(annotation["limitation"])
    write_json(path, report)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "resolve"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--diagnostic-review", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-validation-resolution", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.diagnostic_review or not args.output or args.review or args.execute_approved_validation_resolution:
            parser.error("Offline template requires --diagnostic-review and --output only.")
        output = external_path(args.output)
        if output == root or root in output.parents:
            parser.error("Private review must remain outside the preserved run.")
        exclusive_json(output, template(root, external_path(args.diagnostic_review)))
        print(json.dumps({"cloud_access": False, "checks_default_false": True}))
        return
    if not args.review or not args.execute_approved_validation_resolution or args.diagnostic_review or args.output:
        parser.error("Resolution requires its private review and separate explicit consent.")
    review = read_json(external_path(args.review))
    validate_review(root, review)
    directory = root / "jobs" / STAGE
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "resolution.started", {"review_sha256": digest(review)})
    try:
        value = execute(root, review, directory)
    except Exception as error:
        exclusive_json(directory / "failure.json", {"error_type": type(error).__name__,
                                                   "cloud_access_may_have_occurred": True})
        raise
    print(json.dumps({k: value[k] for k in ("resolved", "model_calls", "pending_retained",
                                           "authorizes_continuation", "storage_requests_used")}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("VALIDATION RESOLUTION STOPPED; preserve evidence and do not retry.", file=sys.stderr)
        raise SystemExit(1) from None

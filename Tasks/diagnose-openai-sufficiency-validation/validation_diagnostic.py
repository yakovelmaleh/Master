"""One separately approved diagnostic sample; never replace a study response."""

import argparse
from contextlib import ExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace as NS

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "inspect-openai-sufficiency-validation"))
import inspect_validation as inspection
sys.path.insert(0, str(TASK.parent / "diagnose-openai-sufficiency-logprobs"))
import numeric_diagnostics as numeric
import one_shot
from cloud_control import ControlError, unexpired
from cost_control import inference_bound, money
from inspection_auth import InspectionStore, failure_reason
from ledger import SufficiencyLedger
from protocol import digest, external_path, file_hash, read_json
from sufficiency import budget_limits, demonstrations

STAGE = "diagnose-validation"
CHECKS = (
    "workers_stopped_and_inspection_reviewed", "original_attempt_and_reservations_retained",
    "one_new_sample_not_recovery_or_study_replacement",
    "duplicate_charging_risk_and_single_attempt_approved",
    "same_request_no_retries_no_continuation", "current_credit_and_storage_reviewed",
)
exclusive_json = one_shot.exclusive_json


def implementation_hash():
    return digest({path.name: file_hash(path) for path in sorted(TASK.glob("*.py"))})


def original_usage_cost(data):
    usage = data[6][data[5]["operation"]]["summary"]["usage"]
    rates = data[1]["rates"]
    return (money(usage["input_tokens"]) * money(rates["input_per_million"])
            + money(usage["output_tokens"]) * money(rates["output_per_million"])) / 1000000


def inputs(root, inspection_path):
    inspection_review = read_json(inspection_path)
    data = inspection.validate_review(root, inspection_review)
    config, approval, binding, storage, _, context, responses, requests = data
    directory = root / "jobs" / inspection.STAGE
    paths = {name: directory / name for name in (
        "inspection.json", "worker-status.json", "worker.started", "inspection.started",
        "submission.json", "submit.sbatch", "authentication.json",
    )}
    report, status, submission = (read_json(paths[name]) for name in (
        "inspection.json", "worker-status.json", "submission.json",
    ))
    if (report.get("schema") != "sufficiency-validation-inspection-v1"
            or report.get("review_sha256") != digest(inspection_review) or report.get("context") != context
            or any(report.get(key) is not value for key, value in {
                "pending_matches_failure": True, "preceding_operation_succeeded": True,
                "failed_receipt_present": False, "breached": False,
                "training_quarantined": True, "authorizes_continuation": False,
            }.items())
            or report.get("failed_outcome") != "UNRESOLVED" or report.get("model_calls") != 0
            or type(report.get("inspection_requests_used")) is not int
            or not 0 <= report["inspection_requests_used"] <= 100
            or status.get("status") != "succeeded" or status.get("model_calls") != 0
            or status.get("authorizes_continuation") is not False
            or status.get("inspection_requests_used") != report["inspection_requests_used"]
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or read_json(paths["worker.started"]) != {"job_id": status["job_id"]}
            or read_json(paths["inspection.started"]) != {"review_sha256": digest(inspection_review)}
            or read_json(paths["authentication.json"]).get("authenticated") is not True
            or submission.get("job_id") != status["job_id"] or submission.get("status") != "submitted"
            or submission.get("stage") != inspection.STAGE
            or submission.get("validation_inspection_approved") is not True
            or submission.get("script_sha256") != file_hash(paths["submit.sbatch"])
            or submission.get("validation_inspection_review") != inspection.queued_review(root, inspection_path)
            or (directory / "failure.json").exists()):
        raise ControlError("The exact successful unresolved validation inspection is required.")
    records, rows = inspection.evaluation.runner.partition(root, inspection.CELL, "validation")
    retained = money(report["failed_operation_reserved_usd"])
    if retained <= 0 or retained != inference_bound(rows[1]["input_tokens"], config, approval):
        raise ControlError("Failed operation reservation differs from the frozen request bound.")
    if original_usage_cost(data) > retained / 3:
        raise ControlError("Original reported usage exceeds its attempt allowance; review accounting first.")
    return data, inspection_review, report, paths, records[1]["messages"]


def template(root, inspection_path):
    data, _, report, paths, _ = inputs(root, inspection_path)
    config, _, binding, storage, _, context, _, _ = data
    retained = money(report["failed_operation_reserved_usd"])
    return {
        "schema": "sufficiency-validation-diagnostic-review-v1", "context": context,
        "inspection_review_path": str(inspection_path), "inspection_review_sha256": file_hash(inspection_path),
        "inspection_files": {name: file_hash(path) for name, path in paths.items()},
        "authority_sha256": digest(binding), "storage_approval_sha256": digest(storage),
        "implementation_sha256": implementation_hash(),
        "inspection_helper_sha256": inspection.implementation_hash(),
        "numeric_helper_sha256": file_hash(Path(numeric.__file__)),
        "shared_diagnostic_helpers_sha256": one_shot.implementation_hash(),
        "target_attempt": 2, "max_new_model_requests": 1,
        "storage_request_limit": 100, "storage_sessions": 1, "token_acquisitions": 3,
        "budget_limits": budget_limits(config), "operation_reservation_retained_usd": str(retained),
        "original_attempt_allowance_usd": str(retained / 3),
        "original_reported_usage_usd": str(original_usage_cost(data)),
        "new_diagnostic_allowance_usd": str(retained / 3),
        "remaining_credit_usd": "0", "expires_at": "", "execution_approved": False,
        "checks": {key: False for key in CHECKS},
    }


def validate_review(root, review):
    path = external_path(review["inspection_review_path"])
    expected = template(root, path)
    editable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected)
            or any(review[key] != value for key, value in expected.items() if key not in editable)
            or review["execution_approved"] is not True or set(review["checks"]) != set(CHECKS)
            or any(review["checks"][key] is not True for key in CHECKS)):
        raise ControlError("An exact, separately approved single-sample diagnostic review is required.")
    unexpired(review["expires_at"])
    data = inputs(root, path)
    expiry = datetime.fromisoformat(review["expires_at"].replace("Z", "+00:00"))
    if expiry > datetime.fromisoformat(data[1]["expires_at"].replace("Z", "+00:00")):
        raise ControlError("Diagnostic approval cannot outlive the inspection or underlying approvals.")
    if money(review["remaining_credit_usd"]) <= money(data[0][0]["credit_reserve_usd"]):
        raise ControlError("Current reviewed credit is required.")
    return data


def queued_review(root, path):
    validate_review(root, read_json(path))
    return {"review_path": str(path), "review_sha256": file_hash(path),
            "implementation_sha256": implementation_hash()}


def snapshot_rows(ledger, report):
    run = report["context"]["run"]
    keys = {
        "allocation": "run:" + run,
        "job_grant": ledger._key(run, "validate:" + inspection.LABEL, "sufficiency-evaluation-job"),
        "renewal": "sufficiency-storage-renewal:" + ledger.storage_review_hash,
        "historical_recovery": "inference-recovery:" + ledger.recovery_hash,
    }
    for index, name in enumerate(inspection.OPERATIONS):
        keys.update({f"operation_{index}": ledger._key(run, name),
                     f"attempt_{index}": ledger._key(run, name + ":1", "attempt"),
                     f"receipt_{index}": ledger._key(run, name + ":1", "receipt")})
    if set(keys) != set(report["entities"]):
        raise ControlError("Inspection entity coverage changed.")
    rows = {kind: ledger.store.get(key) for kind, key in keys.items()}
    if any(report["entities"][kind] != {"sha256": digest(value), "etag_sha256": digest(etag)}
           for kind, (value, etag) in rows.items()):
        raise ControlError("Inspection snapshot changed; no new request permitted.")
    if rows["receipt_1"][0] is not None:
        raise ControlError("A failed-row receipt exists; do not sample again.")
    return keys, rows


def session_envelope(ledger, report):
    state, etag = ledger._root()
    if digest(state) != report["state_sha256"] or digest(etag) != report["state_etag_sha256"]:
        raise ControlError("Authority changed after inspection; no diagnostic grant permitted.")
    ledger.recovery_hash = state["inference_recovery"]
    snapshot_rows(ledger, report)
    return 100


def grant(ledger, review, report):
    unexpired(review["expires_at"])
    ledger.renew()
    state, etag = ledger._root()
    keys, rows = snapshot_rows(ledger, report)
    allocation, operation, attempt = (rows[kind][0] for kind in ("allocation", "operation_1", "attempt_1"))
    context = review["context"]
    run, name = context["run"], context["operation"]
    retained = money(review["operation_reservation_retained_usd"])
    storage = money(state["storage"]["reserve_usd"])
    credit = min(ledger.remaining_credit, money(allocation["approval"]["remaining_credit_usd"]))
    if (state["epoch"] != ledger.owner or state["pending"] != [run, name] or state["breached"]
            or operation["status"] != "dispatched" or operation["attempts"] != 1
            or attempt["status"] != "dispatched" or operation.get("result") is not None
            or operation["request_sha256"] != context["request_sha256"][name]
            or money(operation["reserved"]) != retained
            or money(review["original_attempt_allowance_usd"]) + money(review["new_diagnostic_allowance_usd"]) > retained
            or not retained <= money(allocation["used"]) <= money(allocation["reserved"])
            or money(state["total"]) + storage > money(ledger.config["total_limit_usd"])
            or money(state["pilot_total"]) + storage > money(ledger.config["pilot_limit_usd"])
            or money(state["total"]) + storage + money(ledger.config["credit_reserve_usd"]) > credit):
        raise ControlError("Pending identity or retained financial bounds prevent the diagnostic.")
    ledger.store.budget.require_tail(40)
    captured = {"run": run, "operation": name, "attempt": 2, "epoch": ledger.owner,
                "request_sha256": operation["request_sha256"], "review_sha256": digest(review)}
    ledger._write(state, etag, [
        (keys["operation_1"], {**operation, "attempts": 2, "epoch": ledger.owner}, rows["operation_1"][1]),
        (ledger._key(run, name + ":2", "attempt"),
         {"status": "dispatched", "epoch": ledger.owner, "request_sha256": operation["request_sha256"]}, None),
        (ledger._key(run, name + ":1", "sufficiency-validation-unresolved"), {
            "outcome": "UNRESOLVED", "response_status": "unscorable", "operation_before": operation,
            "attempt_sha256": digest(attempt), "inspection_sha256": review["inspection_files"]["inspection.json"],
            "review_sha256": digest(review), "allowance_usd": review["original_attempt_allowance_usd"],
            "reported_usage_usd": review["original_reported_usage_usd"],
        }, None),
        (ledger._key(run, name + ":2", "sufficiency-validation-grant"),
         {"captured": captured, "review": review}, None),
    ])
    ledger.active = (run, name)
    return captured


def check_capture(ledger, captured):
    state, etag = ledger._root()
    run, name = captured["run"], captured["operation"]
    operation = ledger.operation(run, name)
    attempt, _ = ledger.store.get(ledger._key(run, name + ":2", "attempt"))
    saved, _ = ledger.store.get(ledger._key(run, name + ":2", "sufficiency-validation-grant"))
    if (state["epoch"] != ledger.owner or state["epoch"] != captured["epoch"]
            or state["pending"] != [run, name] or operation["status"] != "dispatched"
            or operation["attempts"] != 2 or operation["epoch"] != captured["epoch"]
            or operation["request_sha256"] != captured["request_sha256"]
            or attempt is None or attempt.get("status") != "dispatched" or attempt.get("epoch") != captured["epoch"]
            or attempt.get("request_sha256") != captured["request_sha256"]
            or saved is None or saved.get("captured") != captured
            or digest(saved.get("review")) != captured["review_sha256"]):
        raise ControlError("Captured diagnostic ownership or attempt changed.")
    return state, etag


def save_diagnostic(ledger, captured, value):
    ledger.renew()
    state, etag = check_capture(ledger, captured)
    ledger._write(state, etag, [
        (ledger._key(captured["run"], captured["operation"] + ":2", "sufficiency-validation-diagnostic"), value, None),
    ])


def execute(root, review, directory):
    data, _, report, _, pair = validate_review(root, review)
    config, approval, binding, storage = data[:4]
    examples = demonstrations(root)
    from azure.identity import AzureCliCredential
    from openai import OpenAI

    with ExitStack() as stack:
        store = InspectionStore(binding, inspection.InspectionBudget(100))
        stack.callback(store.close)
        start, phase = time.monotonic(), "storage_tokens"
        try:
            store.authenticate()
            phase = "model_token"
            with AzureCliCredential(process_timeout=60) as credential:
                token = credential.get_token("https://cognitiveservices.azure.com/.default")
            if token.expires_on <= time.time() + 300:
                raise ControlError("Model token lifetime too short; no lease or diagnostic grant.")
        except Exception as error:
            exclusive_json(directory / "authentication.json", {
                "authenticated": False, "phase": phase, "reason": failure_reason(error),
                "scope_count": 3, "process_timeout_seconds": 60,
                "elapsed_seconds": round(time.monotonic() - start, 3),
            })
            raise
        exclusive_json(directory / "authentication.json", {
            "authenticated": True, "scope_count": 3, "process_timeout_seconds": 60,
            "elapsed_seconds": round(time.monotonic() - start, 3),
        })

        def cached_token():
            if token.expires_on <= time.time() + 120:
                raise ControlError("Model token expiring; no refresh under the lease.")
            return token.token

        store.verify_account()
        ledger = SufficiencyLedger(store, binding, storage["storage"],
                                   remaining_credit=min(money(storage["remaining_credit_usd"]),
                                                        money(review["remaining_credit_usd"])),
                                   access_expires=storage["expires_at"])
        ledger.bind(root, config)
        ledger.storage_review_hash = digest(storage)
        client = OpenAI(base_url=approval["endpoint"].rstrip("/") + "/openai/v1/",
                        api_key=cached_token, max_retries=0, timeout=60)
        stack.callback(client.close)
        with ledger.session(requests=lambda: session_envelope(ledger, report)):
            cached_token()
            captured = grant(ledger, review, report)
            numeric_evidence = None

            def guard():
                unexpired(review["expires_at"])
                cached_token()
                store.budget.require_tail(25)
                ledger.guard_remote()
                check_capture(ledger, captured)
                if any(store.get(ledger._key(captured["run"], captured["operation"] + ":" + str(number), "receipt"))[0]
                       is not None for number in (1, 2)):
                    raise ControlError("A late receipt appeared; no diagnostic request allowed.")

            def record_numeric(evidence):
                nonlocal numeric_evidence
                exclusive_json(directory / "numeric-response.json", {"captured": captured, "response": evidence})
                numeric_evidence = evidence

            def numeric_create(**kwargs):
                response = client.chat.completions.create(**kwargs)
                backend.phase = "diagnostic_write"
                return numeric.capture_response(response, config["model"], record_numeric)

            backend = one_shot.DiagnosticBackend(
                NS(chat=NS(completions=NS(create=numeric_create))), approval, config, examples, guard,
                lambda summary: exclusive_json(directory / "response-summary.json",
                                                {"captured": captured, "summary": summary}),
            )
            observation = one_shot.capture(backend, pair)
            if numeric_evidence is not None and not numeric_evidence["capture_complete"]:
                observation["reason"] = "numeric_capture_limit_exceeded"
            value = {
                "schema": "sufficiency-validation-diagnostic-v1", "captured": captured,
                "original_outcome": "UNRESOLVED", "diagnostic_only": True, "pending_retained": True,
                "study_response_accepted": False, "original_numeric_values_recovered": False,
                "authorizes_continuation": False, "numeric_evidence": numeric_evidence, **observation,
            }
            exclusive_json(directory / "local-diagnostic.json", value)
            save_diagnostic(ledger, captured, value)
    value["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "diagnostic.json", value)
    return value


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "diagnose"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--inspection-review", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-validation-diagnostic", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.inspection_review or not args.output or args.review or args.execute_approved_validation_diagnostic:
            parser.error("Offline template needs --inspection-review and --output only.")
        output = external_path(args.output)
        if output == root or root in output.parents:
            parser.error("Keep the private review outside the preserved run.")
        exclusive_json(output, template(root, external_path(args.inspection_review)))
        print(json.dumps({"cloud_access": False, "checks_default_false": True}))
        return
    if not args.review or not args.execute_approved_validation_diagnostic or args.inspection_review or args.output:
        parser.error("Diagnostic execution needs its private --review and separate explicit consent.")
    review = read_json(external_path(args.review))
    validate_review(root, review)
    directory = root / "jobs" / STAGE
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "diagnostic.started", {"review_sha256": digest(review)})
    try:
        value = execute(root, review, directory)
    except Exception as error:
        exclusive_json(directory / "failure.json", {"error_type": type(error).__name__,
                                                   "cloud_access_may_have_occurred": True})
        raise
    print(json.dumps({key: value[key] for key in (
        "model_requests", "scorable_response", "reason", "http_status", "pending_retained",
        "diagnostic_only", "study_response_accepted", "authorizes_continuation", "storage_requests_used",
    )}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("VALIDATION DIAGNOSTIC STOPPED; retain pending state and do not retry.", file=sys.stderr)
        raise SystemExit(1) from None

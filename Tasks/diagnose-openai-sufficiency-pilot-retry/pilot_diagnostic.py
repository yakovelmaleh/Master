"""One diagnostic sample bound to a confirmed failed-pilot inspection."""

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
sys.path.insert(0, str(TASK.parent / "inspect-openai-sufficiency-pilot-retry"))
import pilot_failure as inspection
sys.path.insert(0, str(TASK.parent / "diagnose-openai-sufficiency-validation"))
import validation_diagnostic as previous
from cloud_control import ControlError, storage_plan, unexpired
from cost_control import inference_bound, money
from ledger import SufficiencyLedger
from protocol import digest, external_path, file_hash, read_json

STAGE = "diagnose-pilot-retry"
CHECKS = (
    "workers_stopped_and_exact_inspection_reviewed", "original_unresolved_and_reservations_retained",
    "one_new_sample_not_recovery_or_study_replacement", "possible_duplicate_charge_approved",
    "same_request_no_retry_or_continuation", "current_credit_and_storage_reviewed",
    "capacity_proposal_only_no_expansion_authorized",
)
exclusive_json = inspection.exclusive_json


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def capacity_proposal(data, report):
    config, approval, _, storage, prepared, _ = data
    old = storage["storage"]
    baseline = report["baseline_remaining_schedule"]
    remaining = report["remaining_capacity"]
    # One diagnostic, a possible separate resolution, and a possible separate renewal.
    tail = {"requests": 300, "sessions": 3}
    additions = {k: max(0, baseline[k] + tail[k] - remaining[k]) for k in tail}
    proposed = {**old, "max_requests": old["max_requests"] + additions["requests"],
                "max_sessions": old["max_sessions"] + additions["sessions"]}
    storage_plan(proposed)
    worksheet = money(proposed["margin"]) * (
        proposed["max_requests"] * money(proposed["request_usd"])
        + sum(money(proposed[k]) for k in ("bootstrap_usd", "capacity_usd", "transfer_usd"))
    )
    estimate = inspection.estimate(prepared, config, approval)
    full = money(report["cumulative_reserved_usd"]) + money(estimate["full"]) - money(estimate["pilot"])
    if full > money(config["total_limit_usd"]):
        raise ControlError("Projected complete study exceeds the unchanged total cap.")
    return {
        "added_requests": additions["requests"], "added_sessions": additions["sessions"],
        "proposed_max_requests": proposed["max_requests"], "proposed_max_sessions": proposed["max_sessions"],
        "minimum_storage_reserve_usd": str(worksheet), "unchanged_storage_reserve_usd": old["reserve_usd"],
        "unchanged_total_cap_usd": config["total_limit_usd"], "recovery_tail": tail,
        "remaining_baseline": baseline, "projected_full_bound_usd": str(full),
        "requires_cloud_allocation_check": True, "capacity_execution_approved": False,
        "conditional_on_separate_resolution_and_renewal": True,
    }


def inputs(root, inspection_path):
    inspected_review = read_json(inspection_path)
    data, historical, context, responses, requests = inspection.validate_review(root, inspected_review)
    directory = root / "jobs" / inspection.INSPECT
    paths = {name: directory / name for name in (
        "result.json", "worker-status.json", "worker.started", "pilot-diagnostics.started",
        "submission.json", "submit.sbatch", "authentication.json",
    )}
    report, status, submission = (read_json(paths[name]) for name in (
        "result.json", "worker-status.json", "submission.json",
    ))
    if (report.get("schema") != "sufficiency-pilot-retry-inspection-v1"
            or report.get("stage") != inspection.INSPECT
            or report.get("review_sha256") != digest(inspected_review) or report.get("context") != context
            or any(report.get(k) is not v for k, v in {
                "pending_retained": True, "pending_matches_failure": True, "preceding_operation_succeeded": True,
                "failed_receipt_present": False, "breached": False, "training_quarantined": True,
                "authorizes_continuation": False, "original_numeric_value_recovered": False,
            }.items())
            or report.get("failed_outcome") != "UNRESOLVED" or report.get("model_calls") != 0
            or type(report.get("storage_requests_used")) is not int or not 0 <= report["storage_requests_used"] <= 100
            or status.get("status") != "succeeded" or status.get("stage") != inspection.INSPECT
            or status.get("model_calls") != 0 or status.get("pending_retained") is not True
            or status.get("authorizes_continuation") is not False
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or read_json(paths["worker.started"]) != {"job_id": status["job_id"]}
            or read_json(paths["pilot-diagnostics.started"]) != {"review_sha256": digest(inspected_review)}
            or read_json(paths["authentication.json"]).get("authenticated") is not True
            or submission.get("job_id") != status["job_id"] or submission.get("status") != "submitted"
            or submission.get("stage") != inspection.INSPECT
            or submission.get("pilot_diagnostics_approved") is not True
            or submission.get("script_sha256") != file_hash(paths["submit.sbatch"])
            or submission.get("pilot_diagnostics_review") != inspection.queued_review(
                root, inspection_path, inspection.INSPECT)
            or (directory / "failure.json").exists()):
        raise ControlError("Exact successful unresolved inspection is required.")
    name = context["operations"][1]
    cell, index = name[len("validation-"):].rsplit("-", 1)
    records, rows = inspection.evaluation.runner.partition(root, cell, "validation")
    retained = money(report["failed_operation_reserved_usd"])
    allowance = inference_bound(rows[int(index)]["input_tokens"], data[0], data[1]) / 3
    usage = responses[name]["summary"]["usage"]
    rates = data[1]["rates"]
    original_cost = (money(usage["input_tokens"]) * money(rates["input_per_million"])
                     + money(usage["output_tokens"]) * money(rates["output_per_million"])) / 1000000
    if retained != allowance * 3 or original_cost > allowance:
        raise ControlError("Original reservation or reported usage exceeds the frozen attempt bound.")
    return data, inspected_review, report, paths, records[int(index)]["messages"], str(original_cost)


def template(root, inspection_path):
    data, _, report, paths, _, original_cost = inputs(root, inspection_path)
    retained = money(report["failed_operation_reserved_usd"])
    return {
        "schema": "sufficiency-pilot-retry-diagnostic-review-v1", "stage": STAGE,
        "context": report["context"], "inspection_review_path": str(inspection_path),
        "inspection_review_sha256": file_hash(inspection_path),
        "inspection_files": {name: file_hash(path) for name, path in paths.items()},
        "implementation_sha256": implementation_hash(), "inspection_helpers": inspection.helper_hashes(),
        "previous_diagnostic_sha256": previous.implementation_hash(),
        "storage_review_sha256": digest(data[3]), "target_attempt": 2, "max_new_model_requests": 1,
        "storage_request_limit": 100, "storage_sessions": 1, "token_acquisitions": 3,
        "operation_reservation_retained_usd": str(retained),
        "original_attempt_allowance_usd": str(retained / 3),
        "original_reported_usage_usd": original_cost, "new_diagnostic_allowance_usd": str(retained / 3),
        "capacity_proposal": capacity_proposal(data, report),
        "remaining_credit_usd": "0", "expires_at": "", "execution_approved": False,
        "checks": {key: False for key in CHECKS},
    }


def validate_review(root, review):
    path = external_path(review["inspection_review_path"])
    expected = template(root, path)
    editable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected) or any(review[k] != v for k, v in expected.items() if k not in editable)
            or review["execution_approved"] is not True or set(review["checks"]) != set(CHECKS)
            or any(v is not True for v in review["checks"].values())):
        raise ControlError("An exact separate one-sample approval is required.")
    values = inputs(root, path)
    inspection.reviewed_expiry(review, values[0])
    if datetime.fromisoformat(review["expires_at"].replace("Z", "+00:00")) > datetime.fromisoformat(
        values[1]["expires_at"].replace("Z", "+00:00")
    ):
        raise ControlError("Diagnostic permission cannot outlive this inspection approval.")
    credit = min(money(review["remaining_credit_usd"]), money(values[0][1]["remaining_credit_usd"]),
                 money(values[0][3]["remaining_credit_usd"]))
    if money(review["capacity_proposal"]["projected_full_bound_usd"]) + money(
        values[0][0]["credit_reserve_usd"]
    ) > credit:
        raise ControlError("Current credit cannot cover the full bound plus protected reserve.")
    return values


def queued_review(root, path):
    validate_review(root, read_json(path))
    return {"review_path": str(path), "review_sha256": file_hash(path),
            "implementation_sha256": implementation_hash()}


def snapshot_rows(ledger, report):
    context = report["context"]
    run = context["run"]
    keys = {
        "allocation": "run:" + run,
        "grant": ledger._key(run, "validate:" + context["job_label"], "sufficiency-evaluation-job"),
        "renewal": "sufficiency-storage-renewal:" + ledger.storage_review_hash,
        "recovery": "inference-recovery:" + ledger.recovery_hash,
    }
    for index, name in enumerate(context["operations"]):
        keys.update({f"operation_{index}": ledger._key(run, name),
                     f"attempt_{index}": ledger._key(run, name + ":1", "attempt"),
                     f"receipt_{index}": ledger._key(run, name + ":1", "receipt")})
    if set(keys) != set(report["entities"]):
        raise ControlError("Inspection entity coverage differs.")
    rows = {kind: ledger.store.get(key) for kind, key in keys.items()}
    if any(report["entities"][kind] != {"sha256": digest(v), "etag_sha256": digest(e)}
           for kind, (v, e) in rows.items()):
        raise ControlError("Inspection snapshot changed; no new sample allowed.")
    if rows["receipt_1"][0] is not None:
        raise ControlError("A receipt exists; no diagnostic replay allowed.")
    return keys, rows


def session_envelope(ledger, report):
    state, etag = ledger._root()
    if digest(state) != report["state_sha256"] or digest(etag) != report["state_etag_sha256"]:
        raise ControlError("Authority changed after inspection; do not dispatch.")
    ledger.recovery_hash = state["inference_recovery"]
    snapshot_rows(ledger, report)
    return 100


def grant(ledger, review, report):
    unexpired(review["expires_at"])
    ledger.renew()
    state, etag = ledger._root()
    keys, rows = snapshot_rows(ledger, report)
    allocation, operation, attempt = (rows[k][0] for k in ("allocation", "operation_1", "attempt_1"))
    run, name = review["context"]["run"], review["context"]["operations"][1]
    retained = money(review["operation_reservation_retained_usd"])
    storage = money(state["storage"]["reserve_usd"])
    credit = min(ledger.remaining_credit, money(allocation["approval"]["remaining_credit_usd"]))
    estimate = inspection.estimate(ledger.prepared, ledger.config, allocation["approval"])
    full = money(state["total"]) - money(allocation["reserved"]) + money(estimate["full"])
    if (state["epoch"] != ledger.owner or state["pending"] != [run, name] or state["breached"]
            or state["deployment"] or not state.get("quarantine")
            or operation["status"] != "dispatched" or operation["attempts"] != 1
            or attempt["status"] != "dispatched" or operation.get("result") is not None
            or operation["request_sha256"] != review["context"]["request_sha256"][name]
            or money(operation["reserved"]) != retained
            or money(review["original_attempt_allowance_usd"]) + money(review["new_diagnostic_allowance_usd"]) > retained
            or not retained <= money(allocation["used"]) <= money(allocation["reserved"])
            or money(state["total"]) + storage > money(ledger.config["total_limit_usd"])
            or money(state["pilot_total"]) + storage > money(ledger.config["pilot_limit_usd"])
            or money(allocation["reserved"]) != money(estimate["pilot"]) - storage
            or full != money(review["capacity_proposal"]["projected_full_bound_usd"])
            or full > money(ledger.config["total_limit_usd"])
            or full + money(ledger.config["credit_reserve_usd"]) > credit):
        raise ControlError("Pending identity or retained financial bounds prevent the sample.")
    ledger.store.budget.require_tail(40)
    captured = {"run": run, "operation": name, "attempt": 2, "epoch": ledger.owner,
                "request_sha256": operation["request_sha256"], "review_sha256": digest(review)}
    ledger._write(state, etag, [
        (keys["operation_1"], {**operation, "attempts": 2, "epoch": ledger.owner}, rows["operation_1"][1]),
        (ledger._key(run, name + ":2", "attempt"),
         {"status": "dispatched", "epoch": ledger.owner, "request_sha256": operation["request_sha256"]}, None),
        (ledger._key(run, name + ":1", "sufficiency-validation-unresolved"), {
            "outcome": "UNRESOLVED", "response_status": "unscorable", "operation_before": operation,
            "attempt_sha256": digest(attempt), "inspection_sha256": review["inspection_files"]["result.json"],
            "review_sha256": digest(review), "allowance_usd": review["original_attempt_allowance_usd"],
            "reported_usage_usd": review["original_reported_usage_usd"],
        }, None),
        (ledger._key(run, name + ":2", "sufficiency-validation-grant"),
         {"captured": captured, "review": review}, None),
    ])
    ledger.active = (run, name)
    return captured


def execute(root, review, directory):
    data, _, report, _, pair, _ = validate_review(root, review)
    config, approval, binding, storage, prepared, _ = data
    examples = inspection.evaluation.demonstrations(root)
    from azure.identity import AzureCliCredential
    from openai import OpenAI

    with ExitStack() as stack:
        store = inspection.InspectionStore(binding, inspection.InspectionBudget(100))
        stack.callback(store.close)
        store.authenticate()
        with AzureCliCredential(process_timeout=60) as credential:
            token = credential.get_token("https://cognitiveservices.azure.com/.default")
        if token.expires_on <= time.time() + 300:
            raise ControlError("Model token too short-lived; no diagnostic grant.")
        exclusive_json(directory / "authentication.json",
                       {"authenticated": True, "token_acquisitions": 3, "process_timeout_seconds": 60})

        def cached_token():
            if token.expires_on <= time.time() + 120:
                raise ControlError("Model token expiring; no refresh under lease.")
            return token.token

        store.verify_account()
        ledger = SufficiencyLedger(
            store, binding, storage["storage"],
            remaining_credit=min(money(storage["remaining_credit_usd"]), money(review["remaining_credit_usd"])),
            access_expires=storage["expires_at"],
        )
        ledger.bind(root, config)
        ledger.prepared, ledger.storage_review_hash = prepared, digest(storage)
        client = OpenAI(base_url=approval["endpoint"].rstrip("/") + "/openai/v1/",
                        api_key=cached_token, max_retries=0, timeout=60)
        stack.callback(client.close)
        with ledger.session(requests=lambda: session_envelope(ledger, report)):
            cached_token()
            captured = grant(ledger, review, report)
            evidence = None

            def guard():
                unexpired(review["expires_at"])
                cached_token()
                store.budget.require_tail(25)
                ledger.guard_remote()
                previous.check_capture(ledger, captured)
                if any(store.get(ledger._key(captured["run"], captured["operation"] + ":" + str(i), "receipt"))[0]
                       is not None for i in (1, 2)):
                    raise ControlError("Late receipt appeared; no model request allowed.")

            def record_numeric(value):
                nonlocal evidence
                exclusive_json(directory / "numeric-response.json", {"captured": captured, "response": value})
                evidence = value

            def create(**kwargs):
                response = client.chat.completions.create(**kwargs)
                backend.phase = "diagnostic_write"
                return inspection.numeric.capture_response(response, config["model"], record_numeric)

            backend = previous.one_shot.DiagnosticBackend(
                NS(chat=NS(completions=NS(create=create))), approval, config, examples, guard,
                lambda summary: exclusive_json(directory / "response-summary.json",
                                                {"captured": captured, "summary": summary}),
            )
            observation = previous.one_shot.capture(backend, pair)
            if evidence is not None and not evidence["capture_complete"]:
                observation["reason"] = "numeric_capture_limit_exceeded"
            value = {
                "schema": "sufficiency-pilot-retry-diagnostic-v1", "stage": STAGE, "captured": captured,
                "original_outcome": "UNRESOLVED", "diagnostic_only": True, "pending_retained": True,
                "study_response_accepted": False, "original_numeric_values_recovered": False,
                "authorizes_continuation": False, "numeric_evidence": evidence, **observation,
                "capacity_proposal": review["capacity_proposal"], "capacity_expanded": False,
            }
            exclusive_json(directory / "local-diagnostic.json", value)
            previous.save_diagnostic(ledger, captured, value)
    value["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "diagnostic.json", value)
    return value


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "execute"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--inspection-review", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-pilot-sample", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.inspection_review or not args.output or args.review or args.execute_approved_pilot_sample:
            parser.error("Template requires only --inspection-review and --output.")
        path = external_path(args.output)
        if path == root or root in path.parents:
            parser.error("Keep private reviews outside the run.")
        exclusive_json(path, template(root, external_path(args.inspection_review)))
        print('{"cloud_access":false,"checks_default_false":true}')
        return
    if not args.review or not args.execute_approved_pilot_sample or args.output or args.inspection_review:
        parser.error("Execution requires the separate review and explicit single-sample consent.")
    review = read_json(external_path(args.review))
    validate_review(root, review)
    directory = root / "jobs" / STAGE
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "diagnostic.started", {"review_sha256": digest(review)})
    try:
        value = execute(root, review, directory)
    except Exception as error:
        exclusive_json(directory / "failure.json",
                       {"error_type": type(error).__name__, "cloud_access_may_have_occurred": True})
        raise
    print(json.dumps({k: value[k] for k in (
        "model_requests", "scorable_response", "reason", "pending_retained",
        "study_response_accepted", "capacity_expanded", "storage_requests_used",
    )}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("PILOT SAMPLE STOPPED; preserve pending state and do not replay.", file=sys.stderr)
        raise SystemExit(1) from None

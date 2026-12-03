"""Accept only the recorded pilot diagnostic under installed, renewed permissions."""

import argparse
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "renew-openai-sufficiency-permissions"))
import renew_permissions as renewal
from cloud_control import ControlError, unexpired
from cost_control import estimate, money
from inspection_auth import InspectionStore
from ledger import SufficiencyLedger
from protocol import digest, external_path, file_hash, read_json, write_json

previous = renewal.validation_resolution
diagnostic = renewal.diagnostic
exclusive_json = renewal.exclusive_json
STAGE = "resolve-pilot-retry"
POLICY = "single-recorded-diagnostic-no-score-selection"
CHECKS = (
    "workers_stopped_and_installed_renewal_reviewed",
    "accept_only_recorded_attempt2_without_score_selection",
    "original_unresolved_and_all_reservations_retained",
    "known_plus_unresolved_accounting_reviewed",
    "receipt_fences_and_exact_pending_resolution_approved",
    "current_credit_and_full_remaining_capacity_reviewed",
    "report_replacement_no_new_sample_or_continuation",
)


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def inputs(root, path):
    """Audit the confirmed renewal chain without reactivating its expired review."""
    config, binding = renewal.frozen_study(root), renewal.binding_at()
    reviewed = read_json(path)
    directory = root / "jobs" / renewal.STAGE
    names = ("result.json", "local-result.json", "worker-status.json", "worker.started",
             "submission.json", "submit.sbatch", "renewal.started", "authentication.json",
             "installation.json", "previous-authorization.json", "previous-cloud-approval.json",
             "new-authorization.json", "new-cloud-approval.json")
    files = {str(directory / name): file_hash(directory / name) for name in names}
    result, status, submission = (read_json(directory / name) for name in (
        "result.json", "worker-status.json", "submission.json"))
    receipt = {k: v for k, v in result.items() if k != "storage_requests_used"}
    if (reviewed.get("schema") != "sufficiency-pending-permission-renewal-review-v1"
            or reviewed.get("stage") != renewal.STAGE
            or reviewed.get("implementation_sha256") != renewal.implementation_hash()
            or reviewed.get("numeric_verifier_sha256") != previous.implementation_hash()
            or reviewed.get("execution_approved") is not True
            or set(reviewed.get("checks", {})) != set(renewal.CHECKS)
            or any(v is not True for v in reviewed["checks"].values())
            or result.get("schema") != "sufficiency-pending-permission-renewal-v1"
            or result.get("stage") != renewal.STAGE or result.get("review_sha256") != digest(reviewed)
            or receipt != read_json(directory / "local-result.json")
            or result.get("model_calls") != 0 or result.get("pending_retained") is not True
            or result.get("study_response_accepted") is not False
            or result.get("authorizes_continuation") is not False
            or result.get("local_approvals_installed") is not False
            or type(result.get("storage_requests_used")) is not int
            or not 0 <= result["storage_requests_used"] <= 100
            or not isinstance(result.get("new_epoch"), str) or not result["new_epoch"]
            or status.get("status") != "succeeded" or status.get("stage") != renewal.STAGE
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or read_json(directory / "worker.started") != {"job_id": status["job_id"]}
            or read_json(directory / "renewal.started") != {"review_sha256": digest(reviewed)}
            or read_json(directory / "authentication.json").get("authenticated") is not True
            or read_json(directory / "installation.json") != {
                "review_sha256": digest(reviewed), "local_approvals_installed": True, "cloud_access": False}
            or submission.get("status") != "submitted" or submission.get("stage") != renewal.STAGE
            or submission.get("job_id") != status["job_id"]
            or submission.get("permission_renewal_approved") is not True
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or submission.get("permission_renewal_review") != {
                "review_path": str(path), "review_sha256": file_hash(path),
                "implementation_sha256": renewal.implementation_hash()}
            or (directory / "failure.json").exists()):
        raise ControlError("Confirmed installed renewal and unchanged historical helpers are required.")
    auth_path, storage_path = root / "authorization.json", renewal.CONTROL / "cloud-approval.json"
    old_auth = read_json(directory / "previous-authorization.json")
    old_storage = read_json(directory / "previous-cloud-approval.json")
    auth, storage = read_json(auth_path), read_json(storage_path)
    for target, name, key in ((auth_path, "authorization", "authorization"),
                              (storage_path, "cloud-approval", "storage_review")):
        backup, candidate = directory / f"previous-{name}.json", directory / f"new-{name}.json"
        if (file_hash(backup) != reviewed["evidence_files"].get(str(target))
                or digest(read_json(backup)) != result[f"previous_{key}_sha256"]
                or digest(read_json(candidate)) != result[f"new_{key}_sha256"]
                or target.read_bytes() != candidate.read_bytes()):
            raise ControlError("Installed permission or exact historical backup changed.")
        files[str(target)] = file_hash(target)
    replacements = {str(auth_path): directory / "previous-authorization.json",
                    str(storage_path): directory / "previous-cloud-approval.json"}
    for name, expected_hash in reviewed["evidence_files"].items():
        saved = replacements.get(name, Path(name))
        if file_hash(saved) != expected_hash:
            raise ControlError("Renewal-bound historical evidence changed.")
        files[str(saved)] = expected_hash
    if renewal.candidates((config, binding, old_auth, old_storage), reviewed) != (auth, storage):
        raise ControlError("Renewal changed more than the approved permission fields.")
    renewal.validate_storage(storage, binding, root)
    if auth["approval"]["scope"] != "pilot":
        raise ControlError("Resolution must not expand the pilot allocation.")
    original_path = external_path(reviewed["diagnostic_review_path"])
    original = read_json(original_path)
    value = read_json(root / "jobs" / diagnostic.STAGE / "diagnostic.json")
    cloud_value = {k: v for k, v in value.items() if k != "storage_requests_used"}
    if (digest(value) != reviewed["diagnostic_sha256"] or digest(value) != result["diagnostic_sha256"]
            or original["implementation_sha256"] != diagnostic.implementation_hash()
            or original["inspection_helpers"] != diagnostic.inspection.helper_hashes()
            or original["previous_diagnostic_sha256"] != diagnostic.previous.implementation_hash()
            or value["captured"] != reviewed["captured"] or value["captured"] != result["captured"]
            or value["captured"]["review_sha256"] != digest(original)
            or value["captured"]["run"] != renewal.study_id(root)
            or value["scorable_response"] is not True or value["model_requests"] != 1
            or cloud_value != read_json(root / "jobs" / diagnostic.STAGE / "local-diagnostic.json")):
        raise ControlError("Only the exact renewal-bound recorded diagnostic can be accepted.")
    previous.verify_numeric(value, config["model"])
    inspected = root / "jobs" / diagnostic.inspection.INSPECT
    for name, expected_hash in original["inspection_files"].items():
        item = inspected / name
        if file_hash(item) != expected_hash:
            raise ControlError("Historical inspection changed.")
        files[str(item)] = expected_hash
    files[str(path)] = file_hash(path)
    return {
        "config": config, "binding": binding, "authorization": auth, "storage": storage,
        "old_authorization": old_auth, "old_storage": old_storage, "renewal_review": reviewed,
        "renewal_receipt": receipt, "original": original, "diagnostic": cloud_value,
        "inspection": read_json(inspected / "result.json"), "files": files,
    }


def template(root, path):
    data = inputs(root, path)
    return {
        "schema": "sufficiency-renewed-pilot-resolution-review-v1", "stage": STAGE,
        "renewal_review_path": str(path), "evidence_files": data["files"],
        "implementation_sha256": implementation_hash(),
        "renewal_helper_sha256": renewal.implementation_hash(),
        "numeric_verifier_sha256": previous.implementation_hash(),
        "captured": data["diagnostic"]["captured"],
        "diagnostic_sha256": digest(data["diagnostic"]),
        "accounting": previous.accounting(data["original"], data["diagnostic"], data["authorization"]["approval"]),
        "remaining_full_scope": data["original"]["capacity_proposal"]["remaining_baseline"],
        "policy": POLICY, "storage_request_limit": 100, "storage_sessions": 1, "token_acquisitions": 2,
        "model_calls": 0, "remaining_credit_usd": "0", "expires_at": "", "execution_approved": False,
        "checks": {k: False for k in CHECKS},
    }


def validate_review(root, review):
    path = external_path(review["renewal_review_path"])
    expected = template(root, path)
    editable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected) or any(review[k] != v for k, v in expected.items() if k not in editable)
            or review["execution_approved"] is not True or set(review["checks"]) != set(CHECKS)
            or any(v is not True for v in review["checks"].values())):
        raise ControlError("Fresh explicit recorded-response acceptance permission is required.")
    unexpired(review["expires_at"])
    data = inputs(root, path)
    expires = datetime.fromisoformat(review["expires_at"].replace("Z", "+00:00"))
    for deadline in (data["authorization"]["approval"]["expires_at"], data["storage"]["expires_at"],
                     data["storage"]["storage"]["retention_until"]):
        if expires > datetime.fromisoformat(deadline.replace("Z", "+00:00")):
            raise ControlError("Resolution cannot outlive renewed access or retention.")
    if money(review["remaining_credit_usd"]) <= money(data["config"]["credit_reserve_usd"]):
        raise ControlError("Current credit is required.")
    return data


def queued_review(root, path):
    validate_review(root, read_json(path))
    return {"review_path": str(path), "review_sha256": file_hash(path),
            "implementation_sha256": implementation_hash()}


def rows_at(ledger, data):
    captured = data["diagnostic"]["captured"]
    run, name = captured["run"], captured["operation"]
    keys = {
        "allocation": "run:" + run,
        "permission_renewal": "sufficiency-permission-renewal:" + digest(data["renewal_review"]),
        "storage_renewal": "sufficiency-storage-renewal:" + digest(data["storage"]),
        "operation": ledger._key(run, name),
    }
    for key, prefix, number in (
        ("attempt1", "attempt", 1), ("attempt2", "attempt", 2), ("receipt1", "receipt", 1),
        ("receipt2", "receipt", 2), ("grant", "sufficiency-validation-grant", 2),
        ("diagnostic", "sufficiency-validation-diagnostic", 2),
        ("unresolved", "sufficiency-validation-unresolved", 1),
        ("resolution", "sufficiency-validation-resolution", 2),
    ):
        keys[key] = ledger._key(run, name + ":" + str(number), prefix)
    return keys, {k: ledger.store.get(v) for k, v in keys.items()}


def validate_rows(ledger, state, rows, data, review, reserved_session):
    values = {k: v[0] for k, v in rows.items()}
    original, value = data["original"], data["diagnostic"]
    captured, note = value["captured"], values["unresolved"]
    allocation, operation = values["allocation"], values["operation"]
    snapshot = data["inspection"]["entities"]
    if (values["permission_renewal"] != {
            "review": data["renewal_review"], "result": data["renewal_receipt"],
            "previous_authorization": data["old_authorization"], "previous_storage_review": data["old_storage"]}
            or values["storage_renewal"] != {
                "storage_renewed": True, "review_sha256": digest(data["storage"]),
                "previous_storage_sha256": digest(data["old_storage"]["storage"]),
                "storage_sha256": digest(data["storage"]["storage"])}
            or allocation is None or allocation.get("scope") != "pilot"
            or allocation.get("approval") != data["authorization"]["approval"]
            or allocation.get("authorization") != data["authorization"]
            or values["grant"] != {"captured": captured, "review": original}
            or values["diagnostic"] != value
            or any(values[k] is not None for k in ("receipt1", "receipt2", "resolution"))
            or not isinstance(note, dict)
            or note != {
                "outcome": "UNRESOLVED", "response_status": "unscorable",
                "operation_before": note.get("operation_before"), "attempt_sha256": digest(values["attempt1"]),
                "inspection_sha256": original["inspection_files"]["result.json"],
                "review_sha256": digest(original), "allowance_usd": original["original_attempt_allowance_usd"],
                "reported_usage_usd": original["original_reported_usage_usd"]}
            or snapshot["attempt_1"] != {"sha256": digest(values["attempt1"]), "etag_sha256": digest(rows["attempt1"][1])}
            or digest(note["operation_before"]) != snapshot["operation_1"]["sha256"]
            or operation != {**note["operation_before"], "attempts": 2, "epoch": captured["epoch"]}
            or values["attempt2"] != {"status": "dispatched", "epoch": captured["epoch"],
                                       "request_sha256": captured["request_sha256"]}
            or state["pending"] != [captured["run"], captured["operation"]]
            or state["breached"] or state["deployment"]):
        raise ControlError("Renewal, pending diagnostic, original attempt or receipt state conflicts.")
    config, approval = data["config"], data["authorization"]["approval"]
    reserve = money(state["storage"]["reserve_usd"])
    bounds = estimate(read_json(ledger.root / "prepared.json"), config, approval)
    full = money(state["total"]) - money(allocation["reserved"]) + money(bounds["full"])
    credit = min(ledger.remaining_credit, money(approval["remaining_credit_usd"]))
    remaining = {"requests": state["storage"]["max_requests"] - state["io_reserved"],
                 "sessions": state["storage"]["max_sessions"] - state["sessions"]}
    tail = {"requests": 0 if reserved_session else 100, "sessions": 0 if reserved_session else 1}
    if (money(operation["reserved"]) != money(original["operation_reservation_retained_usd"])
            or not money(operation["reserved"]) <= money(allocation["used"]) <= money(allocation["reserved"])
            or money(allocation["reserved"]) != money(bounds["pilot"]) - reserve
            or money(state["total"]) + reserve != money(data["inspection"]["cumulative_reserved_usd"])
            or money(state["total"]) + reserve > money(config["total_limit_usd"])
            or money(state["pilot_total"]) + reserve > money(config["pilot_limit_usd"])
            or full != money(data["renewal_receipt"]["projected_full_bound_usd"])
            or full > money(config["total_limit_usd"]) or full + money(config["credit_reserve_usd"]) > credit
            or any(remaining[k] < review["remaining_full_scope"][k] + tail[k] for k in tail)):
        raise ControlError("Retained money, current credit or full remaining capacity prevents resolution.")
    return {"projected_full_bound_usd": str(full), "remaining_capacity": remaining,
            "remaining_full_scope": review["remaining_full_scope"], "authorizes_continuation": False}


def resolve(ledger, data, review, snapshot):
    unexpired(review["expires_at"])
    ledger.renew()
    state, etag = ledger._root()
    keys, rows = rows_at(ledger, data)
    if state["epoch"] != ledger.owner or rows != snapshot:
        raise ControlError("Resolution snapshot changed or ownership was lost.")
    capacity = validate_rows(ledger, state, rows, data, review, True)
    ledger.store.budget.require_tail(20)
    value, captured = data["diagnostic"], data["diagnostic"]["captured"]
    costs = previous.accounting(data["original"], value, data["authorization"]["approval"])
    result = {**value["valid_response"], "attempts": 2, "unresolved_attempts": [1], "actual_complete": False,
              "replacement_policy": POLICY, "resolution_review_sha256": digest(review)}
    annotation = {
        "operation": captured["operation"], "accepted_attempt": 2, "unresolved_attempts": [1],
        "original_outcome": "UNRESOLVED", "original_numeric_values_recovered": False,
        "policy": POLICY, "diagnostic_sha256": digest(value), "resolution_review_sha256": digest(review),
        "accounting": costs,
        "limitation": "A further invalid-logprob pilot response was replaced by its single recorded diagnostic; "
                      "no row was omitted. The original numeric value remains unavailable and its full "
                      "reservation is retained. The diagnostic did not reproduce the failure.",
    }
    output = {
        "schema": "sufficiency-renewed-pilot-resolution-v1", "stage": STAGE, "captured": captured,
        "review_sha256": digest(review), "renewal_review_sha256": digest(data["renewal_review"]),
        "diagnostic_sha256": digest(value), "accounting": costs, "resolved": True, "breached": False,
        "pending_retained": False, "study_response_accepted": True, "original_outcome": "UNRESOLVED",
        "model_calls": 0, "authorizes_continuation": False, "resolution_epoch": ledger.owner,
        "report_annotation": annotation, "full_scope_check": capacity,
    }
    changes = [
        (keys["resolution"], {"review": review, "value": output}, None),
        (keys["operation"], {**rows["operation"][0], "status": "succeeded", "result": result,
                            "actual_usd": costs["known_diagnostic_actual_usd"],
                            "unresolved_attempt_bound_usd": costs["unresolved_attempt_bound_usd"],
                            "accounted_bound_usd": costs["accounted_bound_usd"], "actual_complete": False},
         rows["operation"][1]),
        (keys["attempt2"], {**rows["attempt2"][0], "status": "succeeded", "result_sha256": digest(result)},
         rows["attempt2"][1]),
    ]
    for number in (1, 2):
        changes.append((keys[f"receipt{number}"], {
            "schema": "sufficiency-validation-receipt-fence-v1", "request_sha256": None,
            "blocked_request_sha256": captured["request_sha256"], "attempt": number,
            "resolution_review_sha256": digest(review),
        }, None))
    state["pending"] = None
    ledger._write(state, etag, changes)
    return output


def execute(root, review, directory):
    data = validate_review(root, review)
    storage = data["storage"]
    with closing(InspectionStore(data["binding"], diagnostic.inspection.InspectionBudget(100))) as store:
        store.authenticate()
        exclusive_json(directory / "authentication.json",
                       {"authenticated": True, "token_acquisitions": 2, "process_timeout_seconds": 60})
        store.verify_account()
        ledger = SufficiencyLedger(store, data["binding"], storage["storage"],
                                  remaining_credit=min(money(storage["remaining_credit_usd"]),
                                                       money(review["remaining_credit_usd"])),
                                  access_expires=review["expires_at"])
        ledger.bind(root, data["config"])
        ledger.root = root
        snapshot = {}

        def envelope():
            state, _ = ledger._root()
            if state["epoch"] != data["renewal_receipt"]["new_epoch"]:
                raise ControlError("Authority changed after the confirmed renewal.")
            _, rows = rows_at(ledger, data)
            validate_rows(ledger, state, rows, data, review, False)
            snapshot.update(rows)
            return 100

        with ledger.session(requests=envelope):
            validate_review(root, review)
            result = resolve(ledger, data, review, snapshot)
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
    diagnostic_value = read_json(root / "jobs" / diagnostic.STAGE / "local-diagnostic.json")
    annotation = value["report_annotation"]
    if (value.get("schema") != "sufficiency-renewed-pilot-resolution-v1" or value.get("stage") != STAGE
            or {k: v for k, v in value.items() if k != "storage_requests_used"} != local
            or value.get("resolved") is not True or value.get("study_response_accepted") is not True
            or value.get("model_calls") != 0 or value.get("pending_retained") is not False
            or value.get("authorizes_continuation") is not False
            or read_json(directory / "worker-status.json").get("status") != "succeeded"
            or (directory / "failure.json").exists()
            or value["diagnostic_sha256"] != digest(diagnostic_value)
            or value["captured"] != diagnostic_value["captured"]
            or annotation["diagnostic_sha256"] != value["diagnostic_sha256"]
            or annotation["accounting"] != value["accounting"]
            or annotation["resolution_review_sha256"] != value["review_sha256"]
            or annotation["operation"] != value["captured"]["operation"] or annotation["policy"] != POLICY):
        raise ControlError("Confirmed exact pilot resolution evidence is required for reporting.")
    path = root / "llm_report.json"
    report = read_json(path)
    if report.get("pilot_retry_replacements", [annotation]) != [annotation]:
        raise ControlError("Report contains conflicting pilot replacement evidence.")
    report["pilot_retry_replacements"] = [annotation]
    if annotation["limitation"] not in report["limitations"]:
        report["limitations"].append(annotation["limitation"])
    write_json(path, report)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "resolve"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--renewal-review", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-pilot-resolution", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.renewal_review or not args.output or args.review or args.execute_approved_pilot_resolution:
            parser.error("Template requires only renewal review and output.")
        output = external_path(args.output)
        if output == root or root in output.parents:
            parser.error("Keep private reviews outside the preserved run.")
        exclusive_json(output, template(root, external_path(args.renewal_review)))
        print('{"cloud_access":false,"checks_default_false":true}')
        return
    if not args.review or not args.execute_approved_pilot_resolution or args.output or args.renewal_review:
        parser.error("Resolution requires its separate review and explicit consent.")
    review = read_json(external_path(args.review))
    validate_review(root, review)
    directory = root / "jobs" / STAGE
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "resolution.started", {"review_sha256": digest(review)})
    try:
        execute(root, review, directory)
    except Exception as error:
        exclusive_json(directory / "failure.json",
                       {"error_type": type(error).__name__, "cloud_access_may_have_occurred": True})
        raise
    print('{"resolved":true,"model_calls":0,"authorizes_continuation":false}')


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("PILOT RESOLUTION STOPPED; preserve evidence and do not replay.", file=sys.stderr)
        raise SystemExit(1) from None

"""Fresh, Storage-only permission renewal while an exact diagnostic stays pending."""

import argparse
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time
import uuid

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "diagnose-openai-sufficiency-pilot-retry"))
import pilot_diagnostic as diagnostic
sys.path.insert(0, str(TASK.parent / "resolve-openai-sufficiency-validation"))
import validation_resolution
from cloud_control import ControlError, ROOT, binding_at, unexpired
from cost_control import CONTROL, estimate, money
from inspection_auth import InspectionStore
from ledger import SufficiencyLedger
from protocol import digest, external_path, file_hash, read_json, study_id
from renew_storage import validate as validate_storage
from sufficiency import check_approval, frozen_study

STAGE = "renew-expired-permissions"
CHECKS = (
    "workers_stopped_and_authority_unchanged", "expired_retention_and_new_deadline_reviewed",
    "current_credit_coverage_and_spending_protection_verified", "unchanged_model_and_storage_rates_verified",
    "capacity_and_transfer_allowances_cover_extended_retention", "exact_capacity_increase_approved",
    "same_pilot_scope_no_new_allocation", "pending_diagnostic_and_all_reservations_retained",
    "one_storage_only_job_no_retry_or_continuation",
)
exclusive_json = diagnostic.exclusive_json


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def historical(root, path):
    """Validate expired files as evidence, never as permission for a network operation."""
    config, binding = frozen_study(root), binding_at()
    original = read_json(path)
    inspect_path = external_path(original["inspection_review_path"])
    inspected = read_json(inspect_path)
    batch_path = external_path(inspected["historical_review_path"])
    batch = read_json(batch_path)
    auth_path, storage_path = root / "authorization.json", CONTROL / "cloud-approval.json"
    authorization, storage = read_json(auth_path), read_json(storage_path)
    if (original.get("schema") != "sufficiency-pilot-retry-diagnostic-review-v1"
            or original.get("stage") != diagnostic.STAGE
            or original.get("implementation_sha256") != diagnostic.implementation_hash()
            or original.get("inspection_helpers") != diagnostic.inspection.helper_hashes()
            or original.get("previous_diagnostic_sha256") != diagnostic.previous.implementation_hash()
            or original.get("execution_approved") is not True
            or set(original.get("checks", {})) != set(diagnostic.CHECKS)
            or any(v is not True for v in original["checks"].values())
            or file_hash(inspect_path) != original["inspection_review_sha256"]
            or file_hash(batch_path) != inspected["historical_review_sha256"]
            or original["context"] != inspected["context"]
            or batch.get("run") != study_id(root)
            or original["context"]["run"] != study_id(root)
            or batch.get("model_review_path") != str(auth_path)
            or file_hash(auth_path) != batch.get("model_review_sha256")
            or authorization.get("prepared_sha256") != file_hash(root / "prepared.json")
            or batch.get("prepared_sha256") != authorization["prepared_sha256"]
            or batch.get("study_sha256") != digest(read_json(root / "study.json"))
            or original["context"]["study_sha256"] != batch["study_sha256"]
            or authorization["approval"].get("study_sha256") != batch["study_sha256"]
            or original["context"]["prepared_sha256"] != authorization["prepared_sha256"]
            or authorization["approval"].get("scope") != "pilot"
            or original.get("storage_review_sha256") != digest(storage)
            or storage.get("authority_sha256") != digest(binding)):
        raise ControlError("Expired evidence, current files or frozen source differs.")
    inspection_directory = root / "jobs" / diagnostic.inspection.INSPECT
    if original["inspection_files"] != {
        name: file_hash(inspection_directory / name) for name in original["inspection_files"]
    }:
        raise ControlError("Confirmed inspection evidence changed.")
    directory = root / "jobs" / diagnostic.STAGE
    names = ("diagnostic.json", "local-diagnostic.json", "numeric-response.json", "response-summary.json",
             "authentication.json", "worker-status.json", "worker.started", "diagnostic.started",
             "submission.json", "submit.sbatch")
    paths = {name: directory / name for name in names}
    value, status, submission = (read_json(paths[name]) for name in (
        "diagnostic.json", "worker-status.json", "submission.json",
    ))
    captured = value["captured"]
    expected = {
        "run": original["context"]["run"], "operation": original["context"]["operations"][1],
        "attempt": 2, "epoch": captured["epoch"],
        "request_sha256": original["context"]["request_sha256"][original["context"]["operations"][1]],
        "review_sha256": digest(original),
    }
    if (value.get("schema") != "sufficiency-pilot-retry-diagnostic-v1"
            or value.get("stage") != diagnostic.STAGE or captured != expected
            or not isinstance(captured["epoch"], str) or not captured["epoch"]
            or value.get("model_requests") != 1 or value.get("original_outcome") != "UNRESOLVED"
            or value.get("reason") != "valid_diagnostic_response" or value.get("phase") != "scoring"
            or value.get("http_status") is not None
            or any(value.get(k) is not v for k, v in {
                "scorable_response": True, "diagnostic_only": True, "pending_retained": True,
                "study_response_accepted": False, "authorizes_continuation": False,
                "original_numeric_values_recovered": False, "capacity_expanded": False,
            }.items())
            or type(value.get("storage_requests_used")) is not int or not 0 <= value["storage_requests_used"] <= 100
            or status.get("status") != "succeeded" or status.get("stage") != diagnostic.STAGE
            or status.get("scorable_response") is not True or status.get("model_requests") != 1
            or status.get("pending_retained") is not True or status.get("study_response_accepted") is not False
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or read_json(paths["worker.started"]) != {"job_id": status["job_id"]}
            or read_json(paths["diagnostic.started"]) != {"review_sha256": digest(original)}
            or read_json(paths["authentication.json"]).get("authenticated") is not True
            or submission.get("status") != "submitted" or submission.get("job_id") != status["job_id"]
            or submission.get("stage") != diagnostic.STAGE or submission.get("pilot_sample_approved") is not True
            or submission.get("script_sha256") != file_hash(paths["submit.sbatch"])
            or submission.get("pilot_sample_review") != {
                "review_path": str(path), "review_sha256": file_hash(path),
                "implementation_sha256": diagnostic.implementation_hash(),
            }
            or (directory / "failure.json").exists()):
        raise ControlError("Exact successful pending diagnostic is required.")
    cloud = {k: v for k, v in value.items() if k != "storage_requests_used"}
    if (read_json(paths["local-diagnostic.json"]) != cloud
            or read_json(paths["numeric-response.json"]) != {"captured": captured, "response": value["numeric_evidence"]}
            or read_json(paths["response-summary.json"]) != {"captured": captured, "summary": value["response_summary"]}):
        raise ControlError("Recorded diagnostic files disagree.")
    validation_resolution.verify_numeric(value, config["model"])
    return config, binding, authorization, storage, original, value, {
        **{str(p): file_hash(p) for p in paths.values()},
        str(path): file_hash(path), str(inspect_path): file_hash(inspect_path), str(batch_path): file_hash(batch_path),
        str(auth_path): file_hash(auth_path), str(storage_path): file_hash(storage_path),
    }


def template(root, path, deadline):
    data = historical(root, path)
    config, _, authorization, storage, original, value, files = data
    unexpired(deadline)
    requested = datetime.fromisoformat(deadline.replace("Z", "+00:00"))
    for previous in (authorization["approval"]["expires_at"], storage["expires_at"], storage["storage"]["retention_until"]):
        if requested <= datetime.fromisoformat(previous.replace("Z", "+00:00")):
            raise ControlError("Renewal deadline must extend the old permission and retention dates.")
    proposal = original["capacity_proposal"]
    if (value["capacity_proposal"] != proposal or proposal["capacity_execution_approved"] is not False
            or proposal["unchanged_storage_reserve_usd"] != storage["storage"]["reserve_usd"]
            or proposal["unchanged_total_cap_usd"] != config["total_limit_usd"]):
        raise ControlError("Reviewed capacity proposal differs.")
    return {
        "schema": "sufficiency-pending-permission-renewal-review-v1", "stage": STAGE,
        "diagnostic_review_path": str(path), "diagnostic_sha256": digest(value),
        "captured": value["captured"], "evidence_files": files,
        "implementation_sha256": implementation_hash(),
        "numeric_verifier_sha256": validation_resolution.implementation_hash(),
        "requested_expires_at": deadline, "expires_at": "", "remaining_credit_usd": "0",
        "max_requests": proposal["proposed_max_requests"], "max_sessions": proposal["proposed_max_sessions"],
        "storage_reserve_usd": storage["storage"]["reserve_usd"], "total_cap_usd": config["total_limit_usd"],
        "storage_request_limit": 100, "storage_sessions": 1, "token_acquisitions": 2, "model_calls": 0,
        "execution_approved": False, "checks": {k: False for k in CHECKS},
    }


def candidates(data, review):
    _, binding, old_auth, old_storage = data[:4]
    new_model = {**old_auth["approval"], "expires_at": review["requested_expires_at"],
                 "remaining_credit_usd": review["remaining_credit_usd"]}
    auth = {**old_auth, "approval": new_model}
    storage = {
        **old_storage, "previous_storage_sha256": digest(old_storage["storage"]),
        "expires_at": review["requested_expires_at"], "remaining_credit_usd": review["remaining_credit_usd"],
        "storage": {**old_storage["storage"], "max_requests": review["max_requests"],
                    "max_sessions": review["max_sessions"], "retention_until": review["requested_expires_at"]},
    }
    check_approval(new_model, new_model["study_sha256"], data[0])
    if new_model["authority_sha256"] != digest(binding):
        raise ControlError("Renewed model authority differs.")
    return auth, storage


def validate_review(root, review):
    path = external_path(review["diagnostic_review_path"])
    expected = template(root, path, review["requested_expires_at"])
    editable = {"expires_at", "remaining_credit_usd", "execution_approved", "checks"}
    if (set(review) != set(expected) or any(review[k] != v for k, v in expected.items() if k not in editable)
            or review["execution_approved"] is not True or set(review["checks"]) != set(CHECKS)
            or any(v is not True for v in review["checks"].values())):
        raise ControlError("Fresh explicit pending-preserving renewal permission is required.")
    unexpired(review["expires_at"])
    if datetime.fromisoformat(review["expires_at"].replace("Z", "+00:00")) > datetime.fromisoformat(
        review["requested_expires_at"].replace("Z", "+00:00")
    ):
        raise ControlError("Execution permission cannot outlive renewed access.")
    data = historical(root, path)
    auth, storage = candidates(data, review)
    validate_storage(storage, data[1], root)
    return data, auth, storage


def queued_review(root, path):
    validate_review(root, read_json(path))
    return {"review_path": str(path), "review_sha256": file_hash(path),
            "implementation_sha256": implementation_hash()}


def exclusive_bytes(path, content):
    with path.open("xb") as stream:
        os.chmod(path, 0o600)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def execute(root, review, directory):
    data, new_auth, new_storage = validate_review(root, review)
    config, binding, old_auth, old_storage, original, diagnostic_value, _ = data
    for name, source in (("previous-authorization.json", root / "authorization.json"),
                         ("previous-cloud-approval.json", CONTROL / "cloud-approval.json")):
        exclusive_bytes(directory / name, source.read_bytes())
    exclusive_json(directory / "new-authorization.json", new_auth)
    exclusive_json(directory / "new-cloud-approval.json", new_storage)
    with closing(InspectionStore(binding, diagnostic.inspection.InspectionBudget(100))) as store:
        store.authenticate()
        exclusive_json(directory / "authentication.json",
                       {"authenticated": True, "token_acquisitions": 2, "process_timeout_seconds": 60})
        store.verify_account()
        lease = store.acquire()
        started = time.monotonic()
        try:
            ledger = SufficiencyLedger(store, binding, old_storage["storage"],
                                      remaining_credit=review["remaining_credit_usd"],
                                      access_expires=review["expires_at"])
            ledger.bind(root, config)
            # No expired permission is used by Ledger.session/renew/guard_remote.
            # This fresh review authorizes only the bounded atomic transaction below.
            state, etag = ledger._root()
            captured = diagnostic_value["captured"]
            run, name = captured["run"], captured["operation"]
            keys = {
                "allocation": "run:" + run, "operation": ledger._key(run, name),
                "attempt1": ledger._key(run, name + ":1", "attempt"),
                "attempt2": ledger._key(run, name + ":2", "attempt"),
                "grant": ledger._key(run, name + ":2", "sufficiency-validation-grant"),
                "diagnostic": ledger._key(run, name + ":2", "sufficiency-validation-diagnostic"),
                "unresolved": ledger._key(run, name + ":1", "sufficiency-validation-unresolved"),
                "receipt1": ledger._key(run, name + ":1", "receipt"),
                "receipt2": ledger._key(run, name + ":2", "receipt"),
                "renewal": "sufficiency-storage-renewal:" + digest(old_storage),
            }
            rows = {k: store.get(v) for k, v in keys.items()}
            values = {k: v[0] for k, v in rows.items()}
            allocation, operation = values["allocation"], values["operation"]
            cloud_diagnostic = {k: v for k, v in diagnostic_value.items() if k != "storage_requests_used"}
            if (state["epoch"] != captured["epoch"] or state["pending"] != [run, name]
                    or state["breached"] or state["deployment"]
                    or allocation is None or allocation.get("scope") != "pilot"
                    or allocation.get("approval") != old_auth["approval"]
                    or allocation.get("authorization") != old_auth
                    or operation is None or operation.get("status") != "dispatched"
                    or operation.get("attempts") != 2 or operation.get("epoch") != captured["epoch"]
                    or operation.get("request_sha256") != captured["request_sha256"]
                    or operation.get("result") is not None or operation.get("actual_usd") is not None
                    or money(operation["reserved"]) != money(original["operation_reservation_retained_usd"])
                    or values["grant"] != {"captured": captured, "review": original}
                    or values["diagnostic"] != cloud_diagnostic
                    or values["attempt2"] != {"status": "dispatched", "epoch": captured["epoch"],
                                               "request_sha256": captured["request_sha256"]}
                    or values["unresolved"] is None
                    or values["unresolved"].get("review_sha256") != digest(original)
                    or values["unresolved"].get("attempt_sha256") != digest(values["attempt1"])
                    or values["receipt1"] is not None or values["receipt2"] is not None
                    or values["renewal"] != {
                        "storage_renewed": True, "review_sha256": digest(old_storage),
                        "previous_storage_sha256": old_storage["previous_storage_sha256"],
                        "storage_sha256": digest(old_storage["storage"]),
                    }):
                raise ControlError("Authority differs from the exact retained diagnostic; do not renew.")
            future = estimate(read_json(root / "prepared.json"), config, new_auth["approval"])
            reserve = money(new_storage["storage"]["reserve_usd"])
            full = money(state["total"]) - money(allocation["reserved"]) + money(future["full"])
            baseline = original["capacity_proposal"]["remaining_baseline"]
            remaining_requests = new_storage["storage"]["max_requests"] - state["io_reserved"] - 100
            remaining_sessions = new_storage["storage"]["max_sessions"] - state["sessions"] - 1
            if (money(allocation["reserved"]) != money(future["pilot"]) - reserve
                    or money(state["total"]) + reserve > money(config["total_limit_usd"])
                    or money(state["pilot_total"]) + reserve > money(config["pilot_limit_usd"])
                    or full > money(config["total_limit_usd"])
                    or full + money(config["credit_reserve_usd"]) > money(review["remaining_credit_usd"])
                    or remaining_requests < baseline["requests"] + 100
                    or remaining_sessions < baseline["sessions"] + 1):
                raise ControlError("Renewal cannot cover unchanged full scope plus one possible resolution.")
            validate_review(root, review)
            if any(store.get(key) != rows[kind] for kind, key in keys.items()) or ledger._root() != (state, etag):
                raise ControlError("Authority changed during renewal review.")
            store.budget.require_tail(10)
            store.renew(lease)
            if time.monotonic() - started >= 40:
                raise ControlError("Renewal exceeded its bounded lease-safe deadline.")
            unexpired(review["expires_at"])
            new_state = {**state, "storage": new_storage["storage"], "epoch": uuid.uuid4().hex,
                         "sessions": state["sessions"] + 1, "io_reserved": state["io_reserved"] + 100}
            new_allocation = {**allocation, "approval": new_auth["approval"], "authorization": new_auth}
            receipt = {
                "schema": "sufficiency-pending-permission-renewal-v1", "stage": STAGE,
                "review_sha256": digest(review), "model_calls": 0, "pending_retained": True,
                "study_response_accepted": False, "authorizes_continuation": False,
                "diagnostic_sha256": digest(diagnostic_value), "captured": captured,
                "new_authorization_sha256": digest(new_auth), "new_storage_review_sha256": digest(new_storage),
                "previous_authorization_sha256": digest(old_auth), "previous_storage_review_sha256": digest(old_storage),
                "new_epoch": new_state["epoch"], "remaining_requests": remaining_requests,
                "remaining_sessions": remaining_sessions, "projected_full_bound_usd": str(full),
                "local_approvals_installed": False,
            }
            store.transaction([
                (ROOT, new_state, etag), (keys["allocation"], new_allocation, rows["allocation"][1]),
                ("sufficiency-permission-renewal:" + digest(review),
                 {"review": review, "result": receipt, "previous_authorization": old_auth,
                  "previous_storage_review": old_storage}, None),
                ("sufficiency-storage-renewal:" + digest(new_storage), {
                    "storage_renewed": True, "review_sha256": digest(new_storage),
                    "previous_storage_sha256": digest(old_storage["storage"]),
                    "storage_sha256": digest(new_storage["storage"]),
                }, None),
            ])
            exclusive_json(directory / "local-result.json", receipt)
        finally:
            store.release(lease)
    receipt["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", receipt)
    return receipt


def install(root, review_path):
    """Local-only, restartable installation of the two confirmed candidate files."""
    directory = root / "jobs" / STAGE
    review, result = read_json(review_path), read_json(directory / "result.json")
    if (result.get("schema") != "sufficiency-pending-permission-renewal-v1"
            or result.get("review_sha256") != digest(review)
            or {k: v for k, v in result.items() if k != "storage_requests_used"} != read_json(directory / "local-result.json")
            or read_json(directory / "worker-status.json").get("status") != "succeeded"
            or result.get("model_calls") != 0 or result.get("pending_retained") is not True
            or result.get("authorizes_continuation") is not False or (directory / "failure.json").exists()):
        raise ControlError("Confirmed successful renewal is required; never install after uncertainty.")
    unexpired(review["expires_at"])
    for target, name, key in (
        (CONTROL / "cloud-approval.json", "cloud-approval", "storage_review"),
        (root / "authorization.json", "authorization", "authorization"),
    ):
        previous, candidate = directory / f"previous-{name}.json", directory / f"new-{name}.json"
        if (digest(read_json(previous)) != result[f"previous_{key}_sha256"]
                or digest(read_json(candidate)) != result[f"new_{key}_sha256"]
                or file_hash(previous) != review["evidence_files"][str(target)]
                or target.is_symlink()):
            raise ControlError("Saved approval, backup or candidate changed.")
        current = target.read_bytes()
        if current == candidate.read_bytes():
            continue
        if current != previous.read_bytes():
            raise ControlError("Local approval changed; do not overwrite it.")
        temporary = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
        exclusive_bytes(temporary, candidate.read_bytes())
        try:
            if target.read_bytes() != current:
                raise ControlError("Local approval changed during installation.")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        if file_hash(target) != file_hash(candidate):
            raise ControlError("Local installation could not be verified.")
    marker = directory / "installation.json"
    value = {"review_sha256": digest(review), "local_approvals_installed": True, "cloud_access": False}
    if marker.exists():
        if read_json(marker) != value:
            raise ControlError("Installation marker differs.")
    else:
        exclusive_json(marker, value)
    return value


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "execute", "install"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--diagnostic-review", type=Path)
    parser.add_argument("--deadline")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-permission-renewal", action="store_true")
    parser.add_argument("--install-approved-renewal", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if (not args.diagnostic_review or not args.deadline or not args.output or args.review
                or args.execute_approved_permission_renewal or args.install_approved_renewal):
            parser.error("Template requires only diagnostic review, deadline and output.")
        output = external_path(args.output)
        if output == root or root in output.parents:
            parser.error("Keep private reviews outside the run.")
        exclusive_json(output, template(root, external_path(args.diagnostic_review), args.deadline))
        print('{"cloud_access":false,"checks_default_false":true}')
        return
    if args.output or args.diagnostic_review or args.deadline or not args.review:
        parser.error("Execution/installation requires its separate review only.")
    path = external_path(args.review)
    if args.command == "install":
        if not args.install_approved_renewal or args.execute_approved_permission_renewal:
            parser.error("Local installation requires separate consent.")
        print(json.dumps(install(root, path)))
        return
    if not args.execute_approved_permission_renewal or args.install_approved_renewal:
        parser.error("Renewal requires separate explicit Storage-only consent.")
    review = read_json(path)
    validate_review(root, review)
    directory = root / "jobs" / STAGE
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "renewal.started", {"review_sha256": digest(review)})
    try:
        execute(root, review, directory)
    except Exception as error:
        exclusive_json(directory / "failure.json",
                       {"error_type": type(error).__name__, "cloud_access_may_have_occurred": True})
        raise
    print('{"renewed":true,"model_calls":0,"local_approvals_installed":false,"authorizes_continuation":false}')


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("PERMISSION RENEWAL STOPPED; preserve evidence and do not replay.", file=sys.stderr)
        raise SystemExit(1) from None

"""One separately approved, Storage-only snapshot of the failed pilot validation."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys
import time

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "run-openai-sufficiency-evaluation"))
import evaluation
from cloud_control import ControlError, RequestBudget, unexpired
from cost_control import money
from inspection_auth import InspectionStore, failure_reason
from ledger import SufficiencyLedger
from one_shot import exclusive_json
from protocol import digest, external_path, file_hash, read_json, study_id

STAGE = "inspect-validation-failure"
LABEL = "pilot-01"
CELL = "Jira-20-text"
OPERATIONS = tuple(f"validation-{CELL}-{index}" for index in (0, 1))
CHECKS = ("workers_stopped_and_failure_reviewed", "exact_storage_only_scope_approved",
          "current_credit_and_storage_coverage_verified", "reservations_and_unknowns_retained",
          "no_model_calls_reconciliation_or_continuation")


class InspectionBudget(RequestBudget):
    @property
    def limit(self):
        return self._limit

    @limit.setter
    def limit(self, value):
        self._limit = min(value, 100)


class InspectionLedger(SufficiencyLedger):
    def _write(self, state, etag, changes=()):
        raise ControlError("Inspection permits session bookkeeping only, not ledger transitions.")


def implementation_hash():
    return digest({path.name: file_hash(path) for path in sorted(TASK.glob("*.py"))})


def inputs(root, evaluation_path):
    previous_review = read_json(evaluation_path)
    config, approval, binding, storage, _, _ = evaluation.validate_review(root, previous_review)
    if (previous_review["stage"], previous_review["job_label"], previous_review["scope"]) != (
        "validate", LABEL, "pilot",
    ):
        raise ControlError("Only the failed pilot-01 validation review is supported.")
    directory = root / "jobs" / ("eval-validate-" + LABEL)
    names = ("submission.json", "worker.started", "worker-status.json", "evaluation.started",
             "failure.json", "failure-diagnostic.json")
    saved = {name: read_json(directory / name) for name in names}
    submission, worker = saved["submission.json"], saved["worker-status.json"]
    run, job_id = study_id(root), worker.get("job_id")
    if (type(job_id) is not str or not job_id.isdigit()
            or worker.get("status") != "failed" or worker.get("error_type") != "CalledProcessError"
            or worker.get("cloud_access") is not True
            or saved["worker.started"] != {"job_id": job_id}
            or submission.get("schema") != "openai-sufficiency-cluster-job-v1"
            or submission.get("cloud_access") is not True
            or submission.get("job_id") != job_id or submission.get("status") != "submitted"
            or submission.get("stage") != "eval-validate" or submission.get("job_label") != LABEL
            or submission.get("evaluation_approved") is not True
            or submission.get("study_sha256") != previous_review["study_sha256"]
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or submission.get("evaluation_review") != evaluation.queued_review(root, evaluation_path, "validate", LABEL)
            or saved["evaluation.started"] != {"review_sha256": digest(previous_review)}
            or saved["failure.json"] != {"error_type": "ValueError", "cloud_access_may_have_occurred": True}
            or saved["failure-diagnostic.json"] != {
                "phase": "scoring", "reason": "invalid_logprob", "http_status": None,
                "model_requests": 2, "operation": [run, OPERATIONS[1]],
            }
            or (directory / "result.json").exists()):
        raise ControlError("Saved failed-job identity or outcome differs.")
    paths = [directory / name for name in names] + [directory / "submit.sbatch"]
    expected_files = {f"{operation}-1.json" for operation in OPERATIONS}
    if {path.name for path in (directory / "responses").glob("*.json")} != expected_files:
        raise ControlError("Exactly the two reviewed attempt-1 response summaries are required.")
    records, _ = evaluation.runner.partition(root, CELL, "validation")
    responses, requests = {}, {}
    for index, operation in enumerate(OPERATIONS):
        path = directory / "responses" / f"{operation}-1.json"
        response = read_json(path)
        request = evaluation.runner.core.score_request(approval, config, records[index]["messages"], config["model"])
        summary = response["summary"]
        usage = summary.get("usage", {})
        if (response.get("operation") != operation or response.get("attempt") != 1
                or response.get("request_sha256") != digest(request)
                or summary.get("choice_count") != 1 or summary.get("scored_token_count") != 1
                or summary.get("finish_reason") not in ("stop", "length")
                or summary.get("refused") is not False or summary.get("binary_output") is not True
                or summary.get("expected_model_match") is not True
                or summary.get("conflicting_class_logprobs") is not False
                or summary.get("both_class_logprobs") is not (index == 0)
                or summary.get("invalid_class_logprobs") is not (index == 1)
                or type(usage.get("input_tokens")) is not int or usage["input_tokens"] < 0
                or type(usage.get("output_tokens")) is not int or usage["output_tokens"] != 1):
            raise ControlError("Response evidence differs from the exact frozen validation requests.")
        paths.append(path)
        responses[operation], requests[operation] = response, request
    context = {
        "run": run, "study_sha256": previous_review["study_sha256"],
        "prepared_sha256": previous_review["prepared_sha256"], "failed_job_id": job_id,
        "operation": OPERATIONS[1], "attempt": 1, "preceding_operation": OPERATIONS[0],
        "request_sha256": {name: digest(request) for name, request in requests.items()},
        "files": {str(path.relative_to(root)): file_hash(path) for path in paths},
    }
    return config, approval, binding, storage, previous_review, context, responses, requests


def template(root, evaluation_path):
    _, _, binding, storage, _, context, _, _ = inputs(root, evaluation_path)
    return {
        "schema": "sufficiency-validation-inspection-review-v1", "context": context,
        "evaluation_review_path": str(evaluation_path), "evaluation_review_sha256": file_hash(evaluation_path),
        "authority_sha256": digest(binding), "storage_approval_sha256": digest(storage),
        "implementation_sha256": implementation_hash(),
        "authentication_helper_sha256": file_hash(TASK.parent / "recover-openai-sufficiency-smoke/inspection_auth.py"),
        "storage_request_limit": 100, "storage_sessions": 1, "token_acquisitions": 2,
        "model_calls": 0, "remaining_credit_usd": "0", "expires_at": "",
        "execution_approved": False, "checks": {key: False for key in CHECKS},
    }


def validate_review(root, review):
    path = external_path(review["evaluation_review_path"])
    expected = template(root, path)
    editable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected)
            or any(review[key] != value for key, value in expected.items() if key not in editable)
            or review["execution_approved"] is not True or set(review["checks"]) != set(CHECKS)
            or any(review["checks"][key] is not True for key in CHECKS)):
        raise ControlError("Separate exact Storage-only inspection approval is required.")
    unexpired(review["expires_at"])
    data = inputs(root, path)
    expiry = datetime.fromisoformat(review["expires_at"].replace("Z", "+00:00"))
    if any(expiry > datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (
        data[1]["expires_at"], data[3]["expires_at"], data[3]["storage"]["retention_until"], data[4]["expires_at"],
    )):
        raise ControlError("Inspection cannot outlive the existing approvals.")
    if money(review["remaining_credit_usd"]) <= money(data[0]["credit_reserve_usd"]):
        raise ControlError("Current reviewed credit is required.")
    return data


def queued_review(root, path):
    validate_review(root, read_json(path))
    return {"review_path": str(path), "review_sha256": file_hash(path),
            "implementation_sha256": implementation_hash()}


def inspect(root, review, store):
    config, approval, binding, storage, old_review, context, responses, requests = validate_review(root, review)
    if not isinstance(store.budget, InspectionBudget):
        raise ControlError("A hard 100-request inspection budget is required.")
    store.verify_account()
    ledger = InspectionLedger(store, binding, storage["storage"],
                              remaining_credit=min(money(storage["remaining_credit_usd"]),
                                                   money(review["remaining_credit_usd"])),
                              access_expires=storage["expires_at"])
    ledger.bind(root, config)
    run = context["run"]
    with ledger.session(requests=lambda: 100):
        unexpired(review["expires_at"])
        state, etag = ledger._root()
        if state["epoch"] != ledger.owner:
            raise ControlError("Inspection ownership changed.")
        if state["pending"] != [run, OPERATIONS[1]] or not state.get("quarantine"):
            raise ControlError("Pending operation or retained quarantine differs; do not infer resolution.")
        keys = {
            "allocation": "run:" + run,
            "job_grant": ledger._key(run, "validate:" + LABEL, "sufficiency-evaluation-job"),
            "renewal": "sufficiency-storage-renewal:" + digest(storage),
            "historical_recovery": "inference-recovery:" + state["inference_recovery"],
        }
        for index, name in enumerate(OPERATIONS):
            keys.update({f"operation_{index}": ledger._key(run, name),
                         f"attempt_{index}": ledger._key(run, name + ":1", "attempt"),
                         f"receipt_{index}": ledger._key(run, name + ":1", "receipt")})
        rows = {kind: store.get(key) for kind, key in keys.items()}
        values = {kind: row[0] for kind, row in rows.items()}
        allocation, grant = values["allocation"], values["job_grant"]
        if (allocation is None or allocation.get("scope") != "pilot"
                or allocation.get("approval") != approval
                or allocation.get("authorization") != read_json(root / "authorization.json")
                or grant is None or set(grant) != {"review", "epoch"} or grant["review"] != old_review
                or type(grant["epoch"]) is not str or not grant["epoch"]):
            raise ControlError("Cloud allocation or failed evaluation grant differs.")
        if values["renewal"] != {
            "storage_renewed": True, "review_sha256": digest(storage),
            "previous_storage_sha256": storage["previous_storage_sha256"],
            "storage_sha256": digest(storage["storage"]),
        } or digest(values["historical_recovery"]) != state["inference_recovery"]:
            raise ControlError("Installed renewal or historical recovery evidence differs.")
        for index, name in enumerate(OPERATIONS):
            operation, attempt, receipt = (values[f"{kind}_{index}"] for kind in ("operation", "attempt", "receipt"))
            status = "succeeded" if index == 0 else "dispatched"
            if (operation is None or attempt is None or operation.get("kind") != "inference"
                    or operation.get("run") != run or operation.get("name") != name
                    or operation.get("status") != status or operation.get("attempts") != 1
                    or operation.get("request") != requests[name]
                    or operation.get("request_sha256") != context["request_sha256"][name]
                    or operation.get("epoch") != grant["epoch"] or attempt.get("epoch") != grant["epoch"]
                    or attempt.get("status") != status
                    or attempt.get("request_sha256") != context["request_sha256"][name]
                    or (receipt is not None and receipt.get("request_sha256") != context["request_sha256"][name])):
                raise ControlError("Exact validation operation, attempt or receipt identity differs.")
            if index == 0:
                result = operation.get("result")
                if (result is None or result.get("usage") != responses[name]["summary"]["usage"]
                        or type(result.get("score")) not in (int, float)
                        or not math.isfinite(result["score"]) or not 0 <= result["score"] <= 1
                        or result.get("response_model") != config["model"] or result.get("attempts") != 1
                        or attempt.get("result_sha256") != digest(result)
                        or receipt is None or receipt.get("result") != result
                        or receipt.get("actual") != operation.get("actual_usd")):
                    raise ControlError("Preceding row lacks matching committed completion evidence.")
            elif operation.get("result") is not None or operation.get("actual_usd") is not None:
                raise ControlError("Failed row outcome changed; no reconciliation is allowed.")
        ledger.renew()
        if any(store.get(key) != rows[kind] for kind, key in keys.items()):
            raise ControlError("Snapshot changed during inspection.")
        if ledger._root() != (state, etag):
            raise ControlError("Authority changed during inspection.")
        validate_review(root, review)
        ledger.check()
        result = {
            "schema": "sufficiency-validation-inspection-v1", "captured_at": datetime.now(timezone.utc).isoformat(),
            "review_sha256": digest(review), "context": context, "cloud_access": True,
            "model_calls": 0, "authorizes_continuation": False, "pending_matches_failure": True,
            "preceding_operation_succeeded": True, "failed_receipt_present": values["receipt_1"] is not None,
            "failed_outcome": "UNRESOLVED", "raw_logprobs_available": False, "actual_complete": False,
            "breached": state["breached"], "training_quarantined": True,
            "cumulative_reserved_usd": str(money(state["total"]) + money(state["storage"]["reserve_usd"])),
            "failed_operation_reserved_usd": values["operation_1"]["reserved"],
            "allocation_reserved_usd": allocation["reserved"], "allocation_used_usd": allocation["used"],
            "requests_remaining": state["storage"]["max_requests"] - state["io_reserved"],
            "sessions_remaining": state["storage"]["max_sessions"] - state["sessions"],
            "requests_reserved_this_session": 100, "sessions_reserved_this_inspection": 1,
            "state_sha256": digest(state), "state_etag_sha256": digest(etag),
            "entities": {kind: {"sha256": digest(value), "etag_sha256": digest(version)}
                         for kind, (value, version) in rows.items()},
        }
    result["inspection_requests_used"] = store.budget.used
    return result


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "execute"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--evaluation-review", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-validation-inspection", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.evaluation_review or not args.output or args.review or args.execute_approved_validation_inspection:
            parser.error("Offline template needs --evaluation-review and --output only.")
        output = external_path(args.output)
        if output == root or root in output.parents:
            parser.error("Keep the private review outside the preserved run.")
        exclusive_json(output, template(root, external_path(args.evaluation_review)))
        print(json.dumps({"cloud_access": False, "checks_default_false": True}))
        return
    if not args.review or not args.execute_approved_validation_inspection or args.evaluation_review or args.output:
        parser.error("Execution needs --review and --execute-approved-validation-inspection only.")
    review = read_json(external_path(args.review))
    data = validate_review(root, review)
    directory = root / "jobs" / STAGE
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "inspection.started", {"review_sha256": digest(review)})
    try:
        with closing(InspectionStore(data[2], InspectionBudget(100))) as store:
            start = time.monotonic()
            try:
                store.authenticate()
            except Exception as error:
                exclusive_json(directory / "authentication.json", {
                    "authenticated": False, "reason": failure_reason(error), "model_calls": 0,
                    "scope_count": 2, "process_timeout_seconds": 60,
                    "elapsed_seconds": round(time.monotonic() - start, 3),
                })
                raise
            exclusive_json(directory / "authentication.json", {
                "authenticated": True, "model_calls": 0, "scope_count": 2, "process_timeout_seconds": 60,
                "elapsed_seconds": round(time.monotonic() - start, 3),
            })
            result = inspect(root, review, store)
        exclusive_json(directory / "inspection.json", result)
    except Exception as error:
        exclusive_json(directory / "failure.json", {"error_type": type(error).__name__,
                                                   "cloud_access_may_have_occurred": True})
        raise
    print(json.dumps({key: result[key] for key in (
        "model_calls", "pending_matches_failure", "preceding_operation_succeeded",
        "failed_receipt_present", "failed_outcome", "breached", "inspection_requests_used",
        "authorizes_continuation",
    )}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("VALIDATION INSPECTION STOPPED; retain evidence and do not retry.", file=sys.stderr)
        raise SystemExit(1) from None

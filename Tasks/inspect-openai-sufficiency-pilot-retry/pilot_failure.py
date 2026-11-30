"""Fresh, read-only authority inspection of an expired failed pilot job."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "run-openai-sufficiency-evaluation"))
import evaluation
sys.path.insert(0, str(TASK.parent / "diagnose-openai-sufficiency-logprobs"))
import numeric_diagnostics as numeric
from cloud_control import ControlError, RequestBudget, unexpired
from cost_control import control_requests, estimate, money
from inspection_auth import InspectionStore
from ledger import SufficiencyLedger
from protocol import PILOT, cell_key, digest, external_path, file_hash, read_json, slug

INSPECT = "inspect-pilot-retry"
NUMERIC = "numeric-validate"
STAGES = (INSPECT, NUMERIC)
CHECKS = (
    "workers_stopped_and_failure_reviewed", "fresh_storage_only_scope_approved",
    "current_credit_and_storage_coverage_verified", "reservations_and_unknowns_retained",
    "no_model_calls_reconciliation_or_continuation",
)
exclusive_json = evaluation.exclusive_json


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def helper_hashes():
    return {
        "implementation_sha256": implementation_hash(),
        "evaluation_sha256": evaluation.implementation_hash(),
        "numeric_sha256": file_hash(Path(numeric.__file__)),
        "diagnostics_sha256": evaluation.diagnostic_implementation_hash(),
        "authentication_sha256": file_hash(TASK.parent / "recover-openai-sufficiency-smoke/inspection_auth.py"),
    }


def reviewed_expiry(review, data):
    unexpired(review["expires_at"])
    expiry = datetime.fromisoformat(review["expires_at"].replace("Z", "+00:00"))
    if any(expiry > datetime.fromisoformat(v.replace("Z", "+00:00")) for v in (
        data[1]["expires_at"], data[3]["expires_at"], data[3]["storage"]["retention_until"],
    )):
        raise ControlError("New permission cannot extend model, Storage or retention approvals.")
    if money(review["remaining_credit_usd"]) <= money(data[0]["credit_reserve_usd"]):
        raise ControlError("Fresh available credit is required.")


def inputs(root, historical_path):
    old = read_json(historical_path)
    if old.get("stage") != "validate" or old.get("scope") != "pilot":
        raise ControlError("Only a failed pilot validation job can be inspected.")
    label = slug(old["job_label"])
    data = evaluation.inputs(root, "validate")
    expected = evaluation.template(root, "validate", label)
    editable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    # Expired consent is evidence only. Current model/Storage approval is still validated above.
    if (set(old) != set(expected) or any(old[k] != v for k, v in expected.items() if k not in editable)
            or old["execution_approved"] is not True or set(old["checks"]) != set(evaluation.CHECKS)
            or any(v is not True for v in old["checks"].values())
            or money(old["remaining_credit_usd"]) <= money(data[0]["credit_reserve_usd"])):
        raise ControlError("Historical review differs from the frozen failed job.")
    historical_expiry = datetime.fromisoformat(old["expires_at"].replace("Z", "+00:00"))
    if historical_expiry.tzinfo is None:
        raise ControlError("Historical expiry must have a timezone.")
    directory = root / "jobs" / ("eval-validate-" + label)
    names = ("submission.json", "worker.started", "worker-status.json", "evaluation.started",
             "failure.json", "failure-diagnostic.json")
    saved = {name: read_json(directory / name) for name in names}
    submission, worker, failure = (saved[name] for name in (
        "submission.json", "worker-status.json", "failure-diagnostic.json",
    ))
    job = worker.get("job_id")
    queued = {"review_path": str(historical_path), "review_sha256": file_hash(historical_path),
              "implementation_sha256": evaluation.implementation_hash()}
    if (type(job) is not str or not job.isdigit() or worker.get("status") != "failed"
            or worker.get("error_type") != "CalledProcessError" or worker.get("cloud_access") is not True
            or saved["worker.started"] != {"job_id": job}
            or submission.get("schema") != "openai-sufficiency-cluster-job-v1"
            or submission.get("status") != "submitted" or submission.get("job_id") != job
            or submission.get("stage") != "eval-validate" or submission.get("job_label") != label
            or submission.get("cloud_access") is not True or submission.get("evaluation_approved") is not True
            or submission.get("study_sha256") != old["study_sha256"]
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or submission.get("evaluation_review") != queued
            or saved["evaluation.started"] != {"review_sha256": digest(old)}
            or saved["failure.json"] != {"error_type": "ValueError", "cloud_access_may_have_occurred": True}
            or failure.get("phase") != "scoring" or failure.get("reason") != "invalid_logprob"
            or failure.get("http_status") is not None
            or (directory / "result.json").exists()):
        raise ControlError("Failed job evidence or submission identity differs.")
    active = failure.get("operation")
    if not isinstance(active, list) or len(active) != 2 or active[0] != old["run"]:
        raise ControlError("Failure operation identity differs.")
    cell, failed_index = None, None
    for candidate in (cell_key(*cell) for cell in PILOT):
        prefix = "validation-" + candidate + "-"
        suffix = active[1][len(prefix):] if isinstance(active[1], str) and active[1].startswith(prefix) else ""
        if suffix.isdigit() and str(int(suffix)) == suffix:
            cell, failed_index = candidate, int(suffix)
    if cell is None:
        raise ControlError("Failed row is not a pilot validation row.")
    records, _ = evaluation.runner.partition(root, cell, "validation")
    if not 0 < failed_index < len(records):
        raise ControlError("A failed row and its preceding response are required.")
    paths = [directory / name for name in names] + [directory / "submit.sbatch"]
    responses, requests, indices = {}, {}, []
    for path in sorted((directory / "responses").glob("*.json")):
        response = read_json(path)
        name = response.get("operation", "")
        prefix = "validation-" + cell + "-"
        suffix = name[len(prefix):] if name.startswith(prefix) else ""
        if not suffix.isdigit() or str(int(suffix)) != suffix:
            raise ControlError("Response operation differs from failed cell.")
        index = int(suffix)
        if (not 0 <= index <= failed_index or response.get("attempt") != 1
                or path.name != name + "-1.json"
                or index // data[0]["batch_rows"] != failed_index // data[0]["batch_rows"]):
            raise ControlError("Only exact attempt-1 responses in the failed batch are supported.")
        request = evaluation.runner.core.score_request(data[1], data[0], records[index]["messages"], data[0]["model"])
        summary = response["summary"]
        usage = summary.get("usage", {})
        if (response.get("request_sha256") != digest(request)
                or summary.get("choice_count") != 1 or summary.get("scored_token_count") != 1
                or summary.get("finish_reason") not in ("stop", "length")
                or summary.get("refused") is not False or summary.get("binary_output") is not True
                or summary.get("expected_model_match") is not True
                or summary.get("conflicting_class_logprobs") is not False
                or summary.get("invalid_class_logprobs") is not (index == failed_index)
                or summary.get("both_class_logprobs") is not (index != failed_index)
                or type(usage.get("input_tokens")) is not int or usage["input_tokens"] < 0
                or type(usage.get("output_tokens")) is not int or usage["output_tokens"] != 1):
            raise ControlError("Response summary differs from frozen request or scoring failure.")
        indices.append(index)
        responses[name], requests[name] = response, request
        paths.append(path)
    indices.sort()
    if (len(indices) < 2 or len(indices) > data[0]["batch_rows"]
            or indices != list(range(indices[0], failed_index + 1))
            or type(failure.get("model_requests")) is not int or failure["model_requests"] != len(indices)):
        raise ControlError("Failed batch response coverage differs.")
    operations = [f"validation-{cell}-{i}" for i in (failed_index - 1, failed_index)]
    context = {
        "run": old["run"], "job_label": label, "failed_job_id": job,
        "study_sha256": old["study_sha256"], "prepared_sha256": old["prepared_sha256"],
        "operations": operations, "attempt": 1,
        "request_sha256": {name: digest(requests[name]) for name in operations},
        "files": {str(p.relative_to(root)): file_hash(p) for p in paths},
    }
    return data, old, context, responses, requests


def template(root, historical_path):
    data, _, context, _, _ = inputs(root, historical_path)
    return {
        "schema": "sufficiency-pilot-retry-inspection-review-v1", "stage": INSPECT,
        "historical_review_path": str(historical_path), "historical_review_sha256": file_hash(historical_path),
        "context": context, "helpers": helper_hashes(), "storage_review_sha256": digest(data[3]),
        "storage_request_limit": 100, "storage_sessions": 1, "token_acquisitions": 2, "model_calls": 0,
        "remaining_credit_usd": "0", "expires_at": "", "execution_approved": False,
        "checks": {key: False for key in CHECKS},
    }


def validate_review(root, review):
    path = external_path(review["historical_review_path"])
    expected = template(root, path)
    editable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected) or any(review[k] != v for k, v in expected.items() if k not in editable)
            or review["execution_approved"] is not True or set(review["checks"]) != set(CHECKS)
            or any(v is not True for v in review["checks"].values())):
        raise ControlError("A fresh exact Storage-only inspection review is required.")
    values = inputs(root, path)
    reviewed_expiry(review, values[0])
    return values


def queued_review(root, path, stage, label=None):
    if stage == NUMERIC:
        import numeric_evaluation
        numeric_evaluation.validate_review(root, read_json(path))
        if read_json(path)["evaluation"]["job_label"] != label:
            raise ControlError("Numeric evaluation label differs.")
    elif stage == INSPECT and label is None:
        validate_review(root, read_json(path))
    else:
        raise ControlError("Unknown pilot diagnostic stage or label.")
    if read_json(path)["stage"] != stage:
        raise ControlError("Review does not authorize this stage.")
    return {"review_path": str(path), "review_sha256": file_hash(path), "helpers": helper_hashes()}


class InspectionBudget(RequestBudget):
    @property
    def limit(self):
        return self._limit

    @limit.setter
    def limit(self, value):
        self._limit = min(value, 100)


class InspectionLedger(SufficiencyLedger):
    def _write(self, state, etag, changes=()):
        raise ControlError("Inspection cannot mutate operations, pending state or reservations.")


def inspect(root, review, store):
    data, old, context, responses, requests = validate_review(root, review)
    config, approval, binding, storage, prepared, _ = data
    if not isinstance(store.budget, InspectionBudget):
        raise ControlError("Inspection requires a hard 100-request budget.")
    store.verify_account()
    ledger = InspectionLedger(store, binding, storage["storage"],
                              remaining_credit=min(money(storage["remaining_credit_usd"]),
                                                   money(review["remaining_credit_usd"])),
                              access_expires=storage["expires_at"])
    ledger.bind(root, config)
    preceding, failed = context["operations"]
    run = context["run"]
    with ledger.session(requests=lambda: 100):
        unexpired(review["expires_at"])
        state, etag = ledger._root()
        if (state["epoch"] != ledger.owner or state["pending"] != [run, failed]
                or state["breached"] or state["deployment"] or not state.get("quarantine")):
            raise ControlError("Pending failure, ownership or retained safety state differs.")
        keys = {
            "allocation": "run:" + run,
            "grant": ledger._key(run, "validate:" + context["job_label"], "sufficiency-evaluation-job"),
            "renewal": "sufficiency-storage-renewal:" + digest(storage),
            "recovery": "inference-recovery:" + state["inference_recovery"],
        }
        for index, name in enumerate((preceding, failed)):
            keys.update({f"operation_{index}": ledger._key(run, name),
                         f"attempt_{index}": ledger._key(run, name + ":1", "attempt"),
                         f"receipt_{index}": ledger._key(run, name + ":1", "receipt")})
        rows = {kind: store.get(key) for kind, key in keys.items()}
        values = {kind: row[0] for kind, row in rows.items()}
        allocation, grant = values["allocation"], values["grant"]
        if (allocation is None or allocation.get("scope") != "pilot" or allocation.get("approval") != approval
                or allocation.get("authorization") != read_json(root / "authorization.json")
                or grant is None or set(grant) != {"review", "epoch"} or grant["review"] != old
                or type(grant["epoch"]) is not str or not grant["epoch"]):
            raise ControlError("Historical job grant or allocation differs.")
        if (values["renewal"] != {"storage_renewed": True, "review_sha256": digest(storage),
                                 "previous_storage_sha256": storage["previous_storage_sha256"],
                                 "storage_sha256": digest(storage["storage"])}
                or digest(values["recovery"]) != state["inference_recovery"]):
            raise ControlError("Storage renewal or retained recovery differs.")
        for index, name in enumerate((preceding, failed)):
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
                raise ControlError("Operation, attempt or receipt identity differs.")
            if index == 0:
                result = operation.get("result")
                if (result is None or result.get("usage") != responses[name]["summary"]["usage"]
                        or type(result.get("score")) not in (int, float) or not math.isfinite(result["score"])
                        or not 0 <= result["score"] <= 1 or result.get("response_model") != config["model"]
                        or result.get("attempts") != 1 or attempt.get("result_sha256") != digest(result)
                        or receipt is None or receipt.get("result") != result
                        or receipt.get("actual") != operation.get("actual_usd")):
                    raise ControlError("Preceding operation lacks committed completion evidence.")
            elif operation.get("result") is not None or operation.get("actual_usd") is not None:
                raise ControlError("Failed operation outcome changed; do not reconcile.")
        ledger.renew()
        if any(store.get(key) != rows[kind] for kind, key in keys.items()) or ledger._root() != (state, etag):
            raise ControlError("Snapshot changed during inspection.")
        validate_review(root, review)
        ledger.check()
        full = estimate(prepared, config, approval)["control_requests"]["full"]
        schedule = {
            "requests": full["requests"] - control_requests("smoke", prepared, config)
            + control_requests("preflight", prepared, config), "sessions": full["sessions"],
        }
        remaining = {"requests": state["storage"]["max_requests"] - state["io_reserved"],
                     "sessions": state["storage"]["max_sessions"] - state["sessions"]}
        value = {
            "schema": "sufficiency-pilot-retry-inspection-v1", "stage": INSPECT,
            "captured_at": datetime.now(timezone.utc).isoformat(), "review_sha256": digest(review),
            "context": context, "model_calls": 0, "authorizes_continuation": False,
            "pending_retained": True, "pending_matches_failure": True, "preceding_operation_succeeded": True,
            "failed_receipt_present": values["receipt_1"] is not None,
            "failed_outcome": "UNRESOLVED", "original_numeric_value_recovered": False,
            "actual_complete": False, "training_quarantined": True, "breached": False,
            "failed_operation_reserved_usd": values["operation_1"]["reserved"],
            "cumulative_reserved_usd": str(money(state["total"]) + money(state["storage"]["reserve_usd"])),
            "remaining_capacity": remaining, "baseline_remaining_schedule": schedule,
            "baseline_schedule_shortfall": {k: max(0, schedule[k] - remaining[k]) for k in schedule},
            "baseline_excludes_additional_recovery_jobs": True,
            "state_sha256": digest(state), "state_etag_sha256": digest(etag),
            "entities": {kind: {"sha256": digest(value), "etag_sha256": digest(version)}
                         for kind, (value, version) in rows.items()},
        }
    value["storage_requests_used"] = store.budget.used
    return value


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "execute"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--stage", choices=STAGES)
    parser.add_argument("--historical-review", type=Path)
    parser.add_argument("--job-label")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-pilot-diagnostics", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.output or not args.stage or args.review or args.execute_approved_pilot_diagnostics:
            parser.error("Template requires --stage and --output without execution consent.")
        path = external_path(args.output)
        if path == root or root in path.parents:
            parser.error("Keep reviews outside the run.")
        if args.stage == INSPECT:
            if not args.historical_review or args.job_label:
                parser.error("Inspection template requires only --historical-review.")
            value = template(root, external_path(args.historical_review))
        else:
            if not args.job_label or args.historical_review:
                parser.error("Numeric validation template requires only --job-label.")
            import numeric_evaluation
            value = numeric_evaluation.template(root, args.job_label)
        exclusive_json(path, value)
        print('{"cloud_access":false,"checks_default_false":true}')
        return
    if (not args.review or not args.execute_approved_pilot_diagnostics
            or args.stage or args.output or args.historical_review or args.job_label):
        parser.error("Execution requires its separate review and explicit consent only.")
    review = read_json(external_path(args.review))
    stage = review["stage"]
    label = review["evaluation"]["job_label"] if stage == NUMERIC else None
    queued_review(root, external_path(args.review), stage, label)
    directory = root / "jobs" / (stage if label is None else stage + "-" + label)
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "pilot-diagnostics.started", {"review_sha256": digest(review)})
    try:
        if stage == INSPECT:
            data = validate_review(root, review)[0]
            with closing(InspectionStore(data[2], InspectionBudget(100))) as store:
                store.authenticate()
                exclusive_json(directory / "authentication.json",
                               {"authenticated": True, "token_acquisitions": 2, "process_timeout_seconds": 60})
                value = inspect(root, review, store)
        else:
            import numeric_evaluation
            value = numeric_evaluation.execute(root, review, directory)
        exclusive_json(directory / "result.json", value)
    except Exception as error:
        exclusive_json(directory / "failure.json",
                       {"error_type": type(error).__name__, "cloud_access_may_have_occurred": True})
        raise
    print('{"completed":true,"authorizes_continuation":false}')


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("PILOT DIAGNOSTICS STOPPED; preserve evidence and do not replay.", file=sys.stderr)
        raise SystemExit(1) from None

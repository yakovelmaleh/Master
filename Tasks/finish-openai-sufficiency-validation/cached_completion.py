"""Receipt-bound completion of one already-scored pilot cell; no model client."""

import argparse
import copy
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path

import runner_binding

canonical = runner_binding.canonical_scoring
runtime, policy = canonical.runtime, canonical.policy
previous, evaluation, legacy = policy.previous, runtime.evaluation, runtime.legacy
from cloud_control import ControlError, ROOT, RequestBudget
from cost_control import estimate, money
from protocol import digest, external_path, file_hash, read_json, study_id, write_json

TASK = Path(__file__).resolve().parent
STAGE = "finish-cached-validation"
CHECKS = (
    "workers_stopped_and_failed_job_reviewed",
    "existing_scores_only_no_model_calls_or_resampling",
    "exact_cloud_batch_and_frozen_coverage_required",
    "unchanged_scoring_thresholds_metrics_and_policy",
    "all_prior_attempts_reservations_and_uncertainty_retained",
    "one_extra_session_only_and_full_remaining_capacity_reviewed",
    "current_credit_coverage_rates_and_spending_protection_verified",
    "separate_local_installation_and_no_automatic_continuation",
)
exclusive_json = evaluation.exclusive_json


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def inputs(root, path):
    base = evaluation.inputs(root, "validate")
    config, approval, _, _, prepared, _ = base
    old = read_json(path)
    if old["stage"] != "canonical-validate" or approval["scope"] != "pilot":
        raise ControlError("Only a failed canonical pilot validation job is supported.")
    batch = old["batch"]
    expected = runtime.template(root, old["stage"], old["evaluation"]["job_label"], batch)
    mutable = {"expires_at", "remaining_credit_usd", "execution_approved", "checks"}
    if (set(old) != set(expected) or old["canonical_policy_approved"] is not True
            or any(old[k] != v for k, v in expected.items() if k not in ("evaluation", "canonical_policy_approved"))
            or set(old["evaluation"]) != set(expected["evaluation"])
            or any(old["evaluation"][k] != v for k, v in expected["evaluation"].items() if k not in mutable)
            or old["evaluation"]["execution_approved"] is not True
            or old["evaluation"]["checks"] != {k: True for k in evaluation.CHECKS}):
        raise ControlError("Historical review differs; expired consent is evidence only.")
    key = batch["cell"]
    cell_batches = [b for b in previous.batches(prepared, config) if b["cell"] == key and b["split"] == "validation"]
    if cell_batches != [batch]:
        raise ControlError("Completion requires the exact single-batch pilot cell.")
    run, record = study_id(root), runtime.installed(root)
    directory = root / "jobs" / (old["stage"] + "-" + old["evaluation"]["job_label"])
    status, submission = read_json(directory / "worker-status.json"), read_json(directory / "submission.json")
    job_id = status.get("job_id")
    if (type(job_id) is not str or not job_id.isdigit() or status.get("status") != "failed"
            or status.get("error_type") != "CalledProcessError" or status.get("cloud_access") is not True
            or submission.get("job_id") != job_id or submission.get("stage") != old["stage"]
            or submission.get("schema") != "openai-sufficiency-cluster-job-v1"
            or submission.get("study_sha256") != old["evaluation"]["study_sha256"]
            or submission.get("job_label") != old["evaluation"]["job_label"]
            or submission.get("status") != "submitted" or submission.get("cloud_access") is not True
            or submission.get("canonical_approved") is not True
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or submission.get("canonical_review") != {
                "review_path": str(path), "review_sha256": file_hash(path),
                "implementation_sha256": policy.implementation_hash()}
            or read_json(directory / "worker.started") != {"job_id": job_id}
            or read_json(directory / "canonical.started") != {"review_sha256": digest(old)}
            or read_json(directory / "failure.json") != {
                "error_type": "ImportError", "cloud_access_may_have_occurred": True}
            or any((directory / n).exists() for n in (
                "result.json", "local-result.json", "failure-diagnostic.json", "canonical-policy-failure.json"))
            or any((root / "validation" / key / n).exists() for n in ("scores.json", "validation.json"))):
        raise ControlError("Exact uncompleted import-failure evidence is required.")
    log = directory / f"slurm-{job_id}.err"
    if log.stat().st_size > 100000:
        raise ControlError("Unexpected traceback size.")
    text = log.read_text()
    if ("cannot import name 'score_request' from 'run_experiment'" not in text
            or "prompt_inference.py" not in text):
        raise ControlError("The saved traceback does not identify the supported import collision.")
    records, rows = evaluation.runner.partition(root, key, "validation")
    score_path = root / "batches/validation" / key / "0.json"
    scores = read_json(score_path)
    if (len(scores) != batch["rows"]
            or [(s["row_id"], s["label"]) for s in scores] != [(r["row_id"], r["label"]) for r in rows]
            or any(type(s["score"]) not in (int, float) or not math.isfinite(s["score"])
                   or not 0 <= s["score"] <= 1 for s in scores)):
        raise ControlError("Saved scores do not cover the exact frozen cell.")
    # The frozen writer uses these bytes for both batch and cell score files.
    serialized = (json.dumps(scores, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
    if hashlib.sha256(serialized).hexdigest() != file_hash(score_path):
        raise ControlError("Saved batch serialization differs from the frozen writer.")
    captures = list((directory / "numeric-responses").glob("*.json"))
    if (not 1 <= len(captures) <= batch["rows"]
            or len(list((directory / "adjustments").glob("*.json"))) != len(captures)
            or len(list((directory / "responses").glob("*.json"))) != len(captures)):
        raise ControlError("Complete bounded response evidence is required.")
    files = [path, score_path, root / "authorization.json", root / "scoring-amendment.json", log]
    files += [directory / n for n in ("worker-status.json", "submission.json", "submit.sbatch",
                                      "worker.started", "canonical.started", "failure.json")]
    indices, epochs = [], set()
    for path in captures:
        capture = read_json(path)
        identity = {k: capture[k] for k in ("run", "operation", "attempt", "request_sha256", "epoch")}
        prefix = "validation-" + key + "-"
        suffix = identity["operation"][len(prefix):] if identity["operation"].startswith(prefix) else ""
        if (not suffix.isdigit() or str(int(suffix)) != suffix or identity["run"] != run
                or identity["attempt"] != 1 or path.name != identity["operation"] + "-1.json"
                or not 0 <= int(suffix) < len(rows)):
            raise ControlError("Unexpected capture identity or retry; no automatic recovery.")
        index = int(suffix)
        request = evaluation.runner.core.score_request(approval, config, records[index]["messages"], approval["model"])
        response = previous.reconstruct(capture["numeric"], config["model"])
        adjusted, _, annotation = policy.adjust(response, config["model"])
        scored = previous.numeric.positive_score(adjusted)
        adjustment, summary = directory / "adjustments" / path.name, directory / "responses" / path.name
        if (identity["request_sha256"] != digest(request)
                or read_json(adjustment) != {**identity, "amendment_sha256": digest(record),
                                            "raw_file_sha256": file_hash(path), **annotation}
                or read_json(summary) != {"operation": identity["operation"], "attempt": 1,
                                         "request_sha256": digest(request),
                                         "summary": evaluation.response_summary(adjusted, config["model"])}
                or any(scores[index][k] != scored[k] for k in ("score", "usage", "response_model"))
                or scores[index]["numeric_amendment"] != annotation
                or scores[index]["amendment_sha256"] != digest(record) or scores[index]["attempts"] != 1):
            raise ControlError("Captured request, score, or numeric evidence changed.")
        files += [path, adjustment, summary]
        indices.append(index)
        epochs.add(identity["epoch"])
    if len(epochs) != 1 or sorted(indices) != list(range(min(indices), len(rows))):
        raise ControlError("Captures must cover the complete contiguous final suffix.")
    return {"base": base, "old_review": old, "record": record, "batch": batch,
            "scores": scores, "score_path": score_path, "epoch": next(iter(epochs)),
            "files": {str(p): file_hash(p) for p in files}}


def cell_result(root, data):
    import numpy as np
    from unstable_model.evaluation import calculate_metrics, select_threshold
    key, scores = data["batch"]["cell"], data["scores"]
    entry = data["base"][4]["entries"][key]
    labels = np.asarray([s["label"] for s in scores])
    probabilities = np.asarray([s["score"] for s in scores])
    threshold = select_threshold(labels, probabilities)
    return {
        **{k: entry[k] for k in ("project", "level", "variant")},
        "threshold": threshold, "scores_sha256": file_hash(data["score_path"]),
        "model_reference": {
            "model_id": data["base"][1]["model"], "deployment": data["base"][1]["base_deployment"],
            "method": evaluation.runner.METHOD,
            "demonstrations_sha256": digest(evaluation.demonstrations(root)[key]),
        },
        "validation": calculate_metrics(labels, probabilities, threshold),
        "amendment_sha256": digest(data["record"]["manifest"]),
    }


def template(root, path):
    data = inputs(root, path)
    config, _, binding, storage, prepared, _ = data["base"]
    candidate = copy.deepcopy(storage)
    candidate["previous_storage_sha256"] = digest(candidate["storage"])
    candidate["storage"]["max_sessions"] += 1
    evaluation.validate_storage(candidate, binding, root)
    future = previous.schedule(prepared, config)
    future["requests"] -= previous.batch_limit(prepared, config, data["batch"])
    future["sessions"] -= 1
    return {
        "schema": "sufficiency-cached-validation-review-v1", "stage": STAGE,
        "failed_review_path": str(path), "implementation_sha256": implementation_hash(),
        "amendment_sha256": digest(data["record"]), "evidence_files": data["files"],
        "batch": data["batch"], "epoch": data["epoch"], "cell_result": cell_result(root, data),
        "previous_storage_sha256": digest(storage), "candidate_storage": candidate, "future_schedule": future,
        "storage_request_limit": 100, "storage_sessions": 1, "token_acquisitions": 2, "model_calls": 0,
        "remaining_credit_usd": "0", "expires_at": "", "execution_approved": False,
        "checks": {k: False for k in CHECKS},
    }


def validate_review(root, review):
    path = external_path(review["failed_review_path"])
    expected = template(root, path)
    mutable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected) or any(review[k] != v for k, v in expected.items() if k not in mutable)
            or review["execution_approved"] is not True or review["checks"] != {k: True for k in CHECKS}):
        raise ControlError("Fresh exact model-free completion approval is required.")
    data = inputs(root, path)
    legacy.reviewed_expiry(review, data["base"])
    return data


def queued_review(root, path):
    validate_review(root, read_json(path))
    return {"review_path": str(path), "review_sha256": file_hash(path), "implementation_sha256": implementation_hash()}


class CompletionLedger(runtime.Ledger):
    def begin(self, *args, **kwargs):
        raise ControlError("Completion cannot begin a model operation.")

    def dispatch(self, *args, **kwargs):
        raise ControlError("Completion cannot dispatch a model operation.")


def execute(root, review, directory):
    data = validate_review(root, review)
    config, approval, binding, storage, prepared, _ = data["base"]
    credit = min(money(review["remaining_credit_usd"]), money(storage["remaining_credit_usd"]),
                 money(approval["remaining_credit_usd"]))
    with closing(legacy.InspectionStore(binding, RequestBudget(100))) as store:
        store.authenticate()
        store.verify_account()
        ledger = CompletionLedger(store, binding, storage["storage"],
                                  remaining_credit=credit, access_expires=storage["expires_at"])
        ledger.bind(root, config)
        ledger.amendment = data["record"]
        run, batch = ledger.run, data["batch"]
        old = data["old_review"]
        job = {**old["evaluation"], **{k: old[k] for k in (
            "storage_request_limit", "max_predictions", "max_model_requests")},
            "canonical_review_sha256": digest(old)}
        jobkey = ledger._key(run, "validate:" + job["job_label"], "sufficiency-evaluation-job")
        batchkey = ledger._key(run, f"batch-validation-{batch['cell']}-0", "artifact")
        cellkey = ledger._key(run, "validation-" + batch["cell"], "artifact")
        sealkey, receiptkey = ledger._key(run, "seal", "artifact"), "sufficiency-cached-completion:" + run
        marker = {"value": {"start": 0, "rows": batch["rows"],
                            "scores_sha256": review["cell_result"]["scores_sha256"],
                            "amendment_sha256": digest(data["record"]["manifest"])}}

        def snapshot():
            state, etag = ledger._root()
            rows = {k: store.get(k) for k in (jobkey, batchkey, cellkey, sealkey, receiptkey, "run:" + run)}
            allocation = rows["run:" + run][0]
            if (state["pending"] is not None or state["breached"] or state["deployment"] is not None
                    or rows[jobkey][0] != {"review": job, "epoch": data["epoch"]}
                    or rows[batchkey][0] != marker or any(rows[k][0] is not None for k in (cellkey, sealkey, receiptkey))
                    or allocation is None or allocation["scope"] != "pilot"
                    or allocation["authorization"] != read_json(root / "authorization.json")):
                raise ControlError("Current grant, batch, completion, pending or allocation differs.")
            return state, etag, rows

        before, _, original = snapshot()
        if before["epoch"] != data["epoch"]:
            raise ControlError("Intervening authority session; fresh inspection/review is required.")
        with ledger.session(requests=lambda: 100):
            state, etag, rows = snapshot()
            if (rows != original or any(state[k] != v for k, v in before.items()
                                       if k not in ("epoch", "sessions", "io_reserved"))
                    or state["sessions"] != before["sessions"] + 1 or state["io_reserved"] != before["io_reserved"] + 100):
                raise ControlError("Authority changed during acquisition.")
            validate_review(root, review)
            future, candidate = review["future_schedule"], review["candidate_storage"]["storage"]
            projected = money(state["total"]) - money(rows["run:" + run][0]["reserved"]) + money(
                estimate(prepared, config, approval)["full"])
            if (state["io_reserved"] + future["requests"] > candidate["max_requests"]
                    or state["sessions"] + future["sessions"] > candidate["max_sessions"]
                    or future["max_session_requests"] > candidate["session_requests"]
                    or projected > money(config["total_limit_usd"])
                    or projected + money(config["credit_reserve_usd"]) > credit):
                raise ControlError("Complete future scope cannot fit the unchanged bounds.")
            result = {
                "schema": "sufficiency-cached-validation-result-v1", "stage": STAGE,
                "review_sha256": digest(review), "amendment_sha256": digest(data["record"]),
                "batch": batch, "cell_result": review["cell_result"],
                "candidate_storage_sha256": digest(review["candidate_storage"]),
                "original_job_sha256": digest(rows[jobkey][0]), "batch_artifact_sha256": digest(rows[batchkey][0]),
                "projected_full_bound_usd": str(projected), "model_calls": 0,
                "historical_reservations_released": False, "authorizes_continuation": False,
                "local_installation_required": True,
            }
            for name, value in (("previous-cloud-approval.json", storage),
                                ("new-cloud-approval.json", review["candidate_storage"]),
                                ("cell-scores.json", data["scores"]), ("cell-validation.json", review["cell_result"])):
                if name == "cell-scores.json":
                    with (directory / name).open("x") as stream:
                        stream.write(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                else:
                    exclusive_json(directory / name, value)
            if file_hash(directory / "cell-scores.json") != review["cell_result"]["scores_sha256"]:
                raise ControlError("Candidate score bytes differ.")
            state["storage"] = candidate
            legacy.reviewed_expiry(review, data["base"])
            ledger._write(state, etag, [(cellkey, {"value": review["cell_result"]}, None), (receiptkey, result, None)])
            exclusive_json(directory / "local-result.json", result)
    result["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", result)
    return result


def install(root, path):
    review = read_json(path)
    directory = root / "jobs" / STAGE
    result, status, submission = (read_json(directory / n) for n in ("result.json", "worker-status.json", "submission.json"))
    if ({k: v for k, v in result.items() if k != "storage_requests_used"} != read_json(directory / "local-result.json")
            or result["schema"] != "sufficiency-cached-validation-result-v1" or result["stage"] != STAGE
            or result["review_sha256"] != digest(review) or review["implementation_sha256"] != implementation_hash()
            or result["amendment_sha256"] != digest(runtime.installed(root))
            or result["amendment_sha256"] != review["amendment_sha256"]
            or result["cell_result"] != review["cell_result"] or result["batch"] != review["batch"]
            or result["candidate_storage_sha256"] != digest(review["candidate_storage"])
            or result["model_calls"] != 0 or result["authorizes_continuation"] is not False
            or result["historical_reservations_released"] is not False
            or result["local_installation_required"] is not True
            or review["schema"] != "sufficiency-cached-validation-review-v1" or review["stage"] != STAGE
            or review["execution_approved"] is not True or review["checks"] != {k: True for k in CHECKS}
            or any(review[k] != v for k, v in (
                ("storage_request_limit", 100), ("storage_sessions", 1), ("token_acquisitions", 2), ("model_calls", 0)))
            or type(result["storage_requests_used"]) is not int or not 0 <= result["storage_requests_used"] <= 100
            or status.get("status") != "succeeded" or status.get("stage") != STAGE
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or submission.get("job_id") != status["job_id"] or submission.get("stage") != STAGE
            or submission.get("status") != "submitted" or submission.get("cached_completion_approved") is not True
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or submission.get("cached_completion_review") != {
                "review_path": str(path), "review_sha256": file_hash(path), "implementation_sha256": implementation_hash()}
            or read_json(directory / "worker.started") != {"job_id": status["job_id"]}
            or read_json(directory / "completion.started") != {"review_sha256": digest(review)}
            or (directory / "failure.json").exists()):
        raise ControlError("Confirmed exact completion receipt is required.")
    from cloud_control import CONTROL
    target = CONTROL / "cloud-approval.json"
    old, new = (read_json(directory / n) for n in ("previous-cloud-approval.json", "new-cloud-approval.json"))
    expected = copy.deepcopy(old)
    expected["previous_storage_sha256"] = digest(old["storage"])
    expected["storage"]["max_sessions"] += 1
    scores, value = read_json(directory / "cell-scores.json"), read_json(directory / "cell-validation.json")
    original_batch = root / "batches/validation" / review["batch"]["cell"] / "0.json"
    if (digest(old) != review["previous_storage_sha256"] or new != expected or new != review["candidate_storage"]
            or read_json(target) not in (old, new) or value != review["cell_result"]
            or file_hash(directory / "cell-scores.json") != value["scores_sha256"]
            or file_hash(original_batch) != value["scores_sha256"]
            or any(file_hash(Path(p)) != sha for p, sha in review["evidence_files"].items())):
        raise ControlError("Local candidates, original batch or permissions changed.")
    installation = {"review_sha256": digest(review), "cloud_access": False}
    if (directory / "installation.json").exists() and read_json(directory / "installation.json") != installation:
        raise ControlError("A different installation marker already exists.")
    outputs = root / "validation" / review["batch"]["cell"]
    for name, candidate in (("scores.json", scores), ("validation.json", value)):
        path = outputs / name
        if path.exists() and read_json(path) != candidate:
            raise ControlError("A different local completion already exists.")
    write_json(outputs / "scores.json", scores)
    write_json(outputs / "validation.json", value)
    write_json(target, new)
    write_json(directory / "installation.json", installation)
    return {"cloud_access": False, "installed": True, "authorizes_continuation": False}


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "execute", "install"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--failed-review", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-completion", action="store_true")
    parser.add_argument("--install-approved-completion", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.failed_review or not args.output or args.review or args.execute_approved_completion or args.install_approved_completion:
            parser.error("Offline template requires only --failed-review and new --output.")
        path = external_path(args.output)
        if path == root or root in path.parents:
            parser.error("Keep private reviews outside the preserved run.")
        exclusive_json(path, template(root, external_path(args.failed_review)))
        print(json.dumps({"cloud_access": False, "checks_default_false": True}))
        return
    if not args.review or args.failed_review or args.output:
        parser.error("Execution/installation takes a separate --review and consent flag.")
    path = external_path(args.review)
    if args.command == "install":
        if not args.install_approved_completion or args.execute_approved_completion:
            parser.error("Local installation needs separate --install-approved-completion.")
        print(json.dumps(install(root, path)))
        return
    if not args.execute_approved_completion or args.install_approved_completion:
        parser.error("Fresh --execute-approved-completion consent is required.")
    review = read_json(path)
    validate_review(root, review)
    directory = root / "jobs" / STAGE
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "completion.started", {"review_sha256": digest(review)})
    try:
        result = execute(root, review, directory)
    except Exception as error:
        exclusive_json(directory / "failure.json", {"error_type": type(error).__name__, "cloud_access_may_have_occurred": True})
        raise
    print(json.dumps({"stage": STAGE, "model_calls": 0, "storage_requests_used": result["storage_requests_used"],
                      "authorizes_continuation": False}))


if __name__ == "__main__":
    main()

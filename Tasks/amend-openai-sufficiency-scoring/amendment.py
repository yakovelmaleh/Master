"""Separately reviewed, Storage-only acceptance of one captured response and policy activation."""

import copy
from contextlib import closing
from pathlib import Path

import amendment_policy as policy
from amended_ledger import SCHEMA
from cloud_control import ControlError, ROOT, RequestBudget
from cost_control import estimate, inference_bound, money
from ledger import RECOVERY_SCHEMA, SufficiencyLedger
from protocol import digest, external_path, file_hash, read_json, study_id, write_json

evaluation = policy.evaluation
legacy = policy.numeric_runner.policy
exclusive_json = evaluation.exclusive_json
STAGE = "amend-scoring"
CHECKS = (
    "workers_stopped_and_failed_job_reviewed",
    "experimental_epsilon_not_provider_supported",
    "same_policy_for_all_remaining_validation_and_test",
    "accept_only_exact_saved_response_no_new_sample",
    "provider_request_id_unavailable_and_raw_evidence_retained",
    "old_runners_fenced_by_new_authority_schema",
    "all_reservations_uncertainty_and_training_quarantine_retained",
    "exact_future_batches_and_session_only_extension_reviewed",
    "current_credit_storage_coverage_and_protection_verified",
    "storage_only_no_automatic_installation_or_continuation",
)


def inputs(root, path):
    data = evaluation.inputs(root, "validate")
    config, approval, binding, storage, prepared, _ = data
    old = read_json(path)
    job = old["evaluation"]
    expected = policy.numeric_runner.template(root, job["job_label"])
    mutable = {"expires_at", "remaining_credit_usd", "execution_approved", "checks"}
    if (set(old) != set(expected) or old["helpers"] != expected["helpers"]
            or old["schema"] != expected["schema"] or old["stage"] != legacy.NUMERIC
            or old["numeric_capture_approved"] is not True or job["scope"] != "pilot"
            or set(job) != set(expected["evaluation"])
            or any(job[k] != v for k, v in expected["evaluation"].items() if k not in mutable)
            or job["execution_approved"] is not True
            or job["checks"] != {k: True for k in evaluation.CHECKS}):
        raise ControlError("Exact historical numeric-pilot consent is required, not renewed execution permission.")
    directory = root / "jobs" / f"numeric-validate-{job['job_label']}"
    failure = read_json(directory / "failure-diagnostic.json")
    status = read_json(directory / "worker-status.json")
    submission = read_json(directory / "submission.json")
    queued = {"review_path": str(path), "review_sha256": file_hash(path), "helpers": legacy.helper_hashes()}
    if (status.get("status") != "failed"
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or status.get("error_type") != "CalledProcessError" or status.get("cloud_access") is not True
            or read_json(directory / "worker.started") != {"job_id": status["job_id"]}
            or read_json(directory / "pilot-diagnostics.started") != {"review_sha256": digest(old)}
            or submission.get("stage") != legacy.NUMERIC or submission.get("status") != "submitted"
            or submission.get("schema") != "openai-sufficiency-cluster-job-v1"
            or submission.get("cloud_access") is not True or submission.get("study_sha256") != job["study_sha256"]
            or submission.get("job_id") != status["job_id"] or submission.get("job_label") != job["job_label"]
            or submission.get("pilot_diagnostics_review") != queued
            or submission.get("pilot_diagnostics_approved") is not True
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or read_json(directory / "failure.json") != {
                "error_type": "ValueError", "cloud_access_may_have_occurred": True}
            or failure.get("phase") != "scoring" or failure.get("reason") != "invalid_logprob"
            or failure.get("http_status") is not None or failure.get("model_requests") != 1
            or (directory / "result.json").exists() or (directory / "local-result.json").exists()):
        raise ControlError("Only the single captured, failed numeric-pilot response is supported.")
    captures = list((directory / "numeric-responses").glob("*.json"))
    summaries = list((directory / "responses").glob("*.json"))
    if len(captures) != 1 or len(summaries) != 1:
        raise ControlError("Exactly one response and numeric capture are required.")
    captured = read_json(captures[0])
    identity = {k: captured[k] for k in ("run", "operation", "attempt", "request_sha256", "epoch")}
    if (identity["run"] != study_id(root) or identity["attempt"] != 1
            or failure["operation"] != [identity["run"], identity["operation"]]
            or captures[0].name != identity["operation"] + "-1.json"
            or summaries[0].name != captures[0].name):
        raise ControlError("Captured operation or attempt differs.")
    target = None
    for batch in policy.batches(prepared, config):
        prefix = "validation-" + batch["cell"] + "-"
        suffix = identity["operation"][len(prefix):] if identity["operation"].startswith(prefix) else ""
        if (batch["split"] == "validation" and suffix.isdigit()
                and batch["start"] <= int(suffix) < batch["start"] + batch["rows"]):
            target, index = batch, int(suffix)
    if target is None or target["cell"] not in {policy.cell_key(*c) for c in policy.PILOT}:
        raise ControlError("Captured operation is not a frozen pilot row.")
    records, rows = evaluation.runner.partition(root, target["cell"], "validation")
    request = evaluation.runner.core.score_request(approval, config, records[index]["messages"], None)
    response = policy.reconstruct(captured["numeric"], config["model"])
    adjusted, _, annotation = policy.adjust(response, config["model"])
    summary = {"operation": identity["operation"], "attempt": 1, "request_sha256": digest(request),
               "summary": evaluation.response_summary(response, config["model"])}
    if identity["request_sha256"] != digest(request) or read_json(summaries[0]) != summary or not annotation["adjusted"]:
        raise ControlError("Raw response/request does not match the exact positive-value failure.")
    result = policy.numeric.positive_score(adjusted)
    result.pop("request_id")
    result.update(provider_request_id_unavailable=True, numeric_amendment=annotation, attempts=1)
    actual = (money(result["usage"]["input_tokens"]) * money(approval["rates"]["input_per_million"])
              + money(result["usage"]["output_tokens"]) * money(approval["rates"]["output_per_million"])) / 1000000
    bound = inference_bound(rows[index]["input_tokens"], config, approval)
    if actual > bound / config["request_attempts"]:
        raise ControlError("Captured usage exceeds the retained per-attempt allowance.")
    files = [path, root / "authorization.json", *captures, *summaries]
    files += [directory / name for name in ("worker-status.json", "submission.json", "worker.started",
                                           "submit.sbatch", "pilot-diagnostics.started", "failure.json",
                                           "failure-diagnostic.json")]
    return {"base": data, "old_review": old, "identity": identity, "request": request, "result": result,
            "actual_usd": str(actual), "reserved_usd": str(bound),
            "files": {str(p): file_hash(p) for p in files}}


def template(root, path):
    data = inputs(root, path)
    # One activation consumes a session; one replaces the failed pilot session.
    candidate = copy.deepcopy(data["base"][3])
    candidate["previous_storage_sha256"] = digest(candidate["storage"])
    candidate["storage"]["max_sessions"] += 2
    evaluation.validate_storage(candidate, data["base"][2], root)
    return {
        "schema": "sufficiency-scoring-amendment-review-v1", "stage": STAGE,
        "failed_review_path": str(path), "manifest": policy.manifest(root), "evidence_files": data["files"],
        "captured": data["identity"], "accepted_result": data["result"],
        "reported_usage_cost_usd": data["actual_usd"], "retained_reservation_usd": data["reserved_usd"],
        "previous_storage_sha256": digest(data["base"][3]), "candidate_storage": candidate,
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
        raise ControlError("Fresh exact amendment approval is required.")
    data = inputs(root, path)
    legacy.reviewed_expiry(review, data["base"])
    return data


def execute(root, review, directory):
    data = validate_review(root, review)
    config, approval, binding, storage, prepared, _ = data["base"]
    credit = min(money(review["remaining_credit_usd"]), money(storage["remaining_credit_usd"]),
                 money(approval["remaining_credit_usd"]))
    with closing(legacy.InspectionStore(binding, RequestBudget(100))) as store:
        store.authenticate()
        store.verify_account()
        ledger = SufficiencyLedger(store, binding, storage["storage"],
                                   remaining_credit=credit, access_expires=storage["expires_at"])
        ledger.bind(root, config)
        captured = data["identity"]
        run, name = captured["run"], captured["operation"]
        opkey, attemptkey, receiptkey = (ledger._key(run, name),
                                       ledger._key(run, name + ":1", "attempt"),
                                       ledger._key(run, name + ":1", "receipt"))
        job = {**data["old_review"]["evaluation"], "numeric_policy_sha256": digest(data["old_review"])}
        jobkey = ledger._key(run, "validate:" + job["job_label"], "sufficiency-evaluation-job")
        key = "sufficiency-amendment:" + run

        def snapshot():
            state, etag = ledger._root()
            rows = {k: store.get(k) for k in (opkey, attemptkey, receiptkey, jobkey, key, "run:" + run)}
            op, attempt, allocation = rows[opkey][0], rows[attemptkey][0], rows["run:" + run][0]
            if (state["schema"] != RECOVERY_SCHEMA or state["pending"] != [run, name] or state["breached"]
                    or state["deployment"] is not None or rows[receiptkey][0] is not None or rows[key][0] is not None
                    or rows[jobkey][0] != {"review": job, "epoch": captured["epoch"]}
                    or allocation is None or allocation["authorization"] != read_json(root / "authorization.json")
                    or allocation["scope"] != "pilot" or op is None or attempt is None
                    or op["status"] != "dispatched" or op["attempts"] != 1 or op["kind"] != "inference"
                    or op.get("epoch") != captured["epoch"]
                    or op.get("run") != run or op.get("name") != name or op.get("request") != data["request"]
                    or op["request_sha256"] != captured["request_sha256"]
                    or op["reserved"] != data["reserved_usd"]
                    or attempt.get("epoch") != captured["epoch"] or attempt.get("status") != "dispatched"
                    or attempt.get("request_sha256") != captured["request_sha256"]
                    or ledger.artifact(run, "seal") is not None):
                raise ControlError("Pending, receipt, allocation or original attempt changed.")
            return state, etag, rows

        before, _, original_rows = snapshot()
        if before["epoch"] != captured["epoch"]:
            raise ControlError("Another session intervened; fresh inspection/review is required.")
        with ledger.session(requests=lambda: 100):
            state, etag, rows = snapshot()
            if (rows != original_rows
                    or any(state[k] != v for k, v in before.items() if k not in ("epoch", "sessions", "io_reserved"))
                    or state["sessions"] != before["sessions"] + 1
                    or state["io_reserved"] != before["io_reserved"] + 100):
                raise ControlError("Authority changed during acquisition.")
            validate_review(root, review)
            future = review["manifest"]["future_schedule"]
            candidate = review["candidate_storage"]["storage"]
            projected = (money(state["total"]) - money(rows["run:" + run][0]["reserved"])
                         + money(estimate(prepared, config, approval)["full"]))
            if (state["io_reserved"] + future["requests"] > candidate["max_requests"]
                    or state["sessions"] + future["sessions"] > candidate["max_sessions"]
                    or future["max_session_requests"] > candidate["session_requests"]
                    or projected > money(config["total_limit_usd"])
                    or projected + money(config["credit_reserve_usd"]) > credit):
                raise ControlError("Complete future scope cannot fit; no cap or reservation may be reduced.")
            record = {"run": run, "manifest": review["manifest"], "review_sha256": digest(review),
                      "captured": captured, "accepted_result": data["result"],
                      "reported_usage_cost_usd": data["actual_usd"], "actual_complete": False,
                      "previous_operation_sha256": digest(rows[opkey][0]),
                      "original_attempt_sha256": digest(rows[attemptkey][0]),
                      "historical_reservations_released": False}
            operation = {**rows[opkey][0], "status": "succeeded", "result": data["result"],
                         "actual_usd": data["actual_usd"], "actual_complete": False,
                         "amendment_sha256": digest(record)}
            fence = {"schema": "sufficiency-amendment-receipt-fence-v1", "request_sha256": None,
                     "original_request_sha256": captured["request_sha256"], "amendment_sha256": digest(record),
                     "consumable": False, "provider_request_id_unavailable": True}
            result = {"schema": "sufficiency-amendment-result-v1", "stage": STAGE,
                      "review_sha256": digest(review), "record": record,
                      "candidate_storage_sha256": digest(review["candidate_storage"]),
                      "model_calls": 0, "authorizes_continuation": False, "local_installation_required": True,
                      "projected_full_bound_usd": str(projected)}
            exclusive_json(directory / "previous-cloud-approval.json", storage)
            exclusive_json(directory / "new-cloud-approval.json", review["candidate_storage"])
            state.update(schema=SCHEMA, storage=candidate, pending=None, amendment_sha256=digest(record))
            ledger._write(state, etag, [
                (opkey, operation, rows[opkey][1]), (receiptkey, fence, None), (key, record, None),
                ("sufficiency-amendment-receipt:" + digest(review), result, None),
            ])
            exclusive_json(directory / "local-result.json", result)
    result["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", result)
    return result


def install(root, path):
    """Local only; require the confirmed worker result and preserve both candidates."""
    review = read_json(path)
    directory = root / "jobs" / STAGE
    result = read_json(directory / "result.json")
    local = {k: v for k, v in result.items() if k != "storage_requests_used"}
    status = read_json(directory / "worker-status.json")
    submission = read_json(directory / "submission.json")
    if (local != read_json(directory / "local-result.json") or result["review_sha256"] != digest(review)
            or result["candidate_storage_sha256"] != digest(review["candidate_storage"])
            or result["record"]["manifest"] != policy.manifest(root)
            or result["record"]["manifest"] != review["manifest"]
            or result["record"]["review_sha256"] != digest(review)
            or result["record"]["captured"] != review["captured"]
            or result["record"]["accepted_result"] != review["accepted_result"]
            or result["model_calls"] != 0 or result["authorizes_continuation"] is not False
            or type(result["storage_requests_used"]) is not int or not 0 <= result["storage_requests_used"] <= 100
            or status.get("status") != "succeeded" or status.get("stage") != STAGE
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or status["job_id"] != submission.get("job_id") or submission.get("stage") != STAGE
            or submission.get("status") != "submitted" or submission.get("amendment_approved") is not True
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or submission.get("amendment_review") != {
                "review_path": str(path), "review_sha256": file_hash(path),
                "implementation_sha256": policy.implementation_hash()}
            or read_json(directory / "worker.started") != {"job_id": status.get("job_id")}
            or read_json(directory / "amendment.started") != {"review_sha256": digest(review)}
            or (directory / "failure.json").exists()):
        raise ControlError("Only a confirmed, unchanged activation receipt may be installed.")
    from cloud_control import CONTROL
    target = CONTROL / "cloud-approval.json"
    old, new = (read_json(directory / name) for name in ("previous-cloud-approval.json", "new-cloud-approval.json"))
    if (digest(old) != review["previous_storage_sha256"] or new != review["candidate_storage"]
            or read_json(target) not in (old, new)):
        raise ControlError("Installed permission differs from the preserved candidate/backup.")
    marker = root / "scoring-amendment.json"
    if marker.exists() and read_json(marker) != result["record"]:
        raise ControlError("Different amendment already installed.")
    write_json(target, new)
    write_json(marker, result["record"])
    write_json(directory / "installation.json", {"review_sha256": digest(review), "cloud_access": False})
    return {"cloud_access": False, "installed": True, "authorizes_continuation": False}

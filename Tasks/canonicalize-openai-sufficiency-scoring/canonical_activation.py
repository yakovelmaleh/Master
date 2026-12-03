"""One conditional v1-to-v2 transition, with no model client or new sample."""

import copy
from contextlib import closing
import re

import canonical_policy as policy
import canonical_runtime as runtime
from amended_ledger import AmendedLedger
from cloud_control import ControlError, ROOT, RequestBudget
from cost_control import estimate, inference_bound, money
from protocol import digest, external_path, file_hash, read_json, write_json

previous = policy.previous
evaluation = previous.evaluation
legacy = runtime.legacy
exclusive_json = evaluation.exclusive_json
STAGE = "canonicalize-scoring"
CHECKS = (
    "workers_stopped_and_failed_job_reviewed",
    "canonical_top_pair_and_absolute_0_0001_consistency_rule_approved",
    "experimental_rule_not_provider_supported",
    "same_policy_for_remaining_validation_and_test",
    "accept_exact_saved_response_no_new_sample_or_score_selection",
    "raw_evidence_and_unavailable_provider_id_retained",
    "all_history_quarantine_reservations_and_counters_retained",
    "old_runners_fenced_and_session_only_extension_reviewed",
    "current_credit_coverage_rates_and_spending_protection_verified",
    "storage_only_no_automatic_installation_or_continuation",
)


def inputs(root, path):
    base = evaluation.inputs(root, "validate")
    config, approval, binding, storage, prepared, _ = base
    old = read_json(path)
    record = policy.previous_runtime.installed(root)
    job = old["evaluation"]
    expected = policy.previous_runtime.template(root, old["stage"], job["job_label"], old["batch"])
    mutable = {"expires_at", "remaining_credit_usd", "execution_approved", "checks"}
    if (approval["scope"] != "pilot" or old["stage"] != "amended-validate"
            or set(old) != set(expected) or old["amendment_approved"] is not True
            or any(old[k] != v for k, v in expected.items() if k not in ("evaluation", "amendment_approved"))
            or set(job) != set(expected["evaluation"])
            or any(job[k] != v for k, v in expected["evaluation"].items() if k not in mutable)
            or job["execution_approved"] is not True or job["checks"] != {k: True for k in evaluation.CHECKS}):
        raise ControlError("Exact historical v1 pilot review is required; expired consent is evidence only.")
    directory = root / "jobs" / ("amended-validate-" + job["job_label"])
    status, submission, failure = (read_json(directory / n) for n in (
        "worker-status.json", "submission.json", "failure-diagnostic.json"))
    job_id = status.get("job_id")
    if (type(job_id) is not str or not job_id.isdigit() or status.get("status") != "failed"
            or status.get("error_type") != "CalledProcessError" or status.get("cloud_access") is not True
            or submission.get("schema") != "openai-sufficiency-cluster-job-v1"
            or submission.get("status") != "submitted" or submission.get("job_id") != job_id
            or submission.get("stage") != old["stage"] or submission.get("job_label") != job["job_label"]
            or submission.get("study_sha256") != job["study_sha256"] or submission.get("cloud_access") is not True
            or submission.get("amendment_approved") is not True
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or submission.get("amendment_review") != {
                "review_path": str(path), "review_sha256": file_hash(path),
                "implementation_sha256": previous.implementation_hash()}
            or read_json(directory / "worker.started") != {"job_id": job_id}
            or read_json(directory / "amendment.started") != {"review_sha256": digest(old)}
            or read_json(directory / "failure.json") != {
                "error_type": "ControlError", "cloud_access_may_have_occurred": True}
            or failure.get("phase") != "sdk" or failure.get("reason") != "unclassified_error"
            or failure.get("http_status") is not None
            or (directory / "result.json").exists() or (directory / "local-result.json").exists()):
        raise ControlError("The exact failed v1 worker/submission evidence is required.")
    active = failure["operation"]
    if not isinstance(active, list) or len(active) != 2 or active[0] != job["run"]:
        raise ControlError("Failure operation identity differs.")
    batch = old["batch"]
    records, rows = evaluation.runner.partition(root, batch["cell"], "validation")
    captures = sorted((directory / "numeric-responses").glob("*.json"))
    if (not 1 <= len(captures) <= batch["rows"] or type(failure["model_requests"]) is not int
            or len(captures) != failure["model_requests"]):
        raise ControlError("Only bounded, single-attempt capture coverage is supported.")
    files = [path, root / "authorization.json", root / "scoring-amendment.json"]
    files += [directory / n for n in ("worker-status.json", "submission.json", "worker.started",
                                      "submit.sbatch", "amendment.started", "failure.json", "failure-diagnostic.json")]
    indices, epochs, selected = [], set(), None
    for path in captures:
        captured = read_json(path)
        identity = {k: captured[k] for k in ("run", "operation", "attempt", "request_sha256", "epoch")}
        match = re.fullmatch(re.escape("validation-" + batch["cell"] + "-") + r"(0|[1-9][0-9]*)", identity["operation"])
        if (match is None or identity["run"] != job["run"] or identity["attempt"] != 1
                or path.name != identity["operation"] + "-1.json"):
            raise ControlError("Capture identity differs.")
        index = int(match.group(1))
        if not batch["start"] <= index < batch["start"] + batch["rows"]:
            raise ControlError("Capture is outside the immutable reviewed batch.")
        request = evaluation.runner.core.score_request(approval, config, records[index]["messages"], None)
        if digest(request) != identity["request_sha256"]:
            raise ControlError("Captured request differs from the frozen source.")
        response = previous.reconstruct(captured["numeric"], config["model"])
        adjustment, summary = directory / "adjustments" / path.name, directory / "responses" / path.name
        if identity["operation"] == active[1]:
            try:
                previous.adjust(response, config["model"])
            except ControlError as error:
                if str(error) != "Conflicting original class values; normalization is forbidden.":
                    raise
            else:
                raise ControlError("The failed capture must reproduce the original duplicate guard.")
            if selected is not None or adjustment.exists() or summary.exists():
                raise ControlError("Failed capture already has scoring evidence or is duplicated.")
            adjusted, _, annotation = policy.adjust(response, config["model"])
            result = previous.numeric.positive_score(adjusted)
            result.pop("request_id")
            result.update(attempts=1, provider_request_id_unavailable=True, numeric_amendment=annotation)
            actual = (money(result["usage"]["input_tokens"]) * money(approval["rates"]["input_per_million"])
                      + money(result["usage"]["output_tokens"]) * money(approval["rates"]["output_per_million"])) / 1000000
            bound = inference_bound(rows[index]["input_tokens"], config, approval)
            if actual > bound / config["request_attempts"]:
                raise ControlError("Captured usage exceeds the retained per-attempt bound.")
            selected = {"identity": identity, "request": request, "result": result,
                        "actual_usd": str(actual), "reserved_usd": str(bound), "index": index}
        else:
            adjusted, _, annotation = previous.adjust(response, config["model"])
            _, _, canonical = policy.adjust(response, config["model"])
            if canonical["score"] != annotation["score"]:
                raise ControlError("Canonical scoring would change an earlier saved response.")
            if (read_json(adjustment) != {**identity, "amendment_sha256": digest(record),
                                          "raw_file_sha256": file_hash(path), **annotation}
                    or read_json(summary) != {
                        "operation": identity["operation"], "attempt": 1, "request_sha256": digest(request),
                        "summary": evaluation.response_summary(adjusted, config["model"])}):
                raise ControlError("Preceding local response evidence changed.")
            files += [adjustment, summary]
        indices.append(index)
        epochs.add(identity["epoch"])
        files.append(path)
    if (selected is None or len(epochs) != 1 or sorted(indices) != list(range(min(indices), selected["index"] + 1))
            or len(list((directory / "adjustments").glob("*.json"))) != len(captures) - 1
            or len(list((directory / "responses").glob("*.json"))) != len(captures) - 1):
        raise ControlError("Failed capture must be the unique final response in the contiguous batch suffix.")
    return {**selected, "base": base, "old_review": old, "previous_amendment": record,
            "files": {str(p): file_hash(p) for p in files}}


def template(root, path):
    data = inputs(root, path)
    candidate = copy.deepcopy(data["base"][3])
    candidate["previous_storage_sha256"] = digest(candidate["storage"])
    candidate["storage"]["max_sessions"] += 2
    evaluation.validate_storage(candidate, data["base"][2], root)
    return {"schema": "sufficiency-canonical-activation-review-v2", "stage": STAGE,
            "failed_review_path": str(path), "manifest": policy.manifest(root), "evidence_files": data["files"],
            "previous_amendment_sha256": digest(data["previous_amendment"]),
            "captured": data["identity"], "accepted_result": data["result"],
            "reported_usage_cost_usd": data["actual_usd"], "retained_reservation_usd": data["reserved_usd"],
            "previous_storage_sha256": digest(data["base"][3]), "candidate_storage": candidate,
            "storage_request_limit": 100, "storage_sessions": 1, "token_acquisitions": 2, "model_calls": 0,
            "remaining_credit_usd": "0", "expires_at": "", "execution_approved": False,
            "checks": {k: False for k in CHECKS}}


def validate_review(root, review):
    path = external_path(review["failed_review_path"])
    expected = template(root, path)
    mutable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected) or any(review[k] != v for k, v in expected.items() if k not in mutable)
            or review["execution_approved"] is not True or review["checks"] != {k: True for k in CHECKS}):
        raise ControlError("Fresh canonical activation approval is required.")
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
        ledger = AmendedLedger(store, binding, storage["storage"],
                               remaining_credit=credit, access_expires=storage["expires_at"])
        ledger.bind(root, config)
        ledger.amendment = data["previous_amendment"]
        captured = data["identity"]
        run, name = captured["run"], captured["operation"]
        opkey, attemptkey, receiptkey = (ledger._key(run, name), ledger._key(run, name + ":1", "attempt"),
                                       ledger._key(run, name + ":1", "receipt"))
        old = data["old_review"]
        job = {**old["evaluation"], **{k: old[k] for k in (
            "storage_request_limit", "max_predictions", "max_model_requests")},
            "amendment_review_sha256": digest(old)}
        jobkey = ledger._key(run, "validate:" + job["job_label"], "sufficiency-evaluation-job")
        key = "sufficiency-canonical-amendment:" + run

        def snapshot():
            state, etag = ledger._root()
            rows = {k: store.get(k) for k in (opkey, attemptkey, receiptkey, jobkey, key, "run:" + run)}
            op, attempt, allocation = rows[opkey][0], rows[attemptkey][0], rows["run:" + run][0]
            if (state["pending"] != [run, name] or state["breached"] or state["deployment"] is not None
                    or rows[receiptkey][0] is not None or rows[key][0] is not None
                    or rows[jobkey][0] != {"review": job, "epoch": captured["epoch"]}
                    or allocation is None or allocation["authorization"] != read_json(root / "authorization.json")
                    or allocation["scope"] != "pilot" or op is None or attempt is None
                    or op["status"] != "dispatched" or op["attempts"] != 1 or op["kind"] != "inference"
                    or op.get("epoch") != captured["epoch"] or op.get("run") != run or op.get("name") != name
                    or op.get("request") != data["request"] or op["request_sha256"] != captured["request_sha256"]
                    or op["reserved"] != data["reserved_usd"]
                    or attempt != {"status": "dispatched", "epoch": captured["epoch"],
                                   "request_sha256": captured["request_sha256"]}
                    or ledger.artifact(run, "seal") is not None):
                raise ControlError("Current pending/attempt/receipt/allocation differs from the reviewed failure.")
            return state, etag, rows

        before, _, original = snapshot()
        if before["epoch"] != captured["epoch"]:
            raise ControlError("An intervening authority session requires a fresh inspection/review.")
        with ledger.session(requests=lambda: 100):
            state, etag, rows = snapshot()
            if (rows != original or any(state[k] != v for k, v in before.items()
                                       if k not in ("epoch", "sessions", "io_reserved"))
                    or state["sessions"] != before["sessions"] + 1 or state["io_reserved"] != before["io_reserved"] + 100):
                raise ControlError("Authority changed during acquisition.")
            validate_review(root, review)
            future, candidate = review["manifest"]["future_schedule"], review["candidate_storage"]["storage"]
            projected = money(state["total"]) - money(rows["run:" + run][0]["reserved"]) + money(
                estimate(prepared, config, approval)["full"])
            if (state["io_reserved"] + future["requests"] > candidate["max_requests"]
                    or state["sessions"] + future["sessions"] > candidate["max_sessions"]
                    or future["max_session_requests"] > candidate["session_requests"]
                    or projected > money(config["total_limit_usd"])
                    or projected + money(config["credit_reserve_usd"]) > credit):
                raise ControlError("Full future scope cannot fit without changing reviewed bounds.")
            record = {"run": run, "manifest": review["manifest"], "previous_amendment": data["previous_amendment"],
                      "review_sha256": digest(review), "captured": captured, "accepted_result": data["result"],
                      "reported_usage_cost_usd": data["actual_usd"], "actual_complete": False,
                      "previous_operation_sha256": digest(rows[opkey][0]),
                      "original_attempt_sha256": digest(rows[attemptkey][0]),
                      "historical_reservations_released": False}
            operation = {**rows[opkey][0], "status": "succeeded", "result": data["result"],
                         "actual_usd": data["actual_usd"], "actual_complete": False,
                         "canonical_amendment_sha256": digest(record)}
            fence = {"schema": "sufficiency-canonical-receipt-fence-v2", "request_sha256": None,
                     "original_request_sha256": captured["request_sha256"], "amendment_sha256": digest(record),
                     "consumable": False, "provider_request_id_unavailable": True}
            result = {"schema": "sufficiency-canonical-activation-result-v2", "stage": STAGE,
                      "review_sha256": digest(review), "record": record,
                      "candidate_storage_sha256": digest(review["candidate_storage"]),
                      "model_calls": 0, "authorizes_continuation": False, "local_installation_required": True,
                      "projected_full_bound_usd": str(projected)}
            for filename, value in (("previous-cloud-approval.json", storage),
                                    ("new-cloud-approval.json", review["candidate_storage"]),
                                    ("previous-scoring-amendment.json", data["previous_amendment"])):
                exclusive_json(directory / filename, value)
            state.update(schema=runtime.SCHEMA, storage=candidate, pending=None, canonical_amendment_sha256=digest(record))
            legacy.reviewed_expiry(review, data["base"])
            ledger._write(state, etag, [
                (opkey, operation, rows[opkey][1]), (receiptkey, fence, None), (key, record, None),
                ("sufficiency-canonical-receipt:" + digest(review), result, None)])
            exclusive_json(directory / "local-result.json", result)
    result["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", result)
    return result


def install(root, path):
    review = read_json(path)
    directory = root / "jobs" / STAGE
    result = read_json(directory / "result.json")
    status, submission = read_json(directory / "worker-status.json"), read_json(directory / "submission.json")
    old = read_json(directory / "previous-scoring-amendment.json")
    if ({k: v for k, v in result.items() if k != "storage_requests_used"} != read_json(directory / "local-result.json")
            or result["review_sha256"] != digest(review) or result["record"]["review_sha256"] != digest(review)
            or result["record"]["manifest"] != policy.manifest(root) or result["record"]["manifest"] != review["manifest"]
            or result["record"]["captured"] != review["captured"] or result["record"]["accepted_result"] != review["accepted_result"]
            or result["record"]["previous_amendment"] != old or digest(old) != review["previous_amendment_sha256"]
            or result["candidate_storage_sha256"] != digest(review["candidate_storage"])
            or result["model_calls"] != 0 or result["authorizes_continuation"] is not False
            or type(result["storage_requests_used"]) is not int or not 0 <= result["storage_requests_used"] <= 100
            or status.get("status") != "succeeded" or status.get("stage") != STAGE
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or submission.get("job_id") != status["job_id"] or submission.get("stage") != STAGE
            or submission.get("status") != "submitted" or submission.get("canonical_approved") is not True
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or submission.get("canonical_review") != {
                "review_path": str(path), "review_sha256": file_hash(path), "implementation_sha256": policy.implementation_hash()}
            or read_json(directory / "worker.started") != {"job_id": status["job_id"]}
            or read_json(directory / "canonical.started") != {"review_sha256": digest(review)}
            or (directory / "failure.json").exists()):
        raise ControlError("Confirmed exact canonical activation evidence is required.")
    from cloud_control import CONTROL
    target, marker = CONTROL / "cloud-approval.json", root / "scoring-amendment.json"
    old_storage, new_storage = (read_json(directory / n) for n in ("previous-cloud-approval.json", "new-cloud-approval.json"))
    if (digest(old_storage) != review["previous_storage_sha256"] or new_storage != review["candidate_storage"]
            or read_json(target) not in (old_storage, new_storage) or read_json(marker) not in (old, result["record"])):
        raise ControlError("Local permissions/policy differ from the preserved originals and candidates.")
    write_json(target, new_storage)
    write_json(marker, result["record"])
    write_json(directory / "installation.json", {"review_sha256": digest(review), "cloud_access": False})
    return {"cloud_access": False, "installed": True, "authorizes_continuation": False}

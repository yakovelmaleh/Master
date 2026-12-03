"""All remaining scientific stages use one installed, cloud-bound amendment."""

from contextlib import ExitStack
import time
from types import SimpleNamespace as NS

import amendment_policy as policy
from amended_ledger import AmendedLedger
from cloud_control import ControlError, RequestBudget
from cost_control import money
from protocol import digest, external_path, file_hash, read_json, write_json

evaluation = policy.evaluation
legacy = policy.numeric_runner.policy
exclusive_json = evaluation.exclusive_json
STAGES = tuple("amended-" + stage for stage in evaluation.STAGES)


def installed(root):
    value = read_json(root / "scoring-amendment.json")
    if value["manifest"] != policy.manifest(root):
        raise ControlError("Installed amendment/source/preparation changed.")
    return value


def template(root, stage, label, batch=None, approval_path=None):
    original = stage.removeprefix("amended-")
    if stage not in STAGES:
        raise ControlError("Unknown amended stage.")
    record = installed(root)
    config, approval, _, _, prepared, _ = evaluation.inputs(root, original, approval_path)
    if original == "preflight" and approval["scope"] != "full":
        raise ControlError("Amended preflight is only for reviewed full-scope expansion.")
    if original in ("validate", "test"):
        split = "validation" if original == "validate" else "test"
        cells = {policy.cell_key(*c) for c in (policy.PILOT if approval["scope"] == "pilot" else policy.CELLS)}
        if batch is None or batch["split"] != split or batch["cell"] not in cells:
            raise ControlError("Exact reviewed split/cell/start/rows are required.")
        limit = policy.batch_limit(prepared, config, batch)
    elif batch is not None:
        raise ControlError("This stage cannot predict.")
    else:
        limit = policy.control_requests(original, prepared, config)
    return {
        "schema": "sufficiency-amended-job-review-v1", "stage": stage,
        "amendment_sha256": digest(record), "batch": batch,
        "max_predictions": batch["rows"] if batch else 0,
        "max_model_requests": batch["rows"] * config["request_attempts"] if batch else 0,
        "storage_request_limit": limit, "amendment_approved": False,
        "evaluation": evaluation.template(root, original, label, approval_path),
    }


def validate_review(root, review):
    job = review["evaluation"]
    data = evaluation.validate_review(root, job)
    path = external_path(job["model_review_path"]) if job["stage"] == "preflight" else None
    expected = template(root, review["stage"], job["job_label"], review["batch"], path)
    if (set(review) != set(expected) or review["amendment_approved"] is not True
            or any(review[k] != v for k, v in expected.items() if k not in ("evaluation", "amendment_approved"))):
        raise ControlError("Separate amended-stage consent is required.")
    return data


class Backend(evaluation.EvaluationBackend):
    def __init__(self, client, http, credential, approval, config, examples, ledger, directory):
        def create(**kwargs):
            identity = dict(ledger.captured)
            if ledger.active != (identity["run"], identity["operation"]) or identity["epoch"] != ledger.owner:
                raise ControlError("Captured attempt no longer owns dispatch.")
            path = directory / "numeric-responses" / f"{identity['operation']}-{identity['attempt']}.json"
            if path.exists():
                raise ControlError("Numeric capture already exists; no repeat call.")
            response = client.chat.completions.create(**kwargs)
            policy.numeric.capture_response(
                response, config["model"],
                lambda raw: exclusive_json(path, {**identity, "numeric": raw}),
            )
            adjusted, _, self.annotation = policy.adjust(response, config["model"])
            exclusive_json(directory / "adjustments" / path.name, {
                **identity, "amendment_sha256": digest(ledger.amendment),
                "raw_file_sha256": file_hash(path), **self.annotation,
            })
            return adjusted

        wrapped = NS(chat=NS(completions=NS(create=create)), models=client.models)
        super().__init__(wrapped, http, credential, approval, config, examples, ledger, directory)

    def predict(self, deployment, messages):
        result = super().predict(deployment, messages)
        return {**result, "numeric_amendment": self.annotation,
                "amendment_sha256": digest(self.ledger.amendment)}


def execute(root, review, directory):
    config, approval, binding, storage, prepared, _ = validate_review(root, review)
    stage, record = review["evaluation"]["stage"], installed(root)
    batch = review["batch"]
    job = {**review["evaluation"], "storage_request_limit": review["storage_request_limit"],
           "max_predictions": review["max_predictions"], "max_model_requests": review["max_model_requests"],
           "amendment_review_sha256": digest(review)}
    for name in ("responses", "numeric-responses", "adjustments"):
        (directory / name).mkdir()
    examples = evaluation.demonstrations(root)
    network = stage in ("preflight", "validate", "test")
    with ExitStack() as stack:
        store = legacy.InspectionStore(binding, RequestBudget(job["storage_request_limit"]))
        stack.callback(store.close)
        store.authenticate()
        token, backend = None, None
        if network:
            from azure.identity import AzureCliCredential
            from openai import OpenAI
            import httpx
            with AzureCliCredential(process_timeout=60) as credential:
                token = credential.get_token("https://cognitiveservices.azure.com/.default")
            if token.expires_on <= time.time() + 300:
                raise ControlError("Model token lifetime too short before lease acquisition.")

        def cached_token():
            if token is None or token.expires_on <= time.time() + 120:
                raise ControlError("Model token unavailable/expiring; no refresh under lease.")
            return token.token

        store.verify_account()
        ledger = AmendedLedger(store, binding, storage["storage"],
                               remaining_credit=min(money(storage["remaining_credit_usd"]),
                                                    money(job["remaining_credit_usd"])),
                               access_expires=storage["expires_at"])
        ledger.bind(root, config)
        ledger.root, ledger.amendment, ledger.target = root, record, batch
        ledger.review, ledger.approval, ledger.prepared = job, approval, prepared
        ledger.cells = {policy.cell_key(*c) for c in (policy.PILOT if approval["scope"] == "pilot" else policy.CELLS)}
        ledger.batch, ledger.seen, ledger.check_model_token = None, set(), cached_token
        if network:
            client = OpenAI(base_url=approval["endpoint"].rstrip("/") + "/openai/v1/",
                            api_key=cached_token, max_retries=0, timeout=60)
            stack.callback(client.close)
            http = httpx.Client(timeout=60, follow_redirects=False)
            stack.callback(http.close)
            backend = Backend(client, http, store.credential, approval, config, examples, ledger, directory)
        with ledger.session(requests=lambda: job["storage_request_limit"]):
            key = evaluation.claim_job(ledger, job)
            if stage == "preflight":
                evaluation.runner.core.preflight(root, config, approval, ledger, backend)
                outcome = {"authorized_scope": approval["scope"]}
            else:
                authorization = evaluation.runner.core.authorized(root, config, ledger)
                if authorization["approval"] != approval:
                    raise ControlError("Cloud authorization differs from this amended job.")
                if stage == "seal":
                    evaluation.runner.core.seal(root, ledger)
                    outcome = {"sealed": True}
                elif stage == "report":
                    evaluation.runner.report(root, ledger)
                    # Preserve prior explicit replacement annotations without recomputing metrics.
                    import sys
                    sys.path.insert(0, str(policy.TASK.parent / "resolve-openai-sufficiency-pilot-retry"))
                    import pilot_resolution
                    pilot_resolution.previous.annotate_report(root)
                    pilot_resolution.annotate_report(root)
                    outcome = read_json(root / "llm_report.json")
                    adjustments = [
                        {"operation": op["name"], "annotation": op["result"]["numeric_amendment"]}
                        for op in ledger.report_operations
                        if op.get("result", {}).get("numeric_amendment", {}).get("adjusted") is True
                    ]
                    output = root / "numeric-adjustments.json"
                    write_json(output, adjustments)
                    outcome["scoring_amendment"] = record
                    outcome["protocol_amended"] = True
                    outcome["method"] += "+experimental-common-offset-v1"
                    outcome["numeric_adjustments"] = {"count": len(adjustments), "sha256": file_hash(output)}
                    outcome["limitations"].append(
                        "Experimental epsilon 0.0001 common-offset policy; not a verified provider tolerance "
                        "or a confirmed explanation of positive values. Raw evidence retained; no calibrated probabilities."
                    )
                    write_json(root / "llm_report.json", outcome)
                else:
                    outcome = evaluation.runner.evaluate(
                        root, config, ledger, backend, "validation" if stage == "validate" else "test")
                    if (outcome.get("cell") != batch["cell"] or outcome.get("batch_start") != batch["start"]
                            or outcome.get("batch_rows") != batch["rows"]):
                        raise ControlError("The authoritative completion differs from the reviewed batch.")
            result = {"schema": "sufficiency-amended-job-result-v1", "stage": review["stage"],
                      "review_sha256": digest(review), "amendment_sha256": digest(record),
                      "model_requests": backend.calls if backend else 0, "result": outcome,
                      "authorizes_continuation": False}
            ledger.renew()
            state, etag = ledger._root()
            grant, grant_etag = store.get(key)
            if grant != {"review": job, "epoch": ledger.owner}:
                raise ControlError("Stage grant changed.")
            ledger._write(state, etag, [(key, {**grant, "result": result}, grant_etag)])
            exclusive_json(directory / "local-result.json", result)
    result["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", result)
    return result

"""One separately reviewed stage under the canonical-pair authority."""

from contextlib import ExitStack, contextmanager
import sys
import time
from types import SimpleNamespace as NS

import canonical_policy as policy
from amended_ledger import AmendedLedger
from cloud_control import ControlError, ROOT, RequestBudget
from cost_control import money
from protocol import digest, external_path, file_hash, read_json, write_json

previous = policy.previous
evaluation = previous.evaluation
legacy = previous.numeric_runner.policy
exclusive_json = evaluation.exclusive_json
SCHEMA = "azure-table-control-sufficiency-canonical-v2"
STAGES = tuple("canonical-" + s for s in evaluation.STAGES)


class Ledger(AmendedLedger):
    @contextmanager
    def session(self, *, requests):
        with super().session(requests=requests):
            # The immutable predecessor is also embedded in the current record.
            # Check its retained cloud row once under the lease, not per attempt.
            if self.store.get("sufficiency-amendment:" + self.run)[0] != self.amendment["previous_amendment"]:
                raise ControlError("Retained predecessor record changed.")
            yield self

    def _root(self):
        state, etag = self.store.get(ROOT)
        record = self.amendment
        old = record["previous_amendment"]
        if (state is None or state.get("schema") != SCHEMA or state.get("authority") != digest(self.binding)
                or state.get("storage") != self.plan or record["run"] != self.run
                or state.get("canonical_amendment_sha256") != digest(record)
                or state.get("amendment_sha256") != digest(old)
                or self.store.get("sufficiency-canonical-amendment:" + self.run)[0] != record):
            raise ControlError("Canonical authority or preserved predecessor differs.")
        recovery = self.store.get("inference-recovery:" + state["inference_recovery"])[0]
        if (recovery is None or digest(recovery) != state["inference_recovery"]
                or recovery["authority_sha256"] != digest(self.binding)
                or digest(state.get("quarantine")) != recovery["training_quarantine_sha256"]
                or (state.get("quarantine") and state["training"] != state["quarantine"]["operation"])
                or self.run == recovery["run"]):
            raise ControlError("Original recovery/quarantine changed.")
        return state, etag

    def require_capacity(self, envelope):
        # Retain historical v1 completion under the approved policy lineage;
        # remaining stages use v2 without rewriting earlier scores or artifacts.
        for cell in previous.PILOT:
            key = previous.cell_key(*cell)
            value = self.artifact(self.run, "validation-" + key)
            allowed = (digest(self.amendment["manifest"]), digest(self.amendment["previous_amendment"]["manifest"]))
            if value is None or value.get("amendment_sha256") not in allowed:
                raise ControlError("Verified pilot policy lineage is required.")
        return self._remaining_capacity()

    def _remaining_capacity(self):
        if self.review["stage"] != "preflight" or self.approval["scope"] != "full":
            raise ControlError("Only full preflight may deduct completed pilot work.")
        smoke = {"study_sha256": self.study_hash, "base_deployment": self.approval["base_deployment"]}
        if self.artifact(self.run, "smoke") != smoke or read_json(self.root / "smoke.json") != smoke:
            raise ControlError("Matching completed smoke is required.")
        for cell in previous.PILOT:
            key = previous.cell_key(*cell)
            value = self.artifact(self.run, "validation-" + key)
            directory = self.root / "validation" / key
            scores = read_json(directory / "scores.json")
            _, rows = evaluation.runner.partition(self.root, key, "validation")
            if (value != read_json(directory / "validation.json")
                    or value["scores_sha256"] != file_hash(directory / "scores.json")
                    or [(r["row_id"], r["label"]) for r in rows] != [(r["row_id"], r["label"]) for r in scores]):
                raise ControlError("Pilot score coverage differs.")
            combined = []
            for batch in previous.batches(self.prepared, self.config):
                if batch["split"] != "validation" or batch["cell"] != key:
                    continue
                marker = self.artifact(self.run, f"batch-validation-{key}-{batch['start']}")
                path = self.root / "batches/validation" / key / f"{batch['start']}.json"
                if (marker is None or marker["start"] != batch["start"] or marker["rows"] != batch["rows"]
                        or marker["scores_sha256"] != file_hash(path)):
                    raise ControlError("Pilot batch proof differs.")
                combined.extend(read_json(path))
            if combined != scores:
                raise ControlError("Pilot batch and cell evidence differ.")
        # Preserve the original authority capacity gate after checking both policy generations.
        evaluation.EvaluationLedger.require_capacity(self, previous.schedule(self.prepared, self.config, after_pilot=True))


def installed(root):
    record = read_json(root / "scoring-amendment.json")
    if (record["manifest"] != policy.manifest(root)
            or record["previous_amendment"]["manifest"] != previous.manifest(root)):
        raise ControlError("Installed canonical policy/source or predecessor changed.")
    return record


def template(root, stage, label, batch=None, approval_path=None):
    if stage not in STAGES:
        raise ControlError("Unknown canonical stage.")
    original = stage.removeprefix("canonical-")
    record = installed(root)
    config, approval, _, _, prepared, _ = evaluation.inputs(root, original, approval_path)
    if original == "preflight" and approval["scope"] != "full":
        raise ControlError("Only reviewed full-scope expansion is supported.")
    if original in ("validate", "test"):
        cells = {previous.cell_key(*c) for c in (previous.PILOT if approval["scope"] == "pilot" else previous.CELLS)}
        if batch is None or batch["split"] != ("validation" if original == "validate" else "test") or batch["cell"] not in cells:
            raise ControlError("Exact reviewed batch identity is required.")
        limit = previous.batch_limit(prepared, config, batch)
    elif batch is not None:
        raise ControlError("This stage cannot predict.")
    else:
        limit = previous.control_requests(original, prepared, config)
    return {"schema": "sufficiency-canonical-job-review-v2", "stage": stage,
            "amendment_sha256": digest(record), "batch": batch,
            "max_predictions": batch["rows"] if batch else 0,
            "max_model_requests": batch["rows"] * config["request_attempts"] if batch else 0,
            "storage_request_limit": limit, "canonical_policy_approved": False,
            "evaluation": evaluation.template(root, original, label, approval_path)}


def validate_review(root, review):
    job = review["evaluation"]
    data = evaluation.validate_review(root, job)
    path = external_path(job["model_review_path"]) if job["stage"] == "preflight" else None
    expected = template(root, review["stage"], job["job_label"], review["batch"], path)
    if (set(review) != set(expected) or review["canonical_policy_approved"] is not True
            or any(review[k] != v for k, v in expected.items() if k not in ("evaluation", "canonical_policy_approved"))):
        raise ControlError("Separate exact canonical-stage approval is required.")
    return data


class Backend(evaluation.EvaluationBackend):
    def __init__(self, client, http, credential, approval, config, examples, ledger, directory):
        def create(**kwargs):
            identity = dict(ledger.captured)
            if ledger.active != (identity["run"], identity["operation"]) or identity["epoch"] != ledger.owner:
                raise ControlError("Canonical capture lacks its current dispatch.")
            path = directory / "numeric-responses" / f"{identity['operation']}-{identity['attempt']}.json"
            if path.exists():
                raise ControlError("Numeric capture already exists; no replay.")
            response = client.chat.completions.create(**kwargs)
            previous.numeric.capture_response(response, config["model"],
                                              lambda raw: exclusive_json(path, {**identity, "numeric": raw}))
            try:
                adjusted, _, self.annotation = policy.adjust(response, config["model"])
            except Exception:
                exclusive_json(directory / "canonical-policy-failure.json", {
                    **identity, "phase": "canonical_scoring", "raw_file_sha256": file_hash(path)})
                raise
            exclusive_json(directory / "adjustments" / path.name, {
                **identity, "amendment_sha256": digest(ledger.amendment),
                "raw_file_sha256": file_hash(path), **self.annotation})
            return adjusted
        super().__init__(NS(chat=NS(completions=NS(create=create)), models=client.models),
                         http, credential, approval, config, examples, ledger, directory)

    def predict(self, deployment, messages):
        result = super().predict(deployment, messages)
        return {**result, "numeric_amendment": self.annotation, "amendment_sha256": digest(self.ledger.amendment)}


def execute(root, review, directory):
    config, approval, binding, storage, prepared, _ = validate_review(root, review)
    stage, record, batch = review["evaluation"]["stage"], installed(root), review["batch"]
    job = {**review["evaluation"], **{k: review[k] for k in (
        "storage_request_limit", "max_predictions", "max_model_requests")},
        "canonical_review_sha256": digest(review)}
    for name in ("responses", "numeric-responses", "adjustments"):
        (directory / name).mkdir()
    examples = evaluation.demonstrations(root)
    with ExitStack() as stack:
        store = legacy.InspectionStore(binding, RequestBudget(job["storage_request_limit"]))
        stack.callback(store.close)
        store.authenticate()
        token, backend = None, None
        network = stage in ("preflight", "validate", "test")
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
        ledger = Ledger(store, binding, storage["storage"],
                        remaining_credit=min(money(storage["remaining_credit_usd"]), money(job["remaining_credit_usd"])),
                        access_expires=storage["expires_at"])
        ledger.bind(root, config)
        ledger.root, ledger.amendment, ledger.target = root, record, batch
        ledger.review, ledger.approval, ledger.prepared = job, approval, prepared
        ledger.cells = {previous.cell_key(*c) for c in (previous.PILOT if approval["scope"] == "pilot" else previous.CELLS)}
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
                if evaluation.runner.core.authorized(root, config, ledger)["approval"] != approval:
                    raise ControlError("Cloud authorization differs from this job.")
                if stage == "seal":
                    evaluation.runner.core.seal(root, ledger)
                    outcome = {"sealed": True}
                elif stage == "report":
                    evaluation.runner.report(root, ledger)
                    sys.path.insert(0, str(policy.TASK.parent / "resolve-openai-sufficiency-pilot-retry"))
                    import pilot_resolution
                    pilot_resolution.previous.annotate_report(root)
                    pilot_resolution.annotate_report(root)
                    outcome = read_json(root / "llm_report.json")
                    adjustments = [{"operation": op["name"], "annotation": op["result"]["numeric_amendment"]}
                                   for op in ledger.report_operations
                                   if (op.get("result") or {}).get("numeric_amendment", {}).get("adjusted") is True]
                    output = root / "numeric-adjustments.json"
                    write_json(output, adjustments)
                    outcome.update(scoring_amendment=record, protocol_amended=True,
                                   numeric_adjustments={"count": len(adjustments), "sha256": file_hash(output)})
                    outcome["method"] += "+experimental-canonical-top-pair-v2"
                    outcome["limitations"].append(
                        "Canonical top-list pair; experimental absolute generated/top tolerance 0.0001 and "
                        "positive limit 0.0001. Not provider-supported or calibrated; raw evidence retained. "
                        "Historical cached results retain their original/v1 provenance and are not rescored.")
                    write_json(root / "llm_report.json", outcome)
                else:
                    outcome = evaluation.runner.evaluate(root, config, ledger, backend,
                                                         "validation" if stage == "validate" else "test")
                    if any(outcome.get(k) != batch[v] for k, v in (
                        ("cell", "cell"), ("batch_start", "start"), ("batch_rows", "rows"))):
                        raise ControlError("Authoritative completion differs from the exact reviewed batch.")
            result = {"schema": "sufficiency-canonical-job-result-v2", "stage": review["stage"],
                      "review_sha256": digest(review), "amendment_sha256": digest(record),
                      "model_requests": backend.calls if backend else 0, "result": outcome,
                      "authorizes_continuation": False}
            ledger.renew()
            state, etag = ledger._root()
            grant, grant_etag = store.get(key)
            if grant != {"review": job, "epoch": ledger.owner}:
                raise ControlError("Canonical job grant changed.")
            ledger._write(state, etag, [(key, {**grant, "result": result}, grant_etag)])
            exclusive_json(directory / "local-result.json", result)
    result["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", result)
    return result

"""Opt-in single validation batch with exact numeric evidence before frozen scoring."""

from contextlib import ExitStack
import time
from types import SimpleNamespace as NS

import pilot_failure as policy

evaluation = policy.evaluation
numeric = policy.numeric


def template(root, label):
    return {
        "schema": "sufficiency-numeric-evaluation-review-v1", "stage": policy.NUMERIC,
        "helpers": policy.helper_hashes(), "evaluation": evaluation.template(root, "validate", label),
        "numeric_capture_approved": False,
    }


def validate_review(root, review):
    job = review["evaluation"]
    expected = template(root, job["job_label"])
    if (set(review) != set(expected) or review["schema"] != expected["schema"]
            or review["stage"] != expected["stage"] or review["helpers"] != expected["helpers"]
            or review["numeric_capture_approved"] is not True or job.get("stage") != "validate"):
        raise policy.ControlError("Numeric capture requires its own exact reviewed policy.")
    return evaluation.validate_review(root, job)


class NumericLedger(evaluation.EvaluationLedger):
    def begin(self, run, name, amount, kind, request, recovery=False):
        value = super().begin(run, name, amount, kind, request, recovery)
        self.request_identity = (run, name, policy.digest(request))
        return value

    def dispatch(self, run, name, attempts):
        if self.request_identity[:2] != (run, name):
            raise policy.ControlError("Numeric dispatch request changed.")
        number = super().dispatch(run, name, attempts)
        self.captured = {"run": run, "operation": name, "attempt": number,
                         "request_sha256": self.request_identity[2], "epoch": self.owner}
        return number


def capture_client(client, ledger, directory, model):
    def create(**kwargs):
        identity = dict(ledger.captured)
        if (ledger.active != (identity["run"], identity["operation"]) or identity["epoch"] != ledger.owner):
            raise policy.ControlError("Numeric capture needs a captured dispatched attempt.")
        path = directory / "numeric-responses" / f"{identity['operation']}-{identity['attempt']}.json"
        if path.exists():
            raise policy.ControlError("Numeric evidence exists; never repeat the request.")
        response = client.chat.completions.create(**kwargs)
        return numeric.capture_response(
            response, model, lambda value: numeric.exclusive_json(path, {**identity, "numeric": value}),
        )
    return NS(chat=NS(completions=NS(create=create)), models=client.models)


def execute(root, review, directory):
    config, approval, binding, storage, prepared, _ = validate_review(root, review)
    # Keep the new policy in the authoritative one-use job grant, not just local files.
    job = {**review["evaluation"], "numeric_policy_sha256": policy.digest(review)}
    (directory / "responses").mkdir()
    (directory / "numeric-responses").mkdir()
    examples = evaluation.demonstrations(root)
    with ExitStack() as stack:
        store = policy.InspectionStore(binding, policy.RequestBudget(job["storage_request_limit"]))
        stack.callback(store.close)
        store.authenticate()
        from azure.identity import AzureCliCredential
        from openai import OpenAI
        import httpx

        with AzureCliCredential(process_timeout=60) as credential:
            token = credential.get_token("https://cognitiveservices.azure.com/.default")
        if token.expires_on <= time.time() + 300:
            raise policy.ControlError("Model token lifetime too short; no lease or inference requested.")

        def cached_token():
            if token.expires_on <= time.time() + 120:
                raise policy.ControlError("Model token expiring; no refresh under lease.")
            return token.token

        store.verify_account()
        ledger = NumericLedger(
            store, binding, storage["storage"],
            remaining_credit=min(policy.money(storage["remaining_credit_usd"]),
                                 policy.money(job["remaining_credit_usd"])),
            access_expires=storage["expires_at"],
        )
        ledger.bind(root, config)
        ledger.review, ledger.approval, ledger.prepared = job, approval, prepared
        ledger.cells = {evaluation.cell_key(*cell) for cell in (
            evaluation.PILOT if approval["scope"] == "pilot" else evaluation.CELLS
        )}
        ledger.batch, ledger.seen, ledger.check_model_token = None, set(), cached_token
        client = OpenAI(base_url=approval["endpoint"].rstrip("/") + "/openai/v1/",
                        api_key=cached_token, max_retries=0, timeout=60)
        stack.callback(client.close)
        http = httpx.Client(timeout=60, follow_redirects=False)
        stack.callback(http.close)
        backend = evaluation.EvaluationBackend(
            capture_client(client, ledger, directory, config["model"]),
            http, store.credential, approval, config, examples, ledger, directory,
        )
        with ledger.session(requests=lambda: job["storage_request_limit"]):
            key = evaluation.claim_job(ledger, job)
            authorization = evaluation.runner.core.authorized(root, config, ledger)
            if authorization["approval"] != approval:
                raise policy.ControlError("Cloud authorization differs from numeric evaluation review.")
            result = evaluation.runner.evaluate(root, config, ledger, backend, "validation")
            value = {
                "schema": "sufficiency-numeric-evaluation-result-v1", "stage": policy.NUMERIC,
                "job_label": job["job_label"], "review_sha256": policy.digest(review),
                "result": result, "model_requests": backend.calls, "authorizes_continuation": False,
                "numeric_capture_enabled": True,
            }
            ledger.renew()
            state, etag = ledger._root()
            grant, grant_etag = store.get(key)
            if grant != {"review": job, "epoch": ledger.owner}:
                raise policy.ControlError("Numeric evaluation grant changed.")
            ledger._write(state, etag, [(key, {**grant, "result": value}, grant_etag)])
            policy.exclusive_json(directory / "local-result.json", value)
    value["storage_requests_used"] = store.budget.used
    return value

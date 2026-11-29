"""Reviewed session-only renewal and checkpoint-aware full-scope preflight."""

import argparse
from contextlib import ExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "run-openai-sufficiency-evaluation"))
import evaluation
from cloud_control import ControlError, RequestBudget, unexpired
from cost_control import control_requests, estimate, money
from inspection_auth import InspectionStore
from ledger import SufficiencyLedger
from protocol import PILOT, cell_key, checked_json, digest, external_path, file_hash, read_json, write_json
from renew_storage import validate as validate_storage
from sufficiency import demonstrations

STAGES = ("renew-sessions", "remaining-preflight")
CHECKS = (
    *evaluation.CHECKS, "only_verified_completed_work_deducted",
    "session_only_extension_no_request_or_financial_increase",
)
exclusive_json = evaluation.exclusive_json


def implementation_hash():
    return digest({p.name: file_hash(p) for p in sorted(TASK.glob("*.py"))})


def remaining_schedule(data):
    config, approval, _, _, prepared, _ = data
    full = estimate(prepared, config, approval)["control_requests"]["full"]
    return {
        "requests": full["requests"] - control_requests("smoke", prepared, config)
        + control_requests("preflight", prepared, config),
        "sessions": full["sessions"], "max_session_requests": full["max_session_requests"],
    }


def inputs(root, stage, approval_path=None):
    if stage not in STAGES or (stage == "remaining-preflight") != (approval_path is not None):
        raise ControlError("Only remaining-preflight takes a separate full model approval.")
    data = evaluation.inputs(root, "preflight" if approval_path else "validate", approval_path)
    if data[1]["scope"] != ("full" if approval_path else "pilot"):
        raise ControlError("Completion stage has the wrong model scope.")
    resolution_path = root / "jobs/resolve-validation/resolution.json"
    resolved = read_json(resolution_path)
    if (resolved.get("schema") != "sufficiency-validation-resolution-v1"
            or resolved.get("resolved") is not True or resolved.get("model_calls") != 0
            or resolved.get("pending_retained") is not False
            or resolved.get("study_response_accepted") is not True
            or resolved.get("authorizes_continuation") is not False):
        raise ControlError("The confirmed recorded-response resolution is required.")
    return data, resolved


def template(root, stage, approval_path=None):
    data, resolved = inputs(root, stage, approval_path)
    config, approval, binding, storage, prepared, path = data
    return {
        "schema": "sufficiency-completion-review-v1", "stage": stage,
        "study_sha256": digest(read_json(root / "study.json")), "prepared_sha256": file_hash(root / "prepared.json"),
        "model_approval_path": str(path), "model_approval_sha256": file_hash(path),
        "authority_sha256": digest(binding), "storage_review_sha256": digest(storage),
        "resolution_sha256": digest(resolved), "implementation_sha256": implementation_hash(),
        "evaluation_helper_sha256": evaluation.implementation_hash(),
        "authentication_helper_sha256": file_hash(Path(evaluation.__file__).parent.parent /
                                                 "recover-openai-sufficiency-smoke/inspection_auth.py"),
        "storage_request_limit": 100 if stage == "renew-sessions" else control_requests("preflight", prepared, config),
        "storage_sessions": 1, "token_acquisitions": 2 if stage == "renew-sessions" else 3,
        "model_predictions": 0, "added_sessions": 3 if stage == "renew-sessions" else 0,
        "remaining_schedule": remaining_schedule(data) if stage == "renew-sessions" else None,
        "request_cap_unchanged": storage["storage"]["max_requests"],
        "storage_reserve_unchanged_usd": storage["storage"]["reserve_usd"],
        "total_cap_unchanged_usd": config["total_limit_usd"],
        "remaining_credit_usd": "0", "expires_at": "", "execution_approved": False,
        "checks": {k: False for k in CHECKS},
    }


def validate_review(root, review):
    path = external_path(review["model_approval_path"]) if review["stage"] == "remaining-preflight" else None
    expected = template(root, review["stage"], path)
    editable = {"remaining_credit_usd", "expires_at", "execution_approved", "checks"}
    if (set(review) != set(expected)
            or any(review[k] != v for k, v in expected.items() if k not in editable)
            or review["execution_approved"] is not True or set(review["checks"]) != set(CHECKS)
            or any(review["checks"][k] is not True for k in CHECKS)):
        raise ControlError("An exact separately approved completion-stage review is required.")
    unexpired(review["expires_at"])
    data, resolved = inputs(root, review["stage"], path)
    expiry = datetime.fromisoformat(review["expires_at"].replace("Z", "+00:00"))
    if any(expiry > datetime.fromisoformat(v.replace("Z", "+00:00")) for v in (
        data[1]["expires_at"], data[3]["expires_at"], data[3]["storage"]["retention_until"],
    )):
        raise ControlError("Completion approval cannot extend existing expiry/retention.")
    if money(review["remaining_credit_usd"]) <= money(data[0]["credit_reserve_usd"]):
        raise ControlError("Current reviewed credit is required.")
    return data, resolved


def queued_review(root, path, stage):
    value = read_json(path)
    validate_review(root, value)
    if value["stage"] != stage:
        raise ControlError("Completion stage differs from its review.")
    return {"review_path": str(path), "review_sha256": file_hash(path),
            "implementation_sha256": implementation_hash()}


def candidate_review(old, review):
    return {
        **old, "previous_storage_sha256": digest(old["storage"]),
        "remaining_credit_usd": review["remaining_credit_usd"],
        "storage": {**old["storage"], "max_sessions": old["storage"]["max_sessions"] + review["added_sessions"]},
    }


def verify_resolution(ledger, resolved):
    captured = resolved["captured"]
    saved, _ = ledger.store.get(ledger._key(captured["run"], captured["operation"] + ":2",
                                          "sufficiency-validation-resolution"))
    cloud = {k: v for k, v in resolved.items() if k != "storage_requests_used"}
    if (captured["run"] != ledger.run or saved is None or saved.get("value") != cloud
            or digest(saved.get("review")) != resolved["review_sha256"]):
        raise ControlError("Resolution differs from authoritative evidence.")


def renew_sessions(root, review, data, resolved, directory):
    config, _, binding, old = data[:4]
    candidate = candidate_review(old, review)
    validate_storage(candidate, binding, root)
    exclusive_json(directory / "new-cloud-approval.json", candidate)
    with ExitStack() as stack:
        store = InspectionStore(binding, RequestBudget(100))
        stack.callback(store.close)
        store.authenticate()
        exclusive_json(directory / "authentication.json", {"authenticated": True, "token_acquisitions": 2})
        store.verify_account()
        ledger = SufficiencyLedger(store, binding, old["storage"],
                                   remaining_credit=min(money(old["remaining_credit_usd"]),
                                                        money(review["remaining_credit_usd"])),
                                   access_expires=old["expires_at"])
        ledger.bind(root, config)
        snapshot = {}

        def envelope():
            state, etag = ledger._root()
            verify_resolution(ledger, resolved)
            capacity = resolved["full_scope_check"]
            if (state["epoch"] != resolved["resolution_epoch"] or state["pending"] or state["breached"]
                    or state["deployment"]
                    or state["storage"]["max_requests"] - state["io_reserved"] != capacity["requests_remaining"]
                    or state["storage"]["max_sessions"] - state["sessions"] != capacity["sessions_remaining"]):
                raise ControlError("Authority changed since resolution; review capacity again.")
            snapshot.update(state)
            return 100

        with ledger.session(requests=envelope):
            unexpired(review["expires_at"])
            ledger.renew()
            state, etag = ledger._root()
            verify_resolution(ledger, resolved)
            expected = {**snapshot, "epoch": ledger.owner, "sessions": snapshot["sessions"] + 1,
                        "io_reserved": snapshot["io_reserved"] + 100}
            if state != expected:
                raise ControlError("Session-only renewal snapshot changed.")
            key = "sufficiency-storage-renewal:" + digest(candidate)
            if store.get(key)[0] is not None:
                raise ControlError("Session-only renewal was already consumed.")
            schedule = review["remaining_schedule"]
            if (candidate["storage"]["max_requests"] - state["io_reserved"] < schedule["requests"]
                    or candidate["storage"]["max_sessions"] - state["sessions"] < schedule["sessions"]
                    or candidate["storage"]["session_requests"] < schedule["max_session_requests"]):
                raise ControlError("Session-only extension cannot cover the remaining schedule.")
            ledger.store.budget.require_tail(10)
            state["storage"] = candidate["storage"]
            result = {
                "storage_renewed": True, "review_sha256": digest(candidate),
                "previous_storage_sha256": digest(old["storage"]), "storage_sha256": digest(candidate["storage"]),
            }
            ledger._write(state, etag, [
                (key, result, None),
                ("sufficiency-completion-policy:" + digest(review),
                 {"review": review, "candidate_review_sha256": digest(candidate)}, None),
            ])
            value = {
                "schema": "sufficiency-session-renewal-result-v1", "review_sha256": digest(review),
                "stage": review["stage"], "candidate_review_sha256": digest(candidate),
                "added_sessions": review["added_sessions"], "model_predictions": 0,
                "request_cap": state["storage"]["max_requests"], "storage_reserve_usd": state["storage"]["reserve_usd"],
                "requests_remaining": state["storage"]["max_requests"] - state["io_reserved"],
                "sessions_remaining": state["storage"]["max_sessions"] - state["sessions"],
                "remaining_schedule": schedule,
                "local_approval_installed": False, "authorizes_continuation": False,
            }
            exclusive_json(directory / "local-result.json", value)
    value["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", value)
    return value


class RemainingLedger(evaluation.EvaluationLedger):
    def require_capacity(self, envelope):
        config, prepared = self.config, self.prepared
        original = estimate(prepared, config, self.approval)["control_requests"]["full"]
        if self.review["stage"] != "preflight" or self.approval["scope"] != "full" or envelope != original:
            raise ControlError("Remaining capacity applies only to this full-preflight envelope.")
        root = self.local_root
        smoke = self.artifact(self.run, "smoke")
        if (smoke is None or smoke != read_json(root / "smoke.json")
                or smoke["study_sha256"] != digest(read_json(root / "study.json"))):
            raise ControlError("Matching completed smoke is required for a deduction.")
        proof = {"smoke_sha256": digest(smoke), "pilot": {}}
        examples = demonstrations(root)
        batches = 0
        for cell in PILOT:
            key = cell_key(*cell)
            value = self.artifact(self.run, "validation-" + key)
            local = read_json(root / "validation" / key / "validation.json")
            reference = {"model_id": self.approval["model"], "deployment": self.approval["base_deployment"],
                         "method": evaluation.runner.METHOD, "demonstrations_sha256": digest(examples[key])}
            if value is None or value != local or value["model_reference"] != reference:
                raise ControlError("Pilot completion or prompt/model identity is unverified.")
            records, rows = evaluation.runner.partition(root, key, "validation")
            scores = checked_json(root / "validation" / key / "scores.json", value["scores_sha256"])
            combined, markers = [], {}
            for start in range(0, len(rows), config["batch_rows"]):
                marker = self.artifact(self.run, f"batch-validation-{key}-{start}")
                if marker is None:
                    raise ControlError("Missing pilot batch completion; no capacity deduction.")
                batch = checked_json(root / "batches/validation" / key / f"{start}.json", marker["scores_sha256"])
                expected = rows[start:start + config["batch_rows"]]
                if (marker["start"] != start or marker["rows"] != len(expected)
                        or [(r["row_id"], r["label"]) for r in batch] != [(r["row_id"], r["label"]) for r in expected]):
                    raise ControlError("Pilot batch does not cover the frozen rows.")
                combined.extend(batch)
                markers[str(start)] = digest(marker)
                batches += 1
            if combined != scores:
                raise ControlError("Pilot scores differ from completed batches.")
            proof["pilot"][key] = {"value_sha256": digest(value), "batch_markers": markers}
        remaining = {
            "requests": original["requests"] - control_requests("smoke", prepared, config)
            - batches * control_requests("validate", prepared, config),
            "sessions": original["sessions"] - 1 - batches,
            "max_session_requests": original["max_session_requests"],
        }
        if min(remaining["requests"], remaining["sessions"]) <= 0:
            raise ControlError("Invalid remaining envelope.")
        super().require_capacity(remaining)
        self.capacity_proof = {"original_envelope": original, "remaining_envelope": remaining,
                               "verified_completed": proof, "historical_counters_unchanged": True}


def remaining_preflight(root, review, data, resolved, directory):
    config, approval, binding, storage, prepared, path = data
    job = evaluation.template(root, "preflight", "remaining-full-01", path)
    job.update(remaining_credit_usd=review["remaining_credit_usd"], expires_at=review["expires_at"],
               execution_approved=True, checks={k: True for k in evaluation.CHECKS})
    evaluation.validate_review(root, job)
    job["completion_review_sha256"] = digest(review)
    with ExitStack() as stack:
        store = InspectionStore(binding, RequestBudget(review["storage_request_limit"]))
        stack.callback(store.close)
        store.authenticate()
        from azure.identity import AzureCliCredential
        from openai import OpenAI
        import httpx
        with AzureCliCredential(process_timeout=60) as credential:
            token = credential.get_token("https://cognitiveservices.azure.com/.default")
        if token.expires_on <= time.time() + 300:
            raise ControlError("Model metadata token lifetime too short.")

        def cached_token():
            if token.expires_on <= time.time() + 120:
                raise ControlError("Model token expiring; no refresh under lease.")
            return token.token

        exclusive_json(directory / "authentication.json", {"authenticated": True, "token_acquisitions": 3})
        store.verify_account()
        ledger = RemainingLedger(store, binding, storage["storage"],
                                 remaining_credit=min(money(storage["remaining_credit_usd"]),
                                                      money(review["remaining_credit_usd"])),
                                 access_expires=storage["expires_at"])
        ledger.bind(root, config)
        ledger.review, ledger.approval, ledger.prepared = job, approval, prepared
        ledger.local_root, ledger.check_model_token = root, cached_token
        ledger.cells, ledger.batch, ledger.seen = set(), None, set()
        client = OpenAI(base_url=approval["endpoint"].rstrip("/") + "/openai/v1/",
                        api_key=cached_token, max_retries=0, timeout=60)
        stack.callback(client.close)
        http = httpx.Client(timeout=60, follow_redirects=False)
        stack.callback(http.close)
        backend = evaluation.EvaluationBackend(client, http, store.credential, approval, config,
                                               demonstrations(root), ledger, directory)
        with ledger.session(requests=lambda: review["storage_request_limit"]):
            verify_resolution(ledger, resolved)
            key = evaluation.claim_job(ledger, job)
            cached_token()
            evaluation.runner.core.preflight(root, config, approval, ledger, backend)
            if backend.calls != 0:
                raise ControlError("Preflight must never predict.")
            value = {
                "schema": "sufficiency-remaining-preflight-result-v1", "stage": review["stage"],
                "review_sha256": digest(review), "model_predictions": 0, "authorized_scope": "full",
                "capacity_proof": ledger.capacity_proof, "authorizes_continuation": False,
            }
            ledger.renew()
            state, etag = ledger._root()
            grant, grant_etag = store.get(key)
            if grant != {"review": job, "epoch": ledger.owner}:
                raise ControlError("Full-preflight job grant changed.")
            ledger._write(state, etag, [(key, {**grant, "result": value}, grant_etag)])
            exclusive_json(directory / "local-result.json", value)
    value["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", value)
    return value


def execute(root, review, directory):
    data, resolved = validate_review(root, review)
    if review["stage"] == "renew-sessions":
        return renew_sessions(root, review, data, resolved, directory)
    return remaining_preflight(root, review, data, resolved, directory)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "execute"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--stage", choices=STAGES)
    parser.add_argument("--model-approval", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-completion", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.stage or not args.output or args.review or args.execute_approved_completion:
            parser.error("Offline template requires --stage and --output only, plus full model approval for preflight.")
        path = external_path(args.output)
        if path == root or root in path.parents:
            parser.error("Keep private reviews outside the run.")
        value = template(root, args.stage, external_path(args.model_approval) if args.model_approval else None)
        exclusive_json(path, value)
        print(json.dumps({"cloud_access": False, "checks_default_false": True}))
        return
    if not args.review or not args.execute_approved_completion or args.stage or args.output or args.model_approval:
        parser.error("Execution needs its separate private review and explicit consent.")
    review = read_json(external_path(args.review))
    validate_review(root, review)
    directory = root / "jobs" / review["stage"]
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "completion.started", {"review_sha256": digest(review)})
    try:
        value = execute(root, review, directory)
    except Exception as error:
        exclusive_json(directory / "failure.json", {"error_type": type(error).__name__,
                                                   "cloud_access_may_have_occurred": True})
        raise
    print(json.dumps({k: value[k] for k in ("stage", "model_predictions", "authorizes_continuation",
                                           "storage_requests_used")}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("COMPLETION STAGE STOPPED; preserve evidence and do not retry.", file=sys.stderr)
        raise SystemExit(1) from None

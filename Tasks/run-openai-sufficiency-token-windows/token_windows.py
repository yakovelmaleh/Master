"""One bounded, separately approved token window or Storage-only policy renewal."""

import argparse
from contextlib import ExitStack
from datetime import datetime
import json
import math
import os
from pathlib import Path
import time

import window_policy as policy
from cloud_control import ControlError, RequestBudget
from cost_control import estimate, money
from protocol import digest, external_path, file_hash, read_json, study_id, write_json

runtime, evaluation, previous = policy.runtime, policy.evaluation, policy.previous
exclusive_json = evaluation.exclusive_json


class PauseWindow(Exception):
    pass


class TokenWindow:
    def __init__(self, tokens, expiries, wall=time.time, monotonic=time.monotonic):
        if any(type(t.expires_on) not in (int, float) or not math.isfinite(t.expires_on) for t in tokens):
            raise ControlError("Invalid prepared-token expiration.")
        self.wall, self.monotonic = wall, monotonic
        self.started = monotonic()
        self.expiry = min([t.expires_on for t in tokens] + [
            datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp() for v in expiries])
        self.lifetime = self.expiry - wall()
        if self.lifetime <= policy.POLICY["minimum_startup_seconds"]:
            raise ControlError("Tokens or permissions too short before lease; no refresh or automatic retry.")

    def remaining(self):
        elapsed = self.monotonic() - self.started
        if elapsed < 0:
            raise ControlError("Monotonic clock moved backwards.")
        return min(self.expiry - self.wall(), self.lifetime - elapsed,
                   policy.POLICY["maximum_window_seconds"] - elapsed)

    def require(self, tail, pause=True):
        if self.remaining() <= tail:
            if pause:
                raise PauseWindow("token_or_runtime_window")
            raise ControlError("Insufficient token lifetime to confirm completion safely.")


def token_window(store, token, review, data, directory):
    storage_tokens = store.credential.tokens
    names = ("https://management.azure.com/.default", "https://storage.azure.com/.default")
    tokens = [storage_tokens[n] for n in names]
    if token is not None:
        tokens.append(token)
    # Expiry metadata is safe; credentials and token strings are never persisted.
    exclusive_json(directory / "authentication.json", {
        "authenticated": True, "token_acquisitions": len(tokens),
        "token_expires_on": {n: t.expires_on for n, t in zip(("management", "storage", "model"), tokens)},
    })
    return TokenWindow(tokens, [review["expires_at"], data[1]["expires_at"],
                               data[3]["expires_at"], data[3]["storage"]["retention_until"]])


class WindowLedger(runtime.Ledger):
    def dispatch(self, run, name, attempts):
        self.window.require(policy.POLICY["dispatch_tail_seconds"])
        return super().dispatch(run, name, attempts)


def cached_result(operation, request):
    if operation is None:
        return None
    if operation["kind"] != "inference" or operation["request_sha256"] != digest(request):
        raise ControlError("Cached operation does not match the exact frozen request.")
    if operation["status"] == "succeeded":
        value = operation["result"]
        if type(value["score"]) not in (int, float) or not math.isfinite(value["score"]) or not 0 <= value["score"] <= 1:
            raise ControlError("Invalid authoritative cached score.")
        return value
    if operation["status"] != "prepared" or not 0 <= operation["attempts"] < 3:
        raise ControlError("Unconfirmed or exhausted operation; never replay it.")
    return None


def evaluate_window(root, config, ledger, backend):
    """Same ordered cells/batches and shared scorer/completer, with an operational pause."""
    from prompt_inference import complete_cell
    core, target = evaluation.runner.core, ledger.target
    split, run = target["split"], ledger.run
    evidence = core.authorized(root, config, ledger)
    if evidence["approval"] != ledger.approval:
        raise ControlError("Cloud authorization differs from this window.")
    smoke = ledger.artifact(run, "smoke")
    if not smoke or smoke["study_sha256"] != digest(read_json(root / "study.json")):
        raise ControlError("Matching completed smoke is required.")
    if split == "validation":
        core.require_open(root, ledger)
        cells, selections = core.allowed_cells(evidence), None
    else:
        if ledger.approval["scope"] != "full":
            raise ControlError("Final test requires full scope and its selection seal.")
        cells, selections = previous.CELLS, core.sealed_cells(root, ledger)
    reference = None
    found, cached_batch = False, False
    demonstrations = evaluation.demonstrations(root)
    for cell in cells:
        ledger.window.require(policy.POLICY["new_row_tail_seconds"])
        key = previous.cell_key(*cell)
        reference = {"model_id": ledger.approval["model"], "deployment": ledger.approval["base_deployment"],
                     "method": evaluation.runner.METHOD,
                     "demonstrations_sha256": digest(demonstrations[key])}
        saved = ledger.artifact(run, split + "-" + key)
        if saved is not None:
            if saved["model_reference"] != reference:
                raise ControlError("Completed cell uses different demonstrations.")
            continue
        for batch in previous.batches(ledger.prepared, config):
            if batch["cell"] != key or batch["split"] != split:
                continue
            saved_batch = ledger.artifact(run, f"batch-{split}-{key}-{batch['start']}")
            if saved_batch is None:
                if batch != target:
                    raise ControlError("This is not the authoritative next logical batch.")
                found = True
                break
            if batch == target and batch["start"] + batch["rows"] == ledger.prepared["entries"][key]["partitions"][split]["rows"]:
                found, cached_batch = True, True
                break
        if found:
            break
        raise ControlError("Cell assembly is incomplete; use separately reviewed cached completion.")
    if not found:
        raise ControlError("The requested logical batch is already complete or outside scope.")
    selection = selections[key] if selections else None
    if selection and selection["model_reference"] != reference:
        raise ControlError("Model or demonstrations differ from sealed selection.")
    records, rows = evaluation.runner.partition(root, key, split)
    if len({r["label"] for r in rows}) != 2:
        raise ControlError("Both frozen classes are required.")
    scores = []
    for index in range(target["start"], target["start"] + target["rows"]):
        ledger.window.require(policy.POLICY["new_row_tail_seconds"])
        name = f"{split}-{key}-{index}"
        request = core.score_request(ledger.approval, config, records[index]["messages"], reference["model_id"])
        value = cached_result(ledger.operation(run, name), request)
        if value is None:
            if cached_batch:
                raise ControlError("Completed batch cannot authorize new model requests.")
            if ledger.new_predictions >= ledger.review["max_new_predictions"]:
                raise PauseWindow("prediction_window")
            ledger.new_predictions += 1
            value = core.score_once(root, config, ledger, backend, reference["deployment"], name,
                                    records[index]["messages"], rows[index]["input_tokens"], model=reference["model_id"])
        else:
            ledger.reused_predictions += 1
        scores.append({"row_id": rows[index]["row_id"], "label": rows[index]["label"], **value})
    ledger.window.require(policy.POLICY["new_row_tail_seconds"])
    path = root / "batches" / split / key / f"{target['start']}.json"
    if path.exists() and read_json(path) != scores:
        raise ControlError("A different local batch cache exists.")
    write_json(path, scores)
    ledger.record(run, f"batch-{split}-{key}-{target['start']}",
                  {"start": target["start"], "rows": target["rows"], "scores_sha256": file_hash(path)})
    complete = target["start"] + target["rows"] == len(rows)
    if complete:
        complete_cell(root, config, ledger, key, split, records, rows, reference, selection)
    return {"cell": key, "split": split, "batch_start": target["start"], "batch_rows": target["rows"],
            "batch_complete": True, "cell_complete": complete, "paused": False}


def execute_window(root, review, directory):
    data = policy.validate(root, review)
    config, approval, binding, storage, prepared, _ = data
    policy.runner_binding.bind_original()
    installed = read_json(root / "token-window-policy.json")
    job = {**review["evaluation"], **{k: review[k] for k in (
        "expires_at", "remaining_credit_usd", "storage_request_limit", "max_model_requests", "max_new_predictions",
        "execution_approved", "checks")},
        "max_predictions": review["max_new_predictions"],
        "token_window_review_sha256": digest(review)}
    for name in ("responses", "numeric-responses", "adjustments"):
        (directory / name).mkdir()
    with ExitStack() as stack:
        store = runtime.legacy.InspectionStore(binding, RequestBudget(review["storage_request_limit"]))
        stack.callback(store.close)
        store.authenticate()
        from azure.identity import AzureCliCredential
        from openai import OpenAI
        import httpx
        with AzureCliCredential(process_timeout=60) as credential:
            token = credential.get_token("https://cognitiveservices.azure.com/.default")
        window = token_window(store, token, review, data, directory)
        store.verify_account()
        def cached_token():
            if token.expires_on <= time.time() + 120:
                raise ControlError("Model token expired; never refresh under lease.")
            return token.token
        ledger = WindowLedger(store, binding, storage["storage"],
                              remaining_credit=min(money(storage["remaining_credit_usd"]), money(review["remaining_credit_usd"])),
                              access_expires=storage["expires_at"])
        ledger.bind(root, config)
        ledger.root, ledger.amendment, ledger.target = root, runtime.installed(root), review["batch"]
        ledger.review, ledger.approval, ledger.prepared = job, approval, prepared
        ledger.cells = {previous.cell_key(*c) for c in (previous.PILOT if approval["scope"] == "pilot" else previous.CELLS)}
        ledger.batch, ledger.seen, ledger.check_model_token = None, set(), cached_token
        ledger.window, ledger.new_predictions, ledger.reused_predictions = window, 0, 0
        client = OpenAI(base_url=approval["endpoint"].rstrip("/") + "/openai/v1/",
                        api_key=cached_token, max_retries=0, timeout=60)
        stack.callback(client.close)
        http = httpx.Client(timeout=60, follow_redirects=False)
        stack.callback(http.close)
        backend = runtime.Backend(client, http, store.credential, approval, config,
                                  evaluation.demonstrations(root), ledger, directory)
        with ledger.session(requests=lambda: review["storage_request_limit"]):
            state, _ = ledger._root()
            if (store.get("sufficiency-token-windows:" + ledger.run)[0] != installed
                    or state.get("token_window_policy_sha256") != digest(installed)):
                raise ControlError("Token-window policy differs from confirmed cloud authority.")
            countkey = ledger._key(ledger.run, digest(ledger.target), "token-window-count")
            count, count_etag = store.get(countkey)
            if count is not None and (set(count) != {"windows", "batch"} or count["batch"] != ledger.target
                                      or type(count["windows"]) is not int or count["windows"] < 1):
                raise ControlError("Logical-batch window counter is malformed or changed.")
            number = (count["windows"] if count is not None else 0) + 1
            if number > review["max_windows"]:
                raise ControlError("Reviewed logical-batch window count exhausted; re-review full capacity.")
            grantkey = evaluation.claim_job(ledger, job)
            state, etag = ledger._root()
            ledger._write(state, etag, [(countkey, {"windows": number, "batch": ledger.target}, count_etag)])
            try:
                outcome = evaluate_window(root, config, ledger, backend)
            except PauseWindow as pause:
                outcome = {"paused": True, "reason": str(pause), "batch_complete": False, "cell_complete": False,
                           "cell": ledger.target["cell"], "split": ledger.target["split"]}
            window.require(policy.POLICY["completion_tail_seconds"], pause=False)
            ledger.renew()
            state, etag = ledger._root()
            grant, grant_etag = store.get(grantkey)
            if state["pending"] is not None or state["breached"] or grant != {"review": job, "epoch": ledger.owner}:
                raise ControlError("A pause/completion requires confirmed ownership and no pending outcome.")
            result = {"schema": "sufficiency-token-window-result-v1", "stage": review["stage"],
                      "review_sha256": digest(review), "result": outcome, "window_number": number,
                      "model_requests": backend.calls, "new_predictions": ledger.new_predictions,
                      "reused_predictions": ledger.reused_predictions, "pending_retained": False,
                      "authorizes_continuation": False, "historical_reservations_released": False}
            ledger._write(state, etag, [(grantkey, {**grant, "result": result}, grant_etag)])
            exclusive_json(directory / "local-result.json", result)
    result["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", result)
    return result


def renew(root, review, directory):
    data = policy.validate(root, review)
    config, approval, binding, storage, prepared, _ = data
    old, _ = policy.historical(root, external_path(review["failed_review_path"]))
    with ExitStack() as stack:
        store = runtime.legacy.InspectionStore(binding, RequestBudget(100))
        stack.callback(store.close)
        store.authenticate()
        window = token_window(store, None, review, data, directory)
        store.verify_account()
        ledger = runtime.Ledger(store, binding, storage["storage"],
                               remaining_credit=min(money(storage["remaining_credit_usd"]), money(review["remaining_credit_usd"])),
                               access_expires=storage["expires_at"])
        ledger.bind(root, config)
        ledger.amendment = runtime.installed(root)
        key = "sufficiency-token-windows:" + ledger.run
        oldkey = ledger._key(ledger.run, "validate:" + old["evaluation"]["job_label"], "sufficiency-evaluation-job")
        oldjob = {**old["evaluation"], **{k: old[k] for k in ("storage_request_limit", "max_predictions", "max_model_requests")},
                  "canonical_review_sha256": digest(old)}
        def snapshot():
            state, etag = ledger._root()
            prior, allocation = store.get(oldkey), store.get("run:" + ledger.run)
            if (state["pending"] is not None or state["breached"] or state["deployment"] is not None
                    or prior[0] is None or prior[0].get("review") != oldjob or "result" in prior[0]
                    or allocation[0] is None or allocation[0]["authorization"] != read_json(root / "authorization.json")
                    or allocation[0]["scope"] != "pilot" or store.get(key)[0] is not None
                    or state.get("token_window_policy_sha256") is not None):
                raise ControlError("Failed grant, pending state, allocation or policy differs.")
            return state, etag, prior, allocation
        before, _, prior, allocation = snapshot()
        if before["epoch"] != prior[0]["epoch"]:
            raise ControlError("Intervening authority session; fresh inspection is required.")
        with ledger.session(requests=lambda: 100):
            state, etag, current_prior, current_allocation = snapshot()
            if (current_prior != prior or current_allocation != allocation
                    or state != {**before, "epoch": ledger.owner, "sessions": before["sessions"] + 1,
                                 "io_reserved": before["io_reserved"] + 100}):
                raise ControlError("Authority changed during renewal acquisition.")
            policy.validate(root, review)
            candidate = policy.candidate(storage, state["sessions"], review)
            evaluation.validate_storage(candidate, binding, root)
            future = review["manifest"]["schedule"]
            projected = money(state["total"]) - money(allocation[0]["reserved"]) + money(estimate(prepared, config, approval)["full"])
            credit = min(ledger.remaining_credit, money(approval["remaining_credit_usd"]))
            if (state["io_reserved"] + future["requests"] > candidate["storage"]["max_requests"]
                    or future["max_session_requests"] > candidate["storage"]["session_requests"]
                    or projected > money(config["total_limit_usd"])
                    or projected + money(config["credit_reserve_usd"]) > credit):
                raise ControlError("Complete scope including pause allowance exceeds unchanged capacity or credit.")
            record = {"manifest": review["manifest"], "review_sha256": digest(review),
                      "candidate_storage_sha256": digest(candidate)}
            result = {"schema": "sufficiency-token-window-renewal-result-v1", "stage": policy.RENEW,
                      "review_sha256": digest(review), "record": record, "model_requests": 0,
                      "sessions_reserved": state["sessions"], "requests_reserved": state["io_reserved"],
                      "candidate_storage_sha256": digest(candidate), "projected_full_bound_usd": str(projected),
                      "local_installation_required": True, "authorizes_continuation": False,
                      "historical_reservations_released": False}
            exclusive_json(directory / "previous-cloud-approval.json", storage)
            exclusive_json(directory / "new-cloud-approval.json", candidate)
            window.require(policy.POLICY["completion_tail_seconds"], pause=False)
            state.update(storage=candidate["storage"], token_window_policy_sha256=digest(record))
            ledger._write(state, etag, [(key, record, None), (key + ":receipt", result, None)])
            exclusive_json(directory / "local-result.json", result)
    result["storage_requests_used"] = store.budget.used
    exclusive_json(directory / "result.json", result)
    return result


def install(root, path):
    from cloud_control import CONTROL
    review = read_json(path)
    directory = root / "jobs" / policy.RENEW
    result, status, submission = (read_json(directory / n) for n in ("result.json", "worker-status.json", "submission.json"))
    if (review["stage"] != policy.RENEW or review["manifest"] != policy.manifest(root)
            or review["execution_approved"] is not True or review["checks"] != {k: True for k in policy.CHECKS}
            or result["schema"] != "sufficiency-token-window-renewal-result-v1" or result["stage"] != policy.RENEW
            or result["review_sha256"] != digest(review) or result["model_requests"] != 0
            or result.get("local_installation_required") is not True
            or result["authorizes_continuation"] is not False or result["historical_reservations_released"] is not False
            or type(result["storage_requests_used"]) is not int or not 0 <= result["storage_requests_used"] <= 100
            or {k: v for k, v in result.items() if k != "storage_requests_used"} != read_json(directory / "local-result.json")
            or status.get("status") != "succeeded" or status.get("stage") != policy.RENEW
            or type(status.get("job_id")) is not str or not status["job_id"].isdigit()
            or submission.get("job_id") != status["job_id"] or submission.get("stage") != policy.RENEW
            or submission.get("status") != "submitted" or submission.get("token_window_approved") is not True
            or submission.get("script_sha256") != file_hash(directory / "submit.sbatch")
            or submission.get("token_window_review") != {
                "review_path": str(path), "review_sha256": file_hash(path), "implementation_sha256": policy.implementation_hash()}
            or read_json(directory / "worker.started") != {"job_id": status["job_id"]}
            or read_json(directory / "token-window.started") != {"review_sha256": digest(review)}
            or (directory / "failure.json").exists()
            or any(file_hash(Path(p)) != sha for p, sha in review["evidence_files"].items())):
        raise ControlError("Exact confirmed renewal receipt and unchanged evidence are required.")
    old, new = (read_json(directory / n) for n in ("previous-cloud-approval.json", "new-cloud-approval.json"))
    record = result["record"]
    if (digest(old) != review["previous_storage_sha256"] or new != policy.candidate(old, result["sessions_reserved"], review)
            or digest(new) != result["candidate_storage_sha256"]
            or record != {"manifest": review["manifest"], "review_sha256": digest(review),
                          "candidate_storage_sha256": digest(new)}
            or read_json(CONTROL / "cloud-approval.json") not in (old, new)):
        raise ControlError("Conditional session-only candidates differ.")
    target = root / "token-window-policy.json"
    marker = {"review_sha256": digest(review), "cloud_access": False}
    for p, expected in ((target, record), (directory / "installation.json", marker)):
        if p.exists() and read_json(p) != expected:
            raise ControlError("A conflicting local installation exists.")
    write_json(target, record)
    write_json(CONTROL / "cloud-approval.json", new)
    write_json(directory / "installation.json", marker)
    return {"cloud_access": False, "installed": True, "authorizes_continuation": False}


def queued_review(root, path, stage, label):
    review = read_json(path)
    policy.validate(root, review)
    expected = None if stage == policy.RENEW else review["evaluation"]["job_label"]
    if review["stage"] != stage or label != expected:
        raise ControlError("Queued token-window identity differs.")
    return {"review_path": str(path), "review_sha256": file_hash(path), "implementation_sha256": policy.implementation_hash()}


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "execute", "install"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--stage", choices=policy.STAGES)
    parser.add_argument("--job-label")
    parser.add_argument("--cell")
    parser.add_argument("--start", type=int)
    parser.add_argument("--failed-review", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--execute-approved-token-window", action="store_true")
    parser.add_argument("--install-approved-token-window", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.stage or not args.output or args.review or args.execute_approved_token_window or args.install_approved_token_window:
            parser.error("Offline template needs a stage and new output, not execution consent.")
        batch = None
        if args.stage != policy.RENEW:
            split = "validation" if args.stage == "window-validate" else "test"
            candidates = [b for b in previous.batches(read_json(root / "prepared.json"), evaluation.frozen_study(root))
                          if b["cell"] == args.cell and b["start"] == args.start and b["split"] == split]
            if len(candidates) != 1:
                parser.error("An exact frozen --cell and --start are required.")
            batch = candidates[0]
        elif args.cell is not None or args.start is not None:
            parser.error("Renewal cannot select model rows.")
        output = external_path(args.output)
        if output == root or root in output.parents:
            parser.error("Keep private reviews outside the run.")
        value = policy.template(root, args.stage, args.job_label, batch,
                                external_path(args.failed_review) if args.failed_review else None)
        exclusive_json(output, value)
        print(json.dumps({"cloud_access": False, "checks_default_false": True}))
        return
    if not args.review or any(v is not None for v in (args.stage, args.job_label, args.cell, args.start, args.failed_review, args.output)):
        parser.error("Execution/installation requires only root, review and separate consent.")
    path = external_path(args.review)
    if args.command == "install":
        if not args.install_approved_token_window or args.execute_approved_token_window:
            parser.error("Separate local installation consent is required.")
        print(json.dumps(install(root, path)))
        return
    if not args.execute_approved_token_window or args.install_approved_token_window:
        parser.error("Separate one-window/renewal consent is required.")
    review = read_json(path)
    policy.validate(root, review)
    label = None if review["stage"] == policy.RENEW else review["evaluation"]["job_label"]
    directory = root / "jobs" / (review["stage"] + ("-" + label if label else ""))
    directory.mkdir(parents=True, exist_ok=True)
    exclusive_json(directory / "token-window.started", {"review_sha256": digest(review)})
    try:
        result = (renew if review["stage"] == policy.RENEW else execute_window)(root, review, directory)
    except Exception as error:
        exclusive_json(directory / "failure.json", {"error_type": type(error).__name__, "cloud_access_may_have_occurred": True})
        raise
    print(json.dumps({"stage": result["stage"], "model_requests": result["model_requests"],
                      "storage_requests_used": result["storage_requests_used"], "authorizes_continuation": False}))


if __name__ == "__main__":
    main()

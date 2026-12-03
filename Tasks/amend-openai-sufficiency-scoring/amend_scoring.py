"""Offline review templates, or exactly one separately approved amendment stage."""

import argparse
import json
import os
from pathlib import Path

import amendment
import amended_runtime as runtime
import amendment_policy as policy
from cloud_control import ControlError
from protocol import digest, external_path, file_hash, read_json

STAGES = (amendment.STAGE, *runtime.STAGES)


def queued_review(root, path, stage, label):
    review = read_json(path)
    if stage == amendment.STAGE:
        amendment.validate_review(root, review)
        expected_label = None
    elif stage in runtime.STAGES:
        runtime.validate_review(root, review)
        expected_label = review["evaluation"]["job_label"]
    else:
        raise ControlError("Unknown amendment stage.")
    if review["stage"] != stage or label != expected_label:
        raise ControlError("Queued stage/label differs from the fresh review.")
    return {"review_path": str(path), "review_sha256": file_hash(path),
            "implementation_sha256": policy.implementation_hash()}


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("template", "execute", "install"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--stage", choices=STAGES)
    parser.add_argument("--failed-review", type=Path)
    parser.add_argument("--job-label")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--cell")
    parser.add_argument("--start", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--execute-approved-amendment", action="store_true")
    parser.add_argument("--install-approved-amendment", action="store_true")
    args = parser.parse_args(argv)
    root = external_path(args.root)
    if args.command == "template":
        if not args.stage or not args.output or args.review or args.execute_approved_amendment or args.install_approved_amendment:
            parser.error("Templates require --stage and a new private --output, never execution consent.")
        output = external_path(args.output)
        if output == root or root in output.parents:
            parser.error("Keep the review outside the preserved run.")
        if args.stage == amendment.STAGE:
            if not args.failed_review or any(v is not None for v in (args.job_label, args.approval, args.cell, args.start)):
                parser.error("Activation template takes only the historical --failed-review.")
            value = amendment.template(root, external_path(args.failed_review))
        else:
            if not args.job_label or args.failed_review:
                parser.error("Scientific stage template needs a fresh --job-label.")
            batch = None
            if args.stage in ("amended-validate", "amended-test"):
                split = "validation" if args.stage == "amended-validate" else "test"
                candidates = [
                    b for b in policy.batches(read_json(root / "prepared.json"), policy.evaluation.frozen_study(root))
                    if b["split"] == split and b["cell"] == args.cell and b["start"] == args.start
                ]
                if len(candidates) != 1:
                    parser.error("An exact frozen --cell and --start are required.")
                batch = candidates[0]
            elif args.cell is not None or args.start is not None:
                parser.error("This stage cannot select a prediction batch.")
            value = runtime.template(root, args.stage, args.job_label, batch, args.approval)
        amendment.exclusive_json(output, value)
        print(json.dumps({"cloud_access": False, "checks_default_false": True}))
        return
    if not args.review or any(v is not None for v in (
        args.stage, args.output, args.failed_review, args.job_label, args.approval, args.cell, args.start,
    )):
        parser.error("Execution/installation takes only --root, --review and its separate consent flag.")
    path = external_path(args.review)
    if args.command == "install":
        if not args.install_approved_amendment or args.execute_approved_amendment:
            parser.error("Local-only installation requires --install-approved-amendment.")
        print(json.dumps(amendment.install(root, path)))
        return
    if not args.execute_approved_amendment or args.install_approved_amendment:
        parser.error("A fresh --execute-approved-amendment is required.")
    review = read_json(path)
    label = None if review["stage"] == amendment.STAGE else review["evaluation"]["job_label"]
    queued_review(root, path, review["stage"], label)
    directory = root / "jobs" / (review["stage"] + ("-" + label if label else ""))
    directory.mkdir(parents=True, exist_ok=True)
    amendment.exclusive_json(directory / "amendment.started", {"review_sha256": digest(review)})
    try:
        function = amendment.execute if review["stage"] == amendment.STAGE else runtime.execute
        result = function(root, review, directory)
    except Exception as error:
        amendment.exclusive_json(directory / "failure.json", {
            "error_type": type(error).__name__, "cloud_access_may_have_occurred": True,
        })
        raise
    print(json.dumps({"stage": result["stage"], "authorizes_continuation": False,
                      "storage_requests_used": result["storage_requests_used"]}))


if __name__ == "__main__":
    main()

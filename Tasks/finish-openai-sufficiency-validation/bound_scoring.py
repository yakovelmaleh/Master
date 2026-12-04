"""Fresh-process entrypoint for unchanged canonical scientific jobs."""

import argparse
import os

import runner_binding as binding
from cloud_control import ControlError
from protocol import digest, external_path, read_json


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner-binding-sha256", required=True)
    args, original = parser.parse_known_args(argv)
    command = argparse.ArgumentParser(add_help=False)
    command.add_argument("command", choices=("execute",))
    command.add_argument("--root", required=True)
    command.add_argument("--review", required=True)
    command.add_argument("--execute-approved-canonical", action="store_true")
    parsed = command.parse_args(original)
    if args.runner_binding_sha256 != binding.implementation_hash() or not parsed.execute_approved_canonical:
        raise ControlError("Exact reviewed runner binding and canonical consent are required.")
    root, path = external_path(parsed.root), external_path(parsed.review)
    review = read_json(path)
    if review["stage"] not in binding.canonical_scoring.runtime.STAGES:
        raise ControlError("The binding wrapper is only for canonical scientific stages.")
    binding.canonical_scoring.queued_review(root, path, review["stage"], review["evaluation"]["job_label"])
    binding.bind_original()
    directory = root / "jobs" / (review["stage"] + "-" + review["evaluation"]["job_label"])
    directory.mkdir(parents=True, exist_ok=True)
    binding.canonical_scoring.activation.exclusive_json(directory / "runner-binding.started", {
        "review_sha256": digest(review), "runner_binding_sha256": binding.implementation_hash(),
        "original_runner_sha256": binding.file_hash(binding.ORIGINAL),
    })
    binding.canonical_scoring.main(original)


if __name__ == "__main__":
    main()

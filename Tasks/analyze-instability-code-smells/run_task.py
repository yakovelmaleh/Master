#!/usr/bin/env python3
"""Separate experiment stages; never mutate frozen inputs or old results."""

import argparse
import fcntl
from pathlib import Path
import time

from common import TASK, read, verify, write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, choices=("prepare", "associate", "train", "seal", "test", "report"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--study", type=Path)
    parser.add_argument("--labels-root", type=Path)
    parser.add_argument("--proofs-root", type=Path)
    parser.add_argument("--parent-repo", type=Path)
    parser.add_argument("--config", type=Path, default=TASK / "experiment.json")
    args = parser.parse_args()
    output = args.output.resolve()
    source = TASK.parents[1]
    if output == source or output in source.parents or source in output.parents:
        parser.error("Output must be outside the source repository.")
    if args.stage == "prepare":
        if any(value is None for value in (args.study, args.labels_root, args.proofs_root, args.parent_repo)):
            parser.error("Prepare requires --study, --labels-root, --proofs-root and --parent-repo.")
        for value in (args.study, args.labels_root, args.proofs_root, args.parent_repo):
            protected = value.resolve()
            if output == protected or output in protected.parents or protected in output.parents:
                parser.error("Output overlaps frozen inputs.")
    output.mkdir(parents=True, exist_ok=True)
    with (output / "process.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.stage != "prepare":
            verify(output)
        if args.stage == "train":
            association_status = output / "status/associate.json"
            if not association_status.exists() or read(association_status)["state"] != "succeeded":
                raise ValueError("Complete the declared association analysis before training.")
        status = output / "status" / (args.stage + ".json")
        if status.exists() and read(status)["state"] == "succeeded":
            if args.stage in ("prepare", "associate", "report"):
                raise ValueError("Stage already completed; use the preserved output.")
        write(status, {"state": "running", "at": time.time()})
        try:
            if args.stage == "prepare":
                from dataset import prepare
                result = prepare(args.study.resolve(), args.labels_root.resolve(), args.proofs_root.resolve(),
                                 args.parent_repo.resolve(), output, read(args.config))
            elif args.stage == "associate":
                from association import analyze
                result = analyze(output)
            else:
                from modeling import train, seal, test, report
                result = {"train": train, "seal": seal, "test": test, "report": report}[args.stage](output)
        except Exception as error:
            write(status, {"state": "failed", "error_type": type(error).__name__, "at": time.time()})
            raise
        write(status, {"state": "succeeded", "result": result, "at": time.time()})
        print(result, flush=True)


if __name__ == "__main__":
    main()

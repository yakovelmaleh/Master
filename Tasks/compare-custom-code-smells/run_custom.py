#!/usr/bin/env python3
"""Fetch and compare complete changed files with the versioned custom rules."""

import argparse
from collections import Counter
import csv
import fcntl
import io
import os
from pathlib import Path
import tempfile
import time

import comparison
from fetching import GitHubFiles, fetch_pair
from protocol import (
    REPO, STATES, bundles, detector, digest, engine, immutable, load_prepared, read, sha, write,
)


def compare_pair(output, key, proof, run):
    identity = {"run_sha256": digest(run), "proof_sha256": digest(proof)}
    destination = output / "comparisons" / key
    if destination.exists():
        return bundles.load(destination, identity)
    fetched = bundles.load(output / "fetched" / key, identity)
    if fetched["status"] != "complete":
        result = {"status": "pending", "reasons": fetched["reasons"], "transitions": []}
    else:
        result = comparison.compare(proof, output / "fetched" / key / "audit")
    result["url"] = proof["url"]
    result["input_record_sha256"] = sha(output / "fetched" / key / "record.json")
    return bundles.save(destination, identity, result)


def labels(story):
    return {state + "::" + rule: (None if story["status"] != "complete" else
            int(any(change["state"] == state and (rule == "any_custom_smell" or
                    change["target"] == rule) for change in story["transitions"])))
            for state in STATES for rule in ("any_custom_smell", *detector.RULES)}


def export(output, selection, records, run):
    rows = []
    for story in selection["stories"]:
        record = records.get(story["row_id"], {"status": "not_processed", "reasons": [], "transitions": []})
        rows.append({**{k: story[k] for k in ("row_id", "source", "partition")},
                     "status": record["status"], "reason": "; ".join(record["reasons"]), **labels(record)})
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    with tempfile.NamedTemporaryFile(dir=output, mode="w", delete=False) as file:
        file.write(stream.getvalue())
        temporary = file.name
    os.replace(temporary, output / "story_labels.csv")
    counts = Counter(row["status"] for row in rows)
    write(output / "progress.json", {
        "run_sha256": digest(run), "processed": len(records), "total": len(rows),
        "counts": dict(counts), "scan_complete": len(records) == len(rows),
        "labels_sha256": sha(output / "story_labels.csv"),
        "sources": {source: {"counts": dict(Counter(r["status"] for r in rows if r["source"] == source)),
                             "minimum_complete_stories": 100,
                             "meets_story_count_minimum": sum(r["status"] == "complete" for r in rows
                                                              if r["source"] == source) >= 100}
                    for source in sorted({row["source"] for row in rows})}})


def process(output, selection, proofs, run):
    seal = read(output / "fetch_complete.json")
    if seal["run_sha256"] != digest(run) or set(seal["records"]) != set(proofs):
        raise ValueError("Fetched inventory belongs to another run.")
    for key, checksum in seal["records"].items():
        if sha(output / "fetched" / key / "record.json") != checksum:
            raise ValueError("Fetched record changed.")
        bundles.load(output / "fetched" / key,
                     {"run_sha256": digest(run), "proof_sha256": digest(proofs[key])})
    comparisons, records = {}, {}
    export(output, selection, records, run)
    for story in selection["stories"]:
        if not set(story["pairs"]) <= set(proofs):
            continue
        for key in story["pairs"]:
            if key not in comparisons:
                comparisons[key] = compare_pair(output, key, proofs[key], run)
        results = [comparisons[key] for key in story["pairs"]]
        incomplete = any(value["status"] != "complete" for value in results)
        value = {**{k: story[k] for k in ("row_id", "source", "partition")},
                 "status": "pending" if incomplete else "complete",
                 "reasons": sorted({reason for result in results for reason in result["reasons"]}),
                 "transitions": [] if incomplete else [change for result in results for change in result["transitions"]],
                 "pairs": {key: sha(output / "comparisons" / key / "record.json") for key in story["pairs"]}}
        records[story["row_id"]] = bundles.save(
            output / "stories" / digest(story["row_id"]),
            {"run_sha256": digest(run), "story_sha256": digest(story)}, value)
        export(output, selection, records, run)
        print(story["row_id"] + ": " + value["status"], flush=True)
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("fetch", "process"), required=True)
    parser.add_argument("--prepared", type=Path, required=True, help="Read-only sealed native preparation.")
    parser.add_argument("--output", type=Path, required=True, help="New independent experiment output.")
    parser.add_argument("--scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--pair", help="One existing pair key for isolated qualification only.")
    args = parser.parse_args()
    args.prepared, args.output = args.prepared.resolve(), args.output.resolve()
    for protected in (REPO, args.prepared):
        if args.output.is_relative_to(protected) or protected.is_relative_to(args.output):
            parser.error("Output must be outside source and frozen inputs.")
    if args.stage == "process":
        for name in ("GITHUB_TOKEN", "GH_TOKEN"):
            os.environ.pop(name, None)
    selection = load_prepared(args.prepared)
    keys = [args.pair] if args.pair else sorted(selection["pairs"])
    if any(key not in selection["pairs"] for key in keys):
        parser.error("Unknown prepared pair.")
    proofs = {key: read(args.prepared / "pairs" / key / "proof.json") for key in keys}
    run = {"engine": engine(), "preparation_sha256": sha(args.prepared / "prepared.json"),
           "cohort_sha256": digest(selection), "pair_selection": args.pair,
           "scope": "experimental custom rules on complete changed files; not native study labels"}
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / "process.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        immutable(args.output / "run.json", run)
        immutable(args.output / "cohort.json", selection)
        write(args.output / "status.json", {"stage": args.stage, "state": "running", "at": time.time()})
        try:
            if args.stage == "fetch":
                client = GitHubFiles(args.output / "tree-cache")
                for key, proof in proofs.items():
                    value = fetch_pair(args.output, key, proof, run, client, args.scratch)
                    print(proof["url"] + ": " + value["status"], flush=True)
                immutable(args.output / "fetch_complete.json", {
                    "run_sha256": digest(run),
                    "records": {key: sha(args.output / "fetched" / key / "record.json") for key in proofs}})
            else:
                process(args.output, selection, proofs, run)
        except Exception as error:
            write(args.output / "status.json", {"stage": args.stage, "state": "failed",
                                               "error_type": type(error).__name__, "at": time.time()})
            raise
        write(args.output / "status.json", {"stage": args.stage, "state": "succeeded", "at": time.time()})


if __name__ == "__main__":
    main()

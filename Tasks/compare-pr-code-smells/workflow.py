"""Resumable PR comparisons and whole-story exports on unchanged partitions."""

from collections import Counter
from pathlib import Path
import csv
import io
import os

import analysis
import bundles
import matching
import pairs
import parser_tools
from shared import Incomplete, PROTOCOL, after, digest, immutable, population, read, sha, source_hash, tools, write


STATES = ("introduced", "resolved", "persisting")


def context(args, common, detectors):
    installation = tools.verify_installation(args.tools)
    parsers = parser_tools.verify(args.parser_tools)
    profile = detectors.load_profile(args.java_profile)
    tool = detectors.qualified(args.storage, profile)
    binding = {"protocol": PROTOCOL, "source_sha256": source_hash(),
               "runtime_sha256": common.source_hash(), "installation_sha256": digest(installation),
               "java_adapter_sha256": sha(Path(detectors.__file__)),
               "parser_installation_sha256": digest(parsers), "java_profile_sha256": digest(profile),
               "java_qualification_sha256": sha(tool / "qualified.json"),
               "qualifications": {lang: digest(tools.require_qualified(args.tools, lang))
                                  for lang in ("python", "csharp")}}
    return binding, after.catalog(profile), profile, tool


def compare_sides(proof, before, after_side):
    reasons = [name + ":" + reason for name, value in (("before", before), ("after", after_side))
               for reason in value["reasons"]]
    if before["status"] != "complete" or after_side["status"] != "complete":
        return {"status": "pending", "reasons": sorted(set(reasons)), "transitions": []}
    try:
        changes = matching.transitions(before["findings"], after_side["findings"],
                                       before["indexes"], after_side["indexes"], proof["files"])
    except Incomplete as error:
        return {"status": "pending", "reasons": [str(error)], "transitions": []}
    return {"status": "complete", "reasons": [], "transitions": changes}


def pair_result(args, key, proof, run, targets, profile, tool, common, detectors):
    identity = {"run_sha256": digest(run), "proof_sha256": digest(proof)}
    directory = args.output / "pairs" / key
    result = {"url": proof["url"], "side_records": {}, "transitions": [], "reasons": []}
    if proof["status"] != "ready":
        result.update(status="pending", reasons=[proof["reason"]])
    elif any(f["before"] and f["after"] and f["before_language"] != f["after_language"]
             for f in proof["files"]):
        result.update(status="pending", reasons=["language_transition_not_qualified"])
    else:
        sides = {}
        for name in ("before", "after"):
            sides[name] = analysis.side(args, key, proof, name, run, targets, profile, tool, common, detectors)
            result["side_records"][name] = sha(directory / name / "record.json")
        result.update(compare_sides(proof, sides["before"], sides["after"]))
    return bundles.save(directory / "comparison", identity, result)


def aggregate(story, results, run, selection):
    languages = sorted({f[side + "_language"] for key in story["pairs"]
                        for f in pairs.supported_files(selection["pairs"][key]["value"]["files"])
                        for side in ("before", "after") if f[side + "_language"]})
    incomplete = [key for key in story["pairs"] if results[key]["status"] != "complete"]
    changes = {state: sorted({change["target"] for key in story["pairs"]
                             for change in results[key]["transitions"] if change["state"] == state})
               if not incomplete else [] for state in STATES}
    return {"row_id": story["row_id"], "source": story["source"], "partition": story["partition"],
            "status": "pending" if incomplete else "complete", "languages": languages,
            "reasons": sorted({reason for key in incomplete for reason in results[key]["reasons"]}),
            "changes": changes, "pairs": {key: digest(results[key]) for key in story["pairs"]},
            "story_sha256": digest(story), "run_sha256": digest(run)}


def labels(story, targets):
    return {state + "::" + key:
            (None if story["status"] != "complete" else
             int(bool(story["changes"][state])) if key == "any_supported_smell" else
             int(key in story["changes"][state]) if spec["language"] in story["languages"] else None)
            for state in STATES for key, spec in targets.items()}


def csv_export(path, fields, rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fields)
    writer.writeheader()
    writer.writerows(rows)
    temporary = path.with_suffix(".csv.tmp")
    temporary.write_text(stream.getvalue())
    os.replace(temporary, path)


def export(output, selection, targets, run, validated, comparisons):
    rows = []
    for story in selection["stories"]:
        row = validated.get(story["row_id"], {**story, "status": "not_processed",
                                            "reasons": ["not_processed"]})
        rows.append({**{key: row[key] for key in ("row_id", "source", "partition", "status")},
                     "reason": "; ".join(row["reasons"]), **labels(row, targets)})
    csv_export(output / "story_labels.csv", list(rows[0]), rows)
    pr_rows = [{"pair_id": key, "url": value["url"], "status": value["status"],
                "reason": "; ".join(value["reasons"]),
                **{state: (sum(t["state"] == state for t in value["transitions"])
                            if value["status"] == "complete" else None) for state in STATES}}
               for key, value in sorted(comparisons.items())]
    csv_export(output / "pr_comparisons.csv", ["pair_id", "url", "status", "reason", *STATES], pr_rows)
    sources = {}
    for source in population.EXPECTED:
        counts = Counter(row["status"] for row in rows if row["source"] == source)
        sources[source] = {"counts": dict(counts), "minimum_labeled_stories": 100,
                           "meets_story_count_minimum": counts["complete"] >= 100}
    write(output / "progress.json", {
        "run_sha256": digest(run), "sources": sources, "processed": len(validated),
        "total": len(rows), "scan_complete": len(validated) == len(rows),
        "labels_sha256": sha(output / "story_labels.csv"),
        "pr_comparisons_sha256": sha(output / "pr_comparisons.csv")})


def process(args, common, evidence, detectors):
    selection = pairs.select(args.study, args.analysis, common, evidence)
    immutable(args.output / "cohort.json", selection)
    prepared = pairs.validate_prepared(args.output, selection)
    binding, targets, profile, tool = context(args, common, detectors)
    qualification = bundles.load(args.parser_tools / "comparisons" / digest(binding), binding)
    if qualification["status"] != "succeeded":
        raise ValueError("Native before/after qualification is required.")
    run = {**binding, "prepared_sha256": digest(prepared), "catalog_sha256": digest(targets),
           "comparison_qualification_sha256": digest(qualification)}
    immutable(args.output / "run.json", run)
    immutable(args.output / "catalog.json", targets)
    comparisons, validated = {}, {}

    def compute(story):
        for key in story["pairs"]:
            if key not in comparisons:
                proof = read(args.output / "pairs" / key / "proof.json")
                comparisons[key] = pair_result(args, key, proof, run, targets, profile, tool, common, detectors)
        result = aggregate(story, comparisons, run, selection)
        identity = {"run_sha256": digest(run), "story_sha256": digest(story)}
        result = bundles.save(args.output / "stories" / digest(story["row_id"]), identity, result)
        validated[story["row_id"]] = result
        return result

    for story in selection["stories"]:
        if (args.output / "stories" / digest(story["row_id"])).exists():
            compute(story)
    processed = 0
    for story in selection["stories"]:
        if story["row_id"] in validated or (args.source and story["source"] != args.source):
            continue
        if args.story and story["row_id"] != args.story:
            continue
        result = compute(story)
        processed += 1
        export(args.output, selection, targets, run, validated, comparisons)
        print(f"{story['row_id']}: {result['status']} ({'; '.join(result['reasons'])})", flush=True)
        if args.limit and processed >= args.limit:
            break
    export(args.output, selection, targets, run, validated, comparisons)

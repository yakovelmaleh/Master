#!/usr/bin/env python3
"""Separately versioned, sequential detection for the approved 860-story subset."""

import argparse
from collections import Counter
from contextlib import contextmanager
import csv
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

import cohort
import tools
from tools import digest, immutable, read, sha, write


def catalog(java_profile):
    result = {"any_supported_smell": {"language": None}}
    for category, names in sorted(java_profile["catalog"].items()):
        for name in names:
            result["java.designite." + category + "." + name] = {
                "language": "java", "category": category, "smell": name}
    for language, spec in read(tools.TASK / "catalog.json").items():
        if language == "schema":
            continue
        for rule, detail in spec["rules"].items():
            result[language + "." + spec["tool"] + "." + rule] = {
                "language": language, "rule": rule, **detail}
    return result


def labels(record, targets):
    if record["status"] != "complete":
        return {key: None for key in targets}
    return {key: (int(bool(record["smells"])) if key == "any_supported_smell" else
                  int(key in record["smells"]) if spec["language"] in record["languages"] else None)
            for key, spec in targets.items()}


def native_key(info, language, run):
    return {"repository": info["repository"], "revision": info["revision"], "language": language,
            "run_sha256": digest(run)}


@contextmanager
def java_environment(home):
    original = dict(os.environ)
    clean = tools.environment(home)
    try:
        os.environ.clear()
        os.environ.update(clean)
        yield
    finally:
        os.environ.clear()
        os.environ.update(original)


def load_native(directory, identity):
    value = read(directory / "result.json")
    if value["identity"] != identity:
        raise ValueError("Native revision identity changed.")
    for name, expected in value["artifacts"].items():
        if sha(directory / name) != expected:
            raise ValueError("Native result artifact changed.")
    snapshot = read(directory / "snapshot.json")
    if (snapshot["repository"], snapshot["revision"]) != (identity["repository"], identity["revision"]):
        raise ValueError("Native snapshot identity changed.")
    files = {p for p in snapshot["files"] if cohort.EXTENSIONS.get(Path(p).suffix.lower()) == identity["language"]}
    result = read(directory / "native.json")
    tools.validate_report(result, identity["language"], files)
    return result, snapshot


def save_native(directory, identity, snapshot, output):
    directory.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="portable-", dir=directory.parent) as temporary:
        temporary = Path(temporary)
        for name in ("native.json", "stdout.log", "stderr.log"):
            shutil.copy2(output / name, temporary / name)
        write(temporary / "snapshot.json", snapshot)
        value = {"identity": identity, "artifacts": {p.name: sha(p) for p in temporary.iterdir()}}
        write(temporary / "result.json", value)
        load_native(temporary, identity)
        os.rename(temporary, directory)
    return load_native(directory, identity)


def revision(args, info, run, java_profile, java_tool, common, evidence, detectors, streaming):
    failure_path = args.output / "snapshot_failures" / (digest({
        "repository": info["repository"], "revision": info["revision"]}) + ".json")
    if failure_path.exists():
        raise evidence.EvidenceExcluded(read(failure_path)["reason"])
    results, missing = {}, []
    languages = set(info["files"].values())
    for language in sorted(languages):
        if language == "java":
            for root in (args.output / "java", args.study):
                directory = streaming.revision_directory(root, info["repository"], info["revision"], java_profile)
                if (directory / "result.json").exists():
                    value = streaming.load_revision(root, info["repository"], info["revision"], java_profile)
                    if root == args.study:
                        target = streaming.revision_directory(args.output / "java", info["repository"],
                                                              info["revision"], java_profile)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with tempfile.TemporaryDirectory(prefix="java-import-", dir=target.parent) as staging:
                            staged = Path(staging) / target.name
                            shutil.copytree(directory, staged)
                            streaming.validate_revision(staged, java_profile, value)
                            os.rename(staged, target)
                        directory = target
                        value = streaming.load_revision(args.output / "java", info["repository"],
                                                        info["revision"], java_profile)
                    results[language] = (value, read(directory / "audit/snapshot.json"), directory)
                    break
            else:
                missing.append(language)
        else:
            identity = native_key(info, language, run)
            directory = args.output / "revisions" / digest(identity)
            if (directory / "result.json").exists():
                value, snapshot = load_native(directory, identity)
                results[language] = (value, snapshot, directory)
            else:
                missing.append(language)
    if missing:
        with tempfile.TemporaryDirectory(prefix="oss-story-revision-", dir=args.scratch) as temporary:
            temporary = Path(temporary)
            print(f"Fetching {info['repository']}@{info['revision']} ({','.join(missing)})", flush=True)
            for attempt in range(4):
                try:
                    cache, snapshot = evidence.snapshot(temporary, info["repository"], info["revision"])
                    break
                except evidence.EvidenceExcluded as error:
                    reason = str(error)
                    if reason in {"archive_http_" + str(code) for code in (429, 500, 502, 503, 504)}:
                        if attempt == 3:
                            raise RuntimeError("Transient snapshot service failure; resume this run.") from error
                        time.sleep(2 ** (attempt + 1))
                    else:
                        immutable(failure_path, {"repository": info["repository"],
                                                 "revision": info["revision"], "reason": reason})
                        raise
            source = cache / "source"
            common.verify_tree(source, snapshot["files"])
            for language in missing:
                output = temporary / language / "output"
                output.parent.mkdir(parents=True)
                if language == "java":
                    try:
                        with java_environment(temporary / "java-home"):
                            result = {"status": "analyzed",
                                      **detectors.execute(java_tool, java_profile, source, output, best_effort=True)}
                    except (detectors.NativeAnalysisIncomplete, detectors.ReportAttributionIncomplete) as error:
                        result = {"status": "incomplete", "coverage": [], "findings": [],
                                  "reasons": getattr(error, "reasons", ["report_attribution"])}
                    except Exception:
                        failure = args.output / "errors" / digest(streaming.revision_identity(
                            info["repository"], info["revision"], java_profile))
                        failure.mkdir(parents=True, exist_ok=True)
                        for suffix in (".out", ".err"):
                            log = output.with_suffix(suffix)
                            if log.is_file():
                                shutil.copy2(log, failure / ("native" + suffix))
                        write(failure / "snapshot.json", snapshot)
                        raise
                    result = streaming.save_revision(args.output / "java", info["repository"], info["revision"],
                                                     java_profile, source, cache / "manifest.json", output, result)
                    directory = streaming.revision_directory(args.output / "java", info["repository"],
                                                             info["revision"], java_profile)
                else:
                    identity = native_key(info, language, run)
                    directory = args.output / "revisions" / digest(identity)
                    try:
                        tools.invoke(args.tools, language, source, output)
                    except Exception:
                        failure = args.output / "errors" / digest(identity)
                        failure.mkdir(parents=True, exist_ok=True)
                        for name in ("stdout.log", "stderr.log", "native.json"):
                            if (output / name).is_file():
                                shutil.copy2(output / name, failure / name)
                        write(failure / "snapshot.json", snapshot)
                        raise
                    common.verify_original_files(source, snapshot["files"])
                    result, _ = save_native(directory, identity, snapshot, output)
                results[language] = (result, snapshot, directory)
    return results


def story_result(args, story, run, targets, java_profile, java_tool, common, evidence, detectors, streaming):
    references = story["evidence"]
    result = {"row_id": story["row_id"], "source": story["source"], "partition": story["partition"],
              "run_sha256": digest(run), "story_sha256": digest(story), "analyses": {},
              "languages": sorted({language for info in references["revisions"] for language in info["files"].values()}),
              "smells": [], "status": "complete", "reasons": []}
    fatal = set(references["reasons"]) - cohort.BENIGN
    if fatal or not references["revisions"]:
        return {**result, "status": "excluded", "reasons": sorted(fatal or {"no_supported_code_evidence"})}
    smells, failures = set(), []
    for info in references["revisions"]:
        try:
            results = revision(args, info, run, java_profile, java_tool, common, evidence, detectors, streaming)
        except evidence.EvidenceExcluded as error:
            failures.append(str(error))
            continue
        for language, (value, snapshot, directory) in results.items():
            result["analyses"][directory.relative_to(args.output).as_posix()] = sha(directory / "result.json")
            required = {p for p, lang in info["files"].items() if lang == language}
            if not required <= snapshot["files"].keys() or not required <= set(value["coverage"]):
                failures.append(language + ":uncovered_changed_files")
                continue
            for finding in value["findings"]:
                if finding["path"] not in required:
                    continue
                for name, spec in targets.items():
                    if spec["language"] != language:
                        continue
                    if ((language == "java" and (spec["category"], spec["smell"]) ==
                         (finding["category"], finding["smell"])) or
                            (language != "java" and spec["rule"] == finding["rule"])):
                        smells.add(name)
    if failures:
        result.update(status="pending", reasons=sorted(set(failures)))
    else:
        result["smells"] = sorted(smells)
    return result


def export(output, stories, targets, run, validated):
    records = []
    for story in stories:
        value = validated.get(story["row_id"], {
            "row_id": story["row_id"], "source": story["source"], "partition": story["partition"],
            "status": "pending", "reasons": ["not_processed"], "smells": [], "languages": []})
        records.append(value)
    rows = [{**{key: r[key] for key in ("row_id", "source", "partition", "status")},
             "reason": "; ".join(r["reasons"]), **labels(r, targets)} for r in records]
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, ["row_id", "source", "partition", "status", "reason", *targets])
    writer.writeheader()
    writer.writerows(rows)
    temporary = output / "story_labels.csv.tmp"
    temporary.write_text(stream.getvalue())
    os.replace(temporary, output / "story_labels.csv")
    summary = {}
    for source in cohort.EXPECTED:
        counts = Counter(r["status"] for r in records if r["source"] == source)
        summary[source] = {"counts": dict(counts), "minimum_labeled_stories": 100,
                           "meets_story_count_minimum": counts["complete"] >= 100}
    write(output / "progress.json", {"run_sha256": digest(run), "sources": summary,
                                     "labels_sha256": sha(output / "story_labels.csv")})


def process(args, common, evidence, detectors, streaming):
    selection = cohort.validate_cohort(args.study, args.analysis, args.output, common, evidence)
    tools.verify_installation(args.tools)
    qualifications = {language: digest(tools.require_qualified(args.tools, language))
                      for language in ("python", "csharp")}
    java_profile = detectors.load_profile(args.java_profile)
    java_tool = detectors.qualified(args.storage, java_profile)
    targets = catalog(java_profile)
    run = {"task_sha256": tools.task_hash(), "cohort_sha256": digest(selection),
           "catalog_sha256": digest(targets), "qualifications": qualifications,
           "java_profile_sha256": digest(java_profile),
           "java_qualification_sha256": sha(java_tool / "qualified.json")}
    immutable(args.output / "run.json", run)
    immutable(args.output / "catalog.json", targets)
    stories = selection["stories"]
    processed = 0
    validated = {}
    for story in stories:
        path = args.output / "stories" / (digest(story["row_id"]) + ".json")
        if not path.exists():
            continue
        saved = read(path)
        if saved["run_sha256"] != digest(run) or saved["story_sha256"] != digest(story):
            raise ValueError("Story checkpoint identity changed.")
        recomputed = story_result(args, story, run, targets, java_profile, java_tool,
                                  common, evidence, detectors, streaming)
        if recomputed != saved:
            raise ValueError("Story checkpoint differs from preserved evidence; use a new run.")
        validated[story["row_id"]] = saved
    for story in stories:
        if args.source and story["source"] != args.source:
            continue
        path = args.output / "stories" / (digest(story["row_id"]) + ".json")
        if path.exists():
            saved = read(path)
        else:
            saved = story_result(args, story, run, targets, java_profile, java_tool,
                                 common, evidence, detectors, streaming)
            immutable(path, saved)
            processed += 1
        validated[story["row_id"]] = saved
        export(args.output, stories, targets, run, validated)
        print(f"{story['row_id']}: {saved['status']} ({'; '.join(saved['reasons'])})", flush=True)
        if args.limit and processed >= args.limit:
            break
    export(args.output, stories, targets, run, validated)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, choices=("setup", "qualify", "initialize", "process"))
    for name in ("tools", "parent-repo", "study", "analysis", "output", "storage", "java-profile"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--source", choices=tuple(cohort.EXPECTED))
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive.")
    args.scratch = args.scratch.resolve()
    if not args.scratch.is_dir() or args.scratch.is_relative_to(Path.home()):
        parser.error("--scratch must exist outside the home directory (worker-local /tmp is recommended).")
    if args.stage in ("setup", "qualify"):
        if args.tools is None:
            parser.error("--tools is required.")
        if args.stage == "setup":
            tools.setup(args.tools.resolve())
        else:
            tools.qualify(args.tools.resolve(), args.scratch.resolve())
        return
    for name in ("parent_repo", "study", "analysis", "output"):
        if getattr(args, name) is None:
            parser.error("--" + name.replace("_", "-") + " is required.")
        setattr(args, name, getattr(args, name).resolve())
    if any(args.output.is_relative_to(path) for path in (args.study, args.analysis, tools.TASK)):
        parser.error("Output must be outside the frozen parent, metadata analysis and task directory.")
    sys.path.insert(0, str(args.parent_repo))
    from Code_Smells_Detection.runtime import common, detectors, evidence, streaming
    with common.lock(args.output / "process.lock"):
        if args.stage == "initialize":
            cohort.initialize(args.study, args.analysis, args.output, common, evidence)
        else:
            for name in ("tools", "storage", "java_profile"):
                if getattr(args, name) is None:
                    parser.error("--" + name.replace("_", "-") + " is required.")
                setattr(args, name, getattr(args, name).resolve())
            write(args.output / "status.json", {"state": "running", "started_at": time.time()})
            try:
                process(args, common, evidence, detectors, streaming)
            except Exception as error:
                write(args.output / "status.json", {"state": "failed", "error_type": type(error).__name__,
                                                   "finished_at": time.time()})
                raise
            write(args.output / "status.json", {"state": "succeeded", "finished_at": time.time()})


if __name__ == "__main__":
    main()

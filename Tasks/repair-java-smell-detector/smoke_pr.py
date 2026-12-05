"""Read a prepared PR proof; run a separate repair experiment, never resume production."""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace

from build import sha


def reparse_sides(previous, args, proof, run, profile, targets, common, detectors):
    import analysis
    import bundles
    import snapshots
    from shared import digest, read, write

    prior_run = read(previous / "run.json")
    if (prior_run["profile_sha256"] != digest(profile) or
            prior_run["proof_sha256"] != proof["proof_sha256"]):
        raise ValueError("Saved native reports belong to another tool/profile or PR proof.")
    key = digest(proof["url"])
    for side in ("before", "after"):
        prior = previous / "pairs" / key / side
        old = bundles.load(prior, {"run_sha256": digest(prior_run),
                                  "proof_sha256": digest(proof), "side": side})
        required = {f[side]: f[side + "_language"] for f in proof["files"] if f[side + "_language"]}
        if set(required.values()) != {"java"}:
            raise ValueError("Native report replay is restricted to Java-only sides.")
        with tempfile.TemporaryDirectory(prefix="reparse-pr-", dir=args.scratch) as temporary:
            temporary = Path(temporary)
            cache, snapshot = snapshots.snapshot(temporary / "snapshot", proof["repository"], proof[side])
            source = cache / "source"
            if snapshot["files"] != old["source_files"]:
                raise ValueError("Replayed snapshot differs from the original native input.")
            artifacts = temporary / "audit"
            shutil.copytree(prior / "audit", artifacts)
            native_dir = artifacts / "native/java"
            messages = "\n".join((native_dir / ("output" + suffix)).read_text(errors="replace")
                                 for suffix in (".out", ".err"))
            detectors.check_native_messages(messages, profile, best_effort=True)
            value = detectors.parse_reports(native_dir / "output", source, profile)
            write(native_dir / "native.json", value)
            reasons = [name + ":uncovered_changed_file" for name in sorted(set(required) - set(value["coverage"]))]
            reasons += [name + ":incomplete_entity_index" for name, item in old["indexes"].items()
                        if item["status"] != "complete"]
            result = {**old, "status": "pending" if reasons else "complete", "reasons": sorted(reasons),
                      "findings": analysis.normalize(value, "java", set(required), source, targets)}
            write(artifacts / "reparse.json", {"prior_record_sha256": sha(prior / "record.json"),
                                             "prior_run_sha256": digest(prior_run),
                                             "runtime_sha256": common.source_hash()})
            common.verify_original_files(source, old["source_files"])
            bundles.save(args.output / "pairs" / key / side,
                         {"run_sha256": digest(run), "proof_sha256": digest(proof), "side": side},
                         result, artifacts)
            print(f"{side}: verified saved native reports reparsed; {result['status']}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("runtime", "qualification", "build", "proof", "tools", "parser-tools",
                 "output", "scratch", "jdk"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--reparse-from", type=Path,
                        help="Reuse hash-verified native reports from an identical-profile smoke run.")
    options = parser.parse_args()
    for name in vars(options):
        if getattr(options, name) is not None:
            setattr(options, name, getattr(options, name).resolve())
    task = Path(__file__).resolve().parents[1] / "compare-pr-code-smells"
    sys.path.insert(0, str(task))
    import workflow
    from shared import after, digest, immutable, read, runtime, source_hash, write

    qualification = read(options.qualification / "qualification.json")
    jar = options.build / "DesigniteJavaNumericRepair.jar"
    if qualification["status"] != "succeeded" or sha(jar) != qualification["manifest"]["repaired_sha256"]:
        raise ValueError("Repair is not qualified.")
    for name, checksum in qualification["reports"].items():
        if sha(options.qualification / name) != checksum:
            raise ValueError("Qualification artifact changed.")
    proof = read(options.proof)
    if proof["status"] != "ready" or digest({k: v for k, v in proof.items()
                                            if k != "proof_sha256"}) != proof["proof_sha256"]:
        raise ValueError("PR proof is not ready or checksum differs.")
    options.output.mkdir(parents=True, exist_ok=False)
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        os.environ.pop(name, None)
    common, _, detectors, _ = runtime(options.runtime)
    profile = read(options.qualification / "profile.json")
    profile["command"] = [str(options.jdk / "bin/java"), "-jar", str(jar),
                          "-i", "{input}", "-o", "{output}"]
    args = SimpleNamespace(output=options.output, scratch=options.scratch,
                           tools=options.tools, parser_tools=options.parser_tools)
    run = {"mode": "isolated-numeric-repair-smoke", "profile_sha256": digest(profile),
           "qualification_sha256": sha(options.qualification / "qualification.json"),
           "proof_sha256": proof["proof_sha256"], "source_sha256": source_hash(),
           "driver_sha256": sha(Path(__file__)), "runtime_sha256": common.source_hash()}
    if options.reparse_from:
        run["reparse_from_run_sha256"] = sha(options.reparse_from / "run.json")
    immutable(options.output / "run.json", run)
    key = digest(proof["url"])
    immutable(options.output / "pairs" / key / "proof.json", proof)
    targets = after.catalog(profile)
    if options.reparse_from:
        reparse_sides(options.reparse_from, args, proof, run, profile, targets, common, detectors)
    result = workflow.pair_result(args, key, proof, run, targets, profile, options.build, common, detectors)
    repeat = workflow.pair_result(args, key, proof, run, targets, profile, options.build, common, detectors)
    if repeat != result:
        raise AssertionError("Resume did not reproduce the result.")
    summary = {"url": proof["url"], "status": result["status"], "reasons": result["reasons"],
               "transitions": {state: sum(t["state"] == state for t in result["transitions"])
                               for state in workflow.STATES}, "resume_reproduced": True}
    for side in ("before", "after"):
        record = read(options.output / "pairs" / key / side / "record.json")
        summary[side] = {"status": record["value"]["status"], "reasons": record["value"]["reasons"]}
    write(options.output / "smoke.json", summary)
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if result["status"] == "complete" else 2


if __name__ == "__main__":
    sys.exit(main())

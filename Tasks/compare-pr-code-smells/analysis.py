"""Sequential source analysis using the unchanged qualified native detectors."""

from collections import defaultdict
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

import bundles
import parser_tools
import snapshots
from shared import Incomplete, TASK, after, blob_sha, digest, read, sha, tools, write


def invoke_python(root, source, output):
    output.mkdir(parents=True)
    with (output / "stdout.log").open("w") as stdout, (output / "stderr.log").open("w") as stderr:
        subprocess.run([str(root / "python/bin/python"), "-I", "-B",
                        str(TASK / "python_comparison_runner.py"), str(source),
                        str(tools.TASK / "catalog.json"), str(output / "native.json")],
                       cwd=output, env=tools.environment(output / "home"),
                       stdout=stdout, stderr=stderr, check=True, timeout=14400)
    value = read(output / "native.json")
    tools.validate_report(value, "python", {p.relative_to(source).as_posix() for p in source.rglob("*.py")})
    return value


def normalize(value, language, required, source, targets):
    objects = defaultdict(list)
    if language == "python":
        for message in value["native_messages"]:
            path = Path(message["absolutePath"])
            try:
                name = path.relative_to(source).as_posix()
            except ValueError:
                raise ValueError("Native diagnostic escaped the source snapshot.")
            objects[(name, message["messageId"], message["line"])].append(message["obj"])
    findings = []
    for native in value["findings"]:
        if native["path"] not in required:
            continue
        target = [key for key, spec in targets.items() if spec["language"] == language and (
            (language == "java" and (spec["category"], spec["smell"]) ==
             (native["category"], native["smell"])) or
            (language != "java" and spec["rule"] == native["rule"]))]
        if len(target) != 1:
            raise ValueError("Native finding has no unique approved target.")
        finding = {**native, "language": language, "target": target[0]}
        if language == "python":
            names = objects[(native["path"], native["rule"], native["line"])]
            if len(names) != 1:
                raise Incomplete("ambiguous_native_python_object")
            finding["object"] = names[0]
        findings.append(finding)
    return findings


def copy_reports(source, destination):
    destination.mkdir(parents=True, exist_ok=True)
    for path in source.rglob("*"):
        relative = path.relative_to(source)
        if "home" in relative.parts:
            continue
        if path.is_symlink():
            raise ValueError("Native report contains an unexpected link.")
        if path.is_file() and (path.suffix in (".csv", ".json", ".log", ".out", ".err") or
                               path.name == "controlled-pylintrc"):
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def analyze_source(args, source, required, artifacts, targets, java_profile, java_tool, common, detectors):
    original = {p.relative_to(source).as_posix(): sha(p) for p in source.rglob("*") if p.is_file()}
    indexes = parser_tools.index(args.parser_tools, source, required, artifacts / "index")
    findings, reasons = [], []
    for name, item in indexes.items():
        if item["status"] != "complete":
            reasons.append(name + ":incomplete_entity_index")
    with tempfile.TemporaryDirectory(prefix="native-pr-", dir=args.scratch) as temporary:
        temporary = Path(temporary)
        for language in sorted(set(required.values())):
            work = temporary / language
            work.mkdir()
            output = work / "output"
            try:
                if language == "java":
                    try:
                        with after.java_environment(work / "home"):
                            value = detectors.execute(java_tool, java_profile, source, output, best_effort=True)
                    except (detectors.NativeAnalysisIncomplete, detectors.ReportAttributionIncomplete) as error:
                        value = {"coverage": [], "findings": [],
                                 "reasons": getattr(error, "reasons", ["report_attribution"])}
                    write(work / "native.json", value)
                elif language == "python":
                    value = invoke_python(args.tools, source, output)
                else:
                    value = tools.invoke(args.tools, language, source, output)
            finally:
                copy_reports(work, artifacts / "native" / language)
            common.verify_original_files(source, original)
            reasons.extend(language + ":native:" + reason for reason in value.get("reasons", []))
            needed = {p for p, lang in required.items() if lang == language}
            missing = needed - set(value["coverage"])
            reasons.extend(p + ":uncovered_changed_file" for p in sorted(missing))
            try:
                findings.extend(normalize(value, language, needed, source, targets))
            except Incomplete as error:
                reasons.append(str(error))
    return {"status": "pending" if reasons else "complete", "reasons": sorted(set(reasons)),
            "indexes": indexes, "findings": findings, "source_files": original}


def side(args, key, proof, name, run, targets, java_profile, java_tool, common, detectors):
    identity = {"run_sha256": digest(run), "proof_sha256": digest(proof), "side": name}
    destination = args.output / "pairs" / key / name
    if destination.exists():
        return bundles.load(destination, identity)
    required = {f[name]: f[name + "_language"] for f in proof["files"] if f[name + "_language"]}
    empty = {"status": "complete", "reasons": [], "indexes": {}, "findings": [], "source_files": {}}
    if not required:
        return bundles.save(destination, identity, {**empty, "absence": "verified_diff_no_applicable_files"})
    with tempfile.TemporaryDirectory(prefix="pr-side-", dir=args.scratch) as temporary:
        temporary = Path(temporary)
        artifacts = temporary / "audit"
        artifacts.mkdir()
        try:
            print(f"{name}: {proof['repository']}@{proof[name]}", flush=True)
            cache, snapshot = snapshots.snapshot(temporary / "snapshot", proof["repository"], proof[name])
            write(artifacts / "snapshot.json", snapshot)
            source = cache / "source"
            blobs = {}
            for filename in required:
                if filename not in snapshot["original_files"]:
                    raise Incomplete("changed_file_missing_or_not_regular:" + filename)
                blobs[filename] = blob_sha((source / filename).read_bytes())
            for file in proof["files"]:
                if file[name] not in required:
                    continue
                if name == "after" or file["status"] == "removed":
                    if blobs[file[name]] != file["blob_sha"]:
                        raise Incomplete("changed_file_blob_mismatch:" + file[name])
            write(artifacts / "changed_blobs.json", blobs)
            value = analyze_source(args, source, required, artifacts, targets, java_profile,
                                   java_tool, common, detectors)
            common.verify_original_files(source, snapshot["files"])
        except Incomplete as error:
            value = {**empty, "status": "pending", "reasons": [str(error)]}
        except Exception as error:
            bundles.save(args.output / "errors" / uuid.uuid4().hex, identity,
                         {"error_type": type(error).__name__}, artifacts)
            raise
        return bundles.save(destination, identity, value, artifacts)

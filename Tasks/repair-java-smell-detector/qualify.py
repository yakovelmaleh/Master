"""Reproduce the original numeric bug and qualify the isolated repaired binary."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys

from build import ORIGINAL_SHA256, sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("runtime", "profile", "original", "build", "jdk", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name in vars(args):
        setattr(args, name, getattr(args, name).resolve())
    sys.path.insert(0, str(args.runtime))
    from Code_Smells_Detection.runtime import detectors
    if sha(args.original) != ORIGINAL_SHA256:
        raise ValueError("Original binary changed.")
    manifest = json.loads((args.build / "manifest.json").read_text())
    repaired = args.build / "DesigniteJavaNumericRepair.jar"
    if sha(repaired) != manifest["repaired_sha256"]:
        raise ValueError("Repaired binary changed.")
    args.output.mkdir(parents=True, exist_ok=False)
    profile = detectors.load_profile(args.profile)

    def run(jar, source, destination):
        spec = {**profile, "command": [str(args.jdk / "bin/java"), "-jar", str(jar),
                                      "-i", "{input}", "-o", "{output}"]}
        if jar == repaired:
            spec["artifacts"] = [{"name": jar.name, "sha256": sha(jar)}]
        return detectors.execute(jar.parent, spec, source, destination, best_effort=True)

    controls = args.output / "controls"
    controls.mkdir()
    (controls / "Ordinary.java").write_text(
        "package controls;\npublic class Ordinary {\n"
        "public int calculate(int a,int b,int c,int d,int e,int f,int g) { return 42; }\n"
        "public int zero() {return 0;}\npublic int one() {return 1;}\n"
        "public int[] array() {return new int[]{2,3};}\n}\n")
    (controls / "DefaultPackage.java").write_text(
        "public class DefaultPackage { public int value() { return 0; } }\n")
    old = run(args.original, controls, args.output / "control-old")
    new = run(repaired, controls, args.output / "control-new")
    if old != new or not old["coverage"] or not old["findings"]:
        raise AssertionError("Repair changed ordinary findings/coverage or controls are ineffective.")
    # Compare every metric and smell report, not only normalized selected findings.
    for filename in ("typeMetrics.csv", "methodMetrics.csv", "designCodeSmells.csv",
                     "implementationCodeSmells.csv"):
        with (args.output / "control-old" / filename).open() as left, (
                args.output / "control-new" / filename).open() as right:
            if list(csv.DictReader(left)) != list(csv.DictReader(right)):
                raise AssertionError("Unrelated native output changed: " + filename)
    literals = args.output / "literals"
    literals.mkdir()
    cases = {"Binary": ("int", "0b10000000"), "Hex": ("long", "0xff51afd7ed558ccdL"),
             "HexFloat": ("double", "0x1.fp3"), "OctalOne": ("int", "01"),
             "OctalMagic": ("int", "077")}
    for name, (kind, token) in cases.items():
        (literals / (name + ".java")).write_text(
            f"package controls;\npublic class {name} {{ public {kind} value() {{return {token};}} }}\n")
    try:
        run(args.original, literals, args.output / "literals-old")
    except detectors.NativeAnalysisIncomplete as error:
        if error.reasons != ["magic_number_literal"]:
            raise
    else:
        raise AssertionError("Original failure was not reproduced.")
    result = run(repaired, literals, args.output / "literals-new")
    actual = {f["path"] for f in result["findings"] if f["smell"] == "Magic Number"}
    expected = {name + ".java" for name in cases if name != "OctalOne"}
    if actual != expected or set(result["coverage"]) != {name + ".java" for name in cases}:
        raise AssertionError(("Literal findings or coverage mismatch", result))
    # Keep a reusable profile; old artifact/runtime inventory stays pinned.
    qualified_profile = json.loads(args.profile.read_text())
    qualified_profile["version"] = "numeric-repair-v1-" + sha(repaired)[:12]
    for artifact in qualified_profile["artifacts"]:
        if artifact["name"] == "DesigniteJavaCommunity.jar":
            artifact.update(name=repaired.name, sha256=sha(repaired), local_path=str(repaired.resolve()))
    qualified_profile["command"] = [s.replace("DesigniteJavaCommunity.jar", repaired.name)
                                    for s in qualified_profile["command"]]
    (args.output / "profile.json").write_text(json.dumps(qualified_profile, indent=2) + "\n")
    (args.output / "qualification.json").write_text(json.dumps({
        "status": "succeeded", "manifest": manifest, "original_failure": "magic_number_literal",
        "ordinary_reports_unchanged": True, "literal_coverage": result["coverage"],
        "reports": {str(p.relative_to(args.output)): sha(p) for p in args.output.rglob("*")
                    if p.is_file()},
        "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }, indent=2) + "\n")
    print("Original failure reproduced; repaired native reports and coverage qualified.", flush=True)


if __name__ == "__main__":
    main()

"""Build an isolated numeric-literal repair against a pinned Community binary."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import zipfile


SOURCE_COMMIT = "bf0a8c5c9b051e3315735abce3c0af32536696e4"
ORIGINAL_SHA256 = "92b17ae9d286a6d932d3bc67a5b1763e876ea4776275619a18fb3ede48765dc4"
TASK = Path(__file__).resolve().parent
PACKAGE = "Designite/smells/implementationSmells"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(original, source, jdk, output):
    if sha(original) != ORIGINAL_SHA256:
        raise ValueError("Unqualified original binary.")
    commit = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(
        ["git", "-C", str(source), "status", "--porcelain"], text=True).strip()
    if commit != SOURCE_COMMIT or dirty:
        raise ValueError("Expected a clean checkout of the pinned upstream source.")
    output.mkdir(parents=True, exist_ok=False)
    text = (source / "src" / PACKAGE / "ImplementationSmellDetector.java").read_text()
    start = text.index("\t\tString numberToString =", text.index("private boolean isNotZeroOrOne("))
    end = text.index("\n\t}\n", start)
    replacement = """        try {
            return !JavaNumericLiteral.isZeroOrOne(singleNumberLiteral.toString());
        } catch (NumberFormatException ex) {
            Logger.log("Exception while parsing literal number (during Magic Number detection). " + ex.getMessage());
            throw ex;
        }"""
    patched = output / "ImplementationSmellDetector.java"
    patched.write_text(text[:start] + replacement + text[end:])
    classes = output / "classes"
    classes.mkdir()
    subprocess.run([str(jdk / "bin/javac"), "--release", "8", "-cp", str(original),
                    "-sourcepath", str(classes), "-d", str(classes), str(patched),
                    str(TASK / "JavaNumericLiteral.java"), str(TASK / "NumericLiteralTest.java")],
                   check=True)
    class_name = PACKAGE.replace("/", ".") + ".ImplementationSmellDetector"
    def unchanged_methods(classpath):
        disassembly = subprocess.check_output(
            [str(jdk / "bin/javap"), "-classpath", str(classpath), "-c", "-p", class_name], text=True)
        parts = re.split(r"(?m)(?=^  (?:public|private|protected|static) .*(?:;|\{\})$)", disassembly)
        return [re.sub(r"#\d+", "#CP", part).strip() for part in parts
                if "boolean isNotZeroOrOne(" not in part]
    if unchanged_methods(original) != unchanged_methods(classes):
        raise ValueError("Non-target native bytecode differs; source/binary compatibility is not proven.")
    subprocess.run([str(jdk / "bin/java"), "-cp", str(classes), "NumericLiteralTest"], check=True)
    repaired = output / "DesigniteJavaNumericRepair.jar"
    additions = {f.relative_to(classes).as_posix(): f.read_bytes()
                 for f in (classes / "Designite").rglob("*.class")}
    with zipfile.ZipFile(original) as old, zipfile.ZipFile(repaired, "w") as new:
        for item in old.infolist():
            if item.filename not in additions:
                new.writestr(item, old.read(item.filename))
        for name, content in sorted(additions.items()):
            new.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), content)
    (output / "LICENSE").write_bytes((source / "LICENSE").read_bytes())
    notice = source / "NOTICE"
    if notice.exists():
        (output / "NOTICE").write_bytes(notice.read_bytes())
    (output / "manifest.json").write_text(json.dumps({
        "version": "java-numeric-repair-v1", "upstream_commit": commit,
        "original_sha256": sha(original), "repaired_sha256": sha(repaired),
        "modified": "ImplementationSmellDetector.isNotZeroOrOne; added JavaNumericLiteral",
        "unchanged_methods_verified": True,
        "build_inputs": {f.name: sha(f) for f in
                         (TASK / "build.py", TASK / "JavaNumericLiteral.java", TASK / "NumericLiteralTest.java")},
    }, indent=2) + "\n")
    print(repaired)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("original", "source", "jdk", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    build(*(getattr(args, name).resolve() for name in ("original", "source", "jdk", "output")))

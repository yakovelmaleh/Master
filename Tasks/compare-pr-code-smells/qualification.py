"""Authored native controls for individual before/after finding correspondence."""

from pathlib import Path
from contextlib import contextmanager
import tempfile
import uuid

import analysis
import bundles
import workflow
from shared import digest, tools, write


@contextmanager
def workspace(args, binding):
    with tempfile.TemporaryDirectory(prefix="pr-delta-qualification-", dir=args.scratch) as temporary:
        temporary = Path(temporary)
        (temporary / "audit").mkdir()
        try:
            yield temporary
        except Exception as error:
            bundles.save(args.parser_tools / "comparison-errors" / uuid.uuid4().hex, binding,
                         {"error_type": type(error).__name__, "reason": str(error)}, temporary / "audit")
            raise


def qualify(args, common, detectors):
    binding, targets, profile, tool = workflow.context(args, common, detectors)
    destination = args.parser_tools / "comparisons" / digest(binding)
    if destination.exists():
        return bundles.load(destination, binding)
    observations = []
    with workspace(args, binding) as temporary:
        artifacts = temporary / "audit"

        def compare(name, language, before_files, after_files, files):
            sides = {}
            for side, contents in (("before", before_files), ("after", after_files)):
                source = temporary / name / side
                source.mkdir(parents=True)
                for path, text in contents.items():
                    (source / path).write_text(text)
                sides[side] = analysis.analyze_source(
                    args, source, {p: language for p in contents}, artifacts / name / side,
                    targets, profile, tool, common, detectors)
                write(artifacts / name / (side + ".json"), sides[side])
            result = workflow.compare_sides({"files": files}, sides["before"], sides["after"])
            write(artifacts / name / "comparison.json", result)
            if result["status"] != "complete":
                raise ValueError("Native comparison control incomplete: " + name + " " + str(result["reasons"]))
            observations.append({"fixture": name, "result_sha256": digest(result),
                                 "states": {state: sum(t["state"] == state for t in result["transitions"])
                                            for state in workflow.STATES}})
            return result

        def file_pair(before, after, language):
            return {"before": before, "after": after,
                    "before_language": language, "after_language": language}

        for language, factory, bad in (
                ("python", tools.python_fixture, "bad.py"), ("csharp", tools.csharp_fixture, "Bad.cs")):
            source = temporary / (language + "-fixture")
            factory(source)
            contents = {p.name: p.read_text() for p in source.iterdir()}
            if language == "python":
                contents[bad] = "# pylint: disable=too-few-public-methods\n" + contents[bad]
            moved = {p: ("\n\n" + text) for p, text in contents.items()}
            result = compare(language + "-persist", language, contents, moved,
                             [file_pair(p, p, language) for p in contents])
            expected = set(tools.read(tools.TASK / "catalog.json")[language]["rules"])
            observed = {t["before"]["rule"] for t in result["transitions"] if t["state"] == "persisting"}
            if observed != expected or any(t["state"] != "persisting" for t in result["transitions"]):
                raise ValueError("Line shifts did not preserve all qualified " + language + " rules.")

        guarded = temporary / "guarded"
        guarded.mkdir()
        for name, directive in (("selected.py", "disable=too-many-arguments"),
                                ("all.py", "disable=all"), ("skip.py", "skip-file"),
                                ("next.py", "disable-next=R0913")):
            (guarded / name).write_text("# pylint: " + directive +
                                       "\ndef alpha(a,b,c,d,e,f):\n    return a+b+c+d+e+f\n")
        blocked = analysis.invoke_python(args.tools, guarded, artifacts / "suppression-controls")
        if blocked["coverage"] or set(blocked["errors"]) != {p.name for p in guarded.iterdir()}:
            raise ValueError("Selected/broad suppression was treated as complete.")
        observations.append({"fixture": "suppression-controls", "report_sha256": digest(blocked)})

        before = "def alpha(a,b,c,d,e,f):\n    return a+b+c+d+e+f\n\ndef beta(a):\n    return a\n"
        after = "def alpha(a):\n    return a\n\ndef beta(a,b,c,d,e,f):\n    return a+b+c+d+e+f\n"
        result = compare("equal-count-different-entity", "python", {"sample.py": before}, {"sample.py": after},
                         [file_pair("sample.py", "sample.py", "python")])
        if sorted(t["state"] for t in result["transitions"]) != ["introduced", "resolved"]:
            raise ValueError("Equal counts concealed introduced/resolved native findings.")
        result = compare("python-rename", "python", {"old.py": before},
                         {"new.py": "\n" + before.replace("alpha", "renamed")},
                         [file_pair("old.py", "new.py", "python")])
        if not result["transitions"] or any(t["state"] != "persisting" for t in result["transitions"]):
            raise ValueError("Native file/function rename was not preserved.")

        java_before = ("package qualification;\npublic class Sample {\n public int compute(int first, int second) {\n"
                       "  return first + second;\n }\n}\n")
        params = ", ".join("int arg" + str(i) for i in range(10))
        java_after = ("package qualification;\npublic class Sample {\n public int compute(" + params + ") {\n"
                      "  return " + " + ".join("arg" + str(i) for i in range(10)) + ";\n }\n}\n")
        result = compare("java-introduced", "java", {"Sample.java": java_before}, {"Sample.java": java_after},
                         [file_pair("Sample.java", "Sample.java", "java")])
        if not any(t["state"] == "introduced" and t["after"]["smell"] == "Long Parameter List"
                   for t in result["transitions"]):
            raise ValueError("Java native long-parameter finding was not introduced.")
        value = {"status": "succeeded", "observations": observations}
        return bundles.save(destination, binding, value, artifacts)

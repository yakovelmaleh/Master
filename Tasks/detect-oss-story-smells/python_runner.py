#!/usr/bin/env python3
"""Run the approved Pylint catalog without loading project configuration."""

import ast
import io
import json
from pathlib import Path
import re
import sys
import tokenize


def analyze(source, config, report_path):
    import pylint
    from pylint.lint import Run
    from pylint.reporters.json_reporter import JSON2Reporter

    source = source.resolve()
    catalog = json.loads(config.read_text())["python"]
    if pylint.__version__ != catalog["version"]:
        raise ValueError("Pylint version differs from approved catalog.")
    files = sorted(source.rglob("*.py"))
    errors, candidates = {}, []
    for path in files:
        name = path.relative_to(source).as_posix()
        try:
            with tokenize.open(path) as stream:
                text = stream.read()
            ast.parse(text, filename=name)
            comments = [t.string for t in tokenize.generate_tokens(io.StringIO(text).readline)
                        if t.type == tokenize.COMMENT]
            if any(re.search(r"pylint\s*:\s*(?:disable|skip-file)", c, re.I) for c in comments):
                raise ValueError("Source suppresses Pylint checks.")
        except (SyntaxError, UnicodeError, ValueError, tokenize.TokenError) as error:
            errors[name] = type(error).__name__ + ": " + str(error).splitlines()[0]
        else:
            candidates.append(path)
    messages = []
    if candidates:
        rcfile = report_path.parent / "controlled-pylintrc"
        rcfile.write_text("[MAIN]\npersistent=no\nload-plugins=python_probe\n"
                          "unsafe-load-any-extension=no\nextension-pkg-allow-list=\n"
                          "ignore=\nignore-patterns=\nignore-paths=\n")
        output = io.StringIO()
        args = ["--rcfile=" + str(rcfile), "--disable=all",
                "--enable=" + ",".join([*catalog["rules"], "F", "E0001", "I9901", "I9902"]),
                "--jobs=1", "--score=no", "--reports=no"]
        args.extend("--" + rule["option"] + "=" + str(rule["threshold"])
                    for rule in catalog["rules"].values())
        args.extend(str(p) for p in candidates)
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        Run(args, reporter=JSON2Reporter(output=output), exit=False)
        messages = json.loads(output.getvalue())["messages"]
    visited, findings = set(), []
    by_absolute = {str(p.resolve()): p.relative_to(source).as_posix() for p in files}
    for message in messages:
        name = by_absolute.get(str(Path(message["absolutePath"]).resolve()))
        rule = message["messageId"]
        if name is None:
            raise ValueError("Diagnostic refers to a file outside the source inventory.")
        if rule == "I9901":
            visited.add(name)
        elif rule in catalog["rules"]:
            findings.append({"path": name, "rule": rule, "line": message["line"]})
        else:
            errors[name] = rule + ": " + message["message"]
    for path in candidates:
        name = path.relative_to(source).as_posix()
        if name not in visited:
            errors.setdefault(name, "No coverage callback from Pylint.")
    coverage = sorted(visited - errors.keys())
    result = {"tool_version": pylint.__version__, "coverage": coverage,
              "findings": [f for f in findings if f["path"] in coverage], "errors": errors,
              "native_messages": messages}
    report_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return result


if __name__ == "__main__":
    analyze(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))

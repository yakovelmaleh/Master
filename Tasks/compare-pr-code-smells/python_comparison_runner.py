"""The fixed Pylint catalog with rule-aware, audited suppression coverage."""

import ast
import io
import json
from pathlib import Path
import re
import sys
import tokenize


def suppression_audit(comments, rules, linter):
    from pylint.exceptions import UnknownMessageError
    from pylint.utils.pragma_parser import OPTION_PO, PragmaParserError, parse_pragma

    audit = []
    for token in comments:
        match = OPTION_PO.search(token.string)
        if not match:
            if re.search(r"pylint\s*:\s*(?:disable|skip-file)", token.string, re.I):
                raise ValueError("Unrecognized source suppression.")
            continue
        try:
            for pragma in parse_pragma(match.group(2)):
                if pragma.action in ("enable", "enable-msg"):
                    continue
                if pragma.action not in ("disable", "disable-msg", "disable-next"):
                    raise ValueError("Source suppresses file analysis.")
                ids = []
                for message in pragma.messages:
                    definitions = linter.msgs_store.get_message_definitions(message)
                    if not definitions:
                        raise ValueError("Unresolved suppression identifier.")
                    for definition in definitions:
                        rule = definition.msgid
                        if rule in rules or rule.startswith("F") or rule in ("E0001", "I9901", "I9902"):
                            raise ValueError("Source suppresses selected or coverage rule: " + rule)
                        ids.append(rule)
                audit.append({"line": token.start[0], "action": pragma.action, "rules": sorted(set(ids))})
        except (UnknownMessageError, PragmaParserError) as error:
            raise ValueError("Unresolved source suppression.") from error
    return audit


def analyze(source, config, report):
    import pylint
    from pylint.lint import PyLinter, Run
    from pylint.reporters.json_reporter import JSON2Reporter

    source = source.resolve()
    catalog = json.loads(config.read_text())["python"]
    if pylint.__version__ != catalog["version"]:
        raise ValueError("Pylint differs from the approved catalog.")
    linter = PyLinter()
    linter.load_default_plugins()
    files = sorted(source.rglob("*.py"))
    candidates, errors, suppressions = [], {}, {}
    for path in files:
        name = path.relative_to(source).as_posix()
        try:
            with tokenize.open(path) as stream:
                text = stream.read()
            ast.parse(text, filename=name)
            comments = [t for t in tokenize.generate_tokens(io.StringIO(text).readline)
                        if t.type == tokenize.COMMENT]
            audit = suppression_audit(comments, catalog["rules"], linter)
            if audit:
                suppressions[name] = audit
        except (SyntaxError, UnicodeError, ValueError, tokenize.TokenError) as error:
            errors[name] = type(error).__name__ + ": " + str(error).splitlines()[0]
        else:
            candidates.append(path)
    messages = []
    if candidates:
        rcfile = report.parent / "controlled-pylintrc"
        rcfile.write_text("[MAIN]\npersistent=no\nload-plugins=python_probe\n"
                          "unsafe-load-any-extension=no\nextension-pkg-allow-list=\n"
                          "ignore=\nignore-patterns=\nignore-paths=\n")
        args = ["--rcfile=" + str(rcfile), "--disable=all",
                "--enable=" + ",".join([*catalog["rules"], "F", "E0001", "I9901", "I9902"]),
                "--jobs=1", "--score=no", "--reports=no"]
        args.extend("--" + rule["option"] + "=" + str(rule["threshold"])
                    for rule in catalog["rules"].values())
        args.extend(str(p) for p in candidates)
        sys.path.insert(0, str(config.parent))
        output = io.StringIO()
        Run(args, reporter=JSON2Reporter(output=output), exit=False)
        messages = json.loads(output.getvalue())["messages"]
    absolute = {str(p.resolve()): p.relative_to(source).as_posix() for p in files}
    visited, findings = set(), []
    for message in messages:
        name = absolute.get(str(Path(message["absolutePath"]).resolve()))
        if name is None:
            raise ValueError("Native diagnostic escaped the source inventory.")
        rule = message["messageId"]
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
    result = {"tool_version": pylint.__version__, "coverage": coverage, "errors": errors,
              "findings": [f for f in findings if f["path"] in coverage], "native_messages": messages,
              "irrelevant_suppressions": suppressions}
    report.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    analyze(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))

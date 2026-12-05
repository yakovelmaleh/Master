import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import detector


def source(language, parameters, body):
    if language == "python":
        return "def f(" + parameters + "):\n" + "\n".join("    " + s for s in body.splitlines()) + "\n"
    function = "int f(" + parameters + ") {\n" + body + "\n}"
    return "class A {\n" + function + "\n}" if language in ("java", "csharp") else function


def analyze(language, parameters, body):
    return detector.analyze(source(language, parameters, body).encode(), language)


class DetectorTests(unittest.TestCase):
    def test_parameter_boundary_in_all_languages(self):
        for language in detector.GRAMMARS:
            for count in (5, 6):
                with self.subTest(language=language, count=count):
                    parameters = ", ".join(("" if language == "python" else "int ") + f"x{i}"
                                           for i in range(count))
                    result = analyze(language, parameters, "return 0" if language == "python" else "return 0;")
                    self.assertEqual("complete", result["status"])
                    hits = [f for f in result["findings"] if f["rule"] == "SYN001"]
                    self.assertEqual(count > 5, bool(hits))
                    if hits:
                        self.assertEqual(6, hits[0]["value"])

    def test_nesting_boundary_in_all_languages(self):
        for language in detector.GRAMMARS:
            for depth in (3, 4):
                if language == "python":
                    body = "\n".join("    " * i + "if x:" for i in range(depth))
                    body += "\n" + "    " * depth + "return 0"
                else:
                    body = "if (x > 0) {\n" * depth + "return 0;\n" + "}\n" * depth + "return 0;"
                result = analyze(language, "x" if language == "python" else "int x", body)
                self.assertEqual("complete", result["status"], (language, result))
                hits = [f for f in result["findings"] if f["rule"] == "SYN002"]
                self.assertEqual(depth > 3, bool(hits), language)

    def test_line_boundary_comments_and_braces(self):
        for language in detector.GRAMMARS:
            for length in (50, 51):
                comment = "# comment" if language == "python" else "/* comment */"
                statement = "x = x + 1" if language == "python" else "x = x + 1;"
                body = comment + "\n\n" + "\n".join([statement] * length)
                result = analyze(language, "x" if language == "python" else "int x", body)
                hits = [f for f in result["findings"] if f["rule"] == "SYN003"]
                self.assertEqual("complete", result["status"], (language, result))
                self.assertEqual(length > 50, bool(hits), language)
                if hits:
                    self.assertEqual(length, hits[0]["value"])

    def test_magic_numbers_and_signed_exceptions(self):
        for language in detector.GRAMMARS:
            values = ["0", "1", "-1", "42", "0b10000000", "0xff51afd7ed558ccd"]
            if language == "java":
                values[-1] += "L"
            body = "\n".join(("x = " if language == "python" else "x = ") + value +
                             ("" if language == "python" else ";") for value in values)
            result = analyze(language, "x" if language == "python" else "long x", body)
            self.assertEqual("complete", result["status"], (language, result))
            hits = [f for f in result["findings"] if f["rule"] == "SYN004"]
            self.assertEqual(values[3:], [f["value"] for f in hits], language)

    def test_named_constant_exceptions(self):
        bodies = {"python": "LIMIT = 42\nreturn LIMIT",
                  "java": "final int LIMIT = 42;\nreturn LIMIT;",
                  "csharp": "const int LIMIT = 42;\nreturn LIMIT;",
                  "c": "const int LIMIT = 42;\nreturn LIMIT;",
                  "cpp": "constexpr int LIMIT = 42;\nreturn LIMIT;"}
        for language, body in bodies.items():
            result = analyze(language, "x" if language == "python" else "int x", body)
            self.assertEqual("complete", result["status"], (language, result))
            self.assertEqual([], result["findings"], (language, result))

    def test_variadic_parameters_and_void(self):
        cases = [
            ("python", "a, /, b, *, c=0, **kw", 4),
            ("java", "int a, int... rest", 2),
            ("csharp", "int a, params int[] rest", 2),
            ("c", "int a, ...", 2),
            ("cpp", "int a, ...", 2),
            ("c", "void", 0), ("cpp", "", 0),
        ]
        for language, params, count in cases:
            grammar = detector.importlib.import_module("tree_sitter_" + detector.GRAMMARS[language])
            tree = detector.Parser(detector.Language(grammar.language())).parse(
                source(language, params, "return 0" if language == "python" else "return 0;").encode())
            node = next(n for n in detector.walk(tree.root_node) if n.type in detector.FUNCTIONS)
            parameters = detector.function_parts(node, language)[1]
            self.assertEqual(count, detector.parameter_count(parameters, language), language)

    def test_nested_function_does_not_inflate_outer_metrics(self):
        result = detector.analyze(b"def outer():\n    def inner():\n        return 42\n    return 0\n", "python")
        self.assertEqual("complete", result["status"])
        self.assertEqual(["inner"], [f["entity"]["name"] for f in result["findings"]])

    def test_else_if_chains_not_nested(self):
        for language in ("java", "csharp", "c", "cpp"):
            body = "if(x==0) return 0; " + "else if(x==1) return 1; " * 5 + "else return 0;"
            result = analyze(language, "int x", body)
            self.assertFalse(any(f["rule"] == "SYN002" for f in result["findings"]), (language, result))

    def test_rule_failure_does_not_erase_other_rules(self):
        result = analyze("python", "a,b,c,d,e,f", "return 2j")
        self.assertEqual("incomplete", result["status"])
        self.assertEqual("incomplete", result["coverage"]["SYN004"]["status"])
        self.assertEqual("complete", result["coverage"]["SYN001"]["status"])
        self.assertEqual(["SYN001"], [f["rule"] for f in result["findings"]])

    def test_numeric_spellings(self):
        cases = {"java": ["0X1L", "01", "0x1.0p0", "1.0f", "0b1"],
                 "python": ["0o1", "0x1", "1_0e-1", "1.0", "0b1"],
                 "csharp": ["0x1UL", "1m", "1d", "1f", "0b1"],
                 "c": ["01UL", "0x1ULL", "1e0f", "0x1p0", "1.0L"],
                 "cpp": ["0b1", "0x1ULL", "1e0f", "0x1p0", "1.0L"]}
        for language, literals in cases.items():
            for literal in literals:
                self.assertEqual(1, detector.numeric_value(literal, language), (language, literal))
        self.assertEqual(0xfeed, detector.numeric_value("0xfeed", "c"))
        self.assertEqual(0xffffffffffffffff, detector.numeric_value("0xffffffffffffffffULL", "cpp"))

    def test_language_specific_named_functions(self):
        cases = {
            "java": "class A { A() { int x = 42; } int f() { return 7; } }",
            "csharp": "class A { int F() => 42; int G() { int Local() => 7; return 0; } }",
            "cpp": "class A { public: int f() const { return 42; } }; int A_f() { return 7; }",
        }
        for language, content in cases.items():
            result = detector.analyze(content.encode(), language)
            self.assertEqual("complete", result["status"], (language, result))
            self.assertEqual(2, len(result["findings"]), (language, result))

    def test_unspecified_c_parameters_are_unknown_only_for_parameter_rule(self):
        result = analyze("c", "", "return 42;")
        self.assertEqual("incomplete", result["coverage"]["SYN001"]["status"])
        self.assertEqual(["SYN004"], [f["rule"] for f in result["findings"]])

    def test_parse_errors_and_preprocessor_are_unknown(self):
        for language, content in (("java", b"class A { ???"),
                                  ("c", b"#ifdef X\nint f(void) {return 42;}\n#endif\n"),
                                  ("cpp", b"#define FOO(x) x\nint f() {return FOO(7);}\n"),
                                  ("csharp", b"#if DEBUG\nclass A {}\n#endif\n")):
            result = detector.analyze(content, language)
            self.assertEqual("incomplete", result["status"], (language, result))
            self.assertTrue(all(c["status"] == "incomplete" for c in result["coverage"].values()))
            self.assertEqual([], result["findings"])

    def test_missing_ambiguous_symlink_and_escape(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "good.py").write_text("def f():\n    return 42\n")
            (root / "alias.py").symlink_to(root / "good.py")
            (root / "ambiguous.h").write_text("int f(void) {return 0;}")
            os.mkfifo(root / "pipe.py")
            (root / "source.C").write_text("class A { int f() {return 42;} };")
            report = detector.scan(root, ["missing.py", "good.py", "alias.py", "ambiguous.h", "pipe.py", "source.C"])
            self.assertEqual("incomplete", report["status"])
            self.assertEqual("complete", report["files"]["good.py"]["status"])
            self.assertEqual("complete", report["files"]["source.C"]["status"])
            self.assertEqual("cpp", report["files"]["source.C"]["language"])
            for name in ("missing.py", "alias.py", "ambiguous.h", "pipe.py"):
                self.assertEqual("incomplete", report["files"][name]["status"])
            with self.assertRaises(ValueError):
                detector.scan(root, ["../outside.py"])

    def test_cli_is_reproducible_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "file.py").write_text("def f():\n    return 42\n")
            command = [sys.executable, str(Path(detector.__file__)), "--root", temp, "--output"]
            for name in ("one.json", "two.json"):
                subprocess.run([*command, str(root / name), "file.py"], check=True, capture_output=True)
            self.assertEqual((root / "one.json").read_bytes(), (root / "two.json").read_bytes())
            result = subprocess.run([*command, str(root / "one.json"), "file.py"], capture_output=True)
            self.assertNotEqual(0, result.returncode)
            report = json.loads((root / "one.json").read_text())
            self.assertEqual("syntax-smells-v1", report["schema"])
            self.assertTrue(report["files"]["file.py"]["sha256"])


if __name__ == "__main__":
    unittest.main()

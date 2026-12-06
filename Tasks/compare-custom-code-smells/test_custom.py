from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from comparison import compare
from fetching import GitHubFiles, fetch_pair, source_path
from protocol import Incomplete, blob_sha, bundles, digest, read, sha, write
from run_custom import compare_pair, labels, process


class ComparisonTests(unittest.TestCase):
    def compare(self, before, after, language="python", old="sample.py", new="sample.py"):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for side, name, data in (("before", old, before), ("after", new, after)):
                (root / side).mkdir()
                if data is not None:
                    (root / side / name).write_bytes(data.encode())
            files = [{"before": old if before is not None else None,
                      "after": new if after is not None else None,
                      "before_language": language if before is not None else None,
                      "after_language": language if after is not None else None}]
            return compare({"files": files}, root)

    def states(self, result, rule):
        self.assertEqual("complete", result["status"], result["reasons"])
        return sorted(t["state"] for t in result["transitions"] if t["target"] == rule)

    def test_parameters_introduced_in_all_five_languages(self):
        for language, before, after in (
            ("python", "def f(a):\n return a\n", "def f(a,b,c,d,e,f):\n return a\n"),
            ("java", "class A { int f(int a) { return a; } }",
             "class A { int f(int a,int b,int c,int d,int e,int f) { return a; } }"),
            ("csharp", "class A { int F(int a) { return a; } }",
             "class A { int F(int a,int b,int c,int d,int e,int f) { return a; } }"),
            ("c", "int f(int a) { return a; }",
             "int f(int a,int b,int c,int d,int e,int f) { return a; }"),
            ("cpp", "int f(int a) { return a; }",
             "int f(int a,int b,int c,int d,int e,int f) { return a; }"),
        ):
            with self.subTest(language=language):
                self.assertEqual(["introduced"], self.states(self.compare(before, after, language), "SYN001"))

    def test_literal_value_change_persists_but_allowed_value_resolves(self):
        for after, expected in (("3", "persisting"), ("0", "resolved")):
            with self.subTest(after=after):
                result = self.compare("def f():\n return 2\n", "def f():\n return " + after + "\n")
                self.assertEqual([expected], self.states(result, "SYN004"))

    def test_equal_counts_in_different_functions_are_not_persistence(self):
        before = "def a():\n return 2\n\ndef b():\n return 0\n"
        after = "def a():\n return 0\n\ndef b():\n return 2\n"
        self.assertEqual(["introduced", "resolved"], self.states(self.compare(before, after), "SYN004"))

    def test_repeated_literals_survive_rename_and_comment_line_shifts(self):
        before = "def old(a):\n if a:\n  return 2\n return 2\n"
        after = "# shift\n\ndef renamed(a):\n # explanation\n if a:\n  return 2\n return 2\n"
        result = self.compare(before, after, old="old.py", new="new.py")
        self.assertEqual(["persisting", "persisting"], self.states(result, "SYN004"))

    def test_ambiguous_repeated_changed_statements_stay_unknown(self):
        before = "def f(a):\n if a:\n  return 2\n return 2\n"
        after = "def f(a):\n if a:\n  return 3\n return 2\n"
        result = self.compare(before, after)
        self.assertEqual("pending", result["status"])
        self.assertIn("ambiguous_magic_number_lineage", result["reasons"])
        self.assertTrue(all(value is None for value in labels(result).values()))

    def test_added_removed_files_have_verified_absent_sides(self):
        for before, after, state in ((None, "def f():\n return 2\n", "introduced"),
                                     ("def f():\n return 2\n", None, "resolved")):
            self.assertEqual([state], self.states(self.compare(before, after), "SYN004"))

    def test_syntax_gaps_do_not_produce_negative_labels(self):
        result = self.compare("def f():\n return 2\n", "def f(:\n")
        self.assertEqual("pending", result["status"])
        self.assertEqual([], result["transitions"])
        self.assertTrue(all(value is None for value in labels(result).values()))

    def test_overloads_bind_by_exact_declaration_location(self):
        source = "class A { int f(int a) {return 2;} int f(String a) {return 3;} }"
        self.assertEqual(["persisting", "persisting"],
                         self.states(self.compare(source, source, "java"), "SYN004"))

    def test_nesting_and_length_changes_are_individual_transitions(self):
        simple = "def f(a):\n return a\n"
        nested = "def f(a):\n if a:\n  if a:\n   if a:\n    if a:\n     return a\n"
        long = "def f(a):\n" + " a = a + 1\n" * 51 + " return a\n"
        self.assertEqual(["introduced"], self.states(self.compare(simple, nested), "SYN002"))
        self.assertEqual(["resolved"], self.states(self.compare(long, simple), "SYN003"))

    def test_missing_file_is_unknown_even_when_other_side_is_clean(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "before").mkdir()
            (root / "after").mkdir()
            (root / "after/f.py").write_text("def f():\n return 0\n")
            result = compare({"files": [{"before": "f.py", "after": "f.py",
                                        "before_language": "python", "after_language": "python"}]}, root)
            self.assertEqual("pending", result["status"])
            self.assertEqual([], result["transitions"])
            self.assertTrue(all(value is None for value in labels(result).values()))


class FetchTests(unittest.TestCase):
    def client(self, content=b"def f():\n return 2\n", mode="100644"):
        client = object.__new__(GitHubFiles)
        client.entry = Mock(return_value={"type": "blob", "mode": mode, "sha": blob_sha(content)})
        client.request = Mock(return_value=content)
        return client

    def test_regular_blob_verified_and_symlink_never_downloaded(self):
        client = self.client()
        self.assertEqual(b"def f():\n return 2\n", client.file("a/b", "a" * 40, "file.py")[0])
        client = self.client(mode="120000")
        with self.assertRaisesRegex(Incomplete, "not_regular"):
            client.file("a/b", "a" * 40, "file.py")
        client.request.assert_not_called()

    def test_blob_mismatch_and_unsafe_paths_are_hard_failures(self):
        client = self.client()
        with self.assertRaisesRegex(ValueError, "verified PR"):
            client.file("a/b", "a" * 40, "file.py", "b" * 40)
        client.request.return_value = b"tampered"
        with self.assertRaisesRegex(ValueError, "pinned tree"):
            client.file("a/b", "a" * 40, "file.py")
        for name in ("../escape.py", "/absolute.py", "a//b", "a\\b", "a/./b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                source_path(name)

    def test_truncated_tree_uses_exact_directory_traversal(self):
        client = object.__new__(GitHubFiles)
        def tree(repo, revision, recursive=True):
            if recursive:
                return {"truncated": True, "tree": []}
            return {"truncated": False, "tree": (
                [{"path": "src", "type": "tree", "sha": "b" * 40}] if revision == "a" * 40
                else [{"path": "f.py", "type": "blob", "sha": "c" * 40, "mode": "100644"}])}
        client.tree = Mock(side_effect=tree)
        self.assertEqual("c" * 40, client.entry("a/b", "a" * 40, "src/f.py")["sha"])

    def test_sealed_inputs_resume_and_tampering_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = b"def f():\n return 2\n"
            client = self.client(source)
            proof = {"status": "ready", "url": "https://github.com/a/b/pull/1", "repository": "a/b",
                     "before": "a" * 40, "after": "b" * 40,
                     "files": [{"before": "f.py", "after": "f.py", "before_language": "python",
                                "after_language": "python", "status": "modified", "blob_sha": blob_sha(source)}]}
            fetch_pair(root, "one", proof, {}, client, root)
            fetch_pair(root, "one", proof, {}, client, root)
            self.assertEqual(2, client.request.call_count)
            result = compare_pair(root, "one", proof, {})
            self.assertEqual("complete", result["status"])
            write(root / "fetch_complete.json", {
                "run_sha256": digest({}), "records": {"one": sha(root / "fetched/one/record.json")}})
            selection = {"stories": [{"row_id": "Apache:ONE", "source": "Apache",
                                       "partition": "test", "pairs": ["one"]}]}
            first = process(root, selection, {"one": proof}, {})
            self.assertEqual(first, process(root, selection, {"one": proof}, {}))
            self.assertEqual("test", first["Apache:ONE"]["partition"])
            self.assertTrue(read(root / "progress.json")["scan_complete"])
            (root / "fetched/one/audit/before/f.py").write_text("changed")
            with self.assertRaisesRegex(ValueError, "artifacts changed"):
                process(root, selection, {"one": proof}, {})

    def test_missing_pr_proof_never_fetches_or_manufactures_clean_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            client = Mock()
            proof = {"status": "pending", "reason": "comparison_commit_unavailable",
                     "url": "https://github.com/a/b/pull/1"}
            fetch_pair(root, "one", proof, {}, client, root)
            result = compare_pair(root, "one", proof, {})
            self.assertEqual("pending", result["status"])
            self.assertTrue(all(value is None for value in labels(result).values()))
            client.file.assert_not_called()


if __name__ == "__main__":
    unittest.main()

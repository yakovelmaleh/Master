import io
import csv
from pathlib import Path
import tarfile
import tempfile
import unittest
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import analysis
import bundles
import pairs
import entities
import matching
from shared import Incomplete, blob_sha, digest, read, sha, write
import snapshots
import workflow
import shared


class AdapterTests(unittest.TestCase):
    def test_explicit_adapter_uses_parent_helpers_without_replacing_frozen_modules(self):
        parent = SimpleNamespace(MARKER="frozen", source_hash=lambda: "parent-hash")
        evidence, original, streaming = Mock(), Mock(), Mock()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "detectors.py"
            path.write_text("from .common import MARKER\nvalue = MARKER + '-repaired'\n")
            with patch.object(shared.importlib, "import_module",
                              side_effect=[parent, evidence, original, streaming]), \
                    patch.dict(sys.modules, {"Code_Smells_Detection.runtime.common": parent,
                                             "Code_Smells_Detection.runtime.detectors": original}), \
                    patch.object(sys, "path", list(sys.path)):
                common, observed_evidence, adapter, observed_streaming = shared.runtime(temporary, path)
                self.assertIs(common, parent)
                self.assertIs(observed_evidence, evidence)
                self.assertIs(observed_streaming, streaming)
                self.assertEqual("frozen-repaired", adapter.value)
                self.assertEqual("parent-hash", common.source_hash())
                self.assertEqual(path.resolve(), Path(adapter.__file__))
                self.assertIs(sys.modules["Code_Smells_Detection.runtime.detectors"], original)

    def test_default_runtime_retains_original_adapter(self):
        modules = [Mock() for _ in range(4)]
        with patch.object(shared.importlib, "import_module", side_effect=modules), \
                patch.object(sys, "path", list(sys.path)):
            self.assertEqual(tuple(modules), shared.runtime("/frozen-parent"))

    def test_adapter_change_invalidates_comparison_qualification_binding(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "detectors.py"
            path.write_text("version = 1\n")
            write(root / "qualified.json", {"status": "succeeded"})
            native = SimpleNamespace(__file__=str(path), load_profile=lambda _: {},
                                     qualified=lambda *_: root)
            common = SimpleNamespace(source_hash=lambda: "frozen-parent")
            args = SimpleNamespace(tools=root, parser_tools=root, storage=root, java_profile=root)
            with patch.object(workflow.tools, "verify_installation", return_value={}), \
                    patch.object(workflow.tools, "require_qualified", return_value={}), \
                    patch.object(workflow.parser_tools, "verify", return_value={}), \
                    patch.object(workflow.after, "catalog", return_value={}):
                first = workflow.context(args, common, native)[0]
                path.write_text("version = 2\n")
                second = workflow.context(args, common, native)[0]
            self.assertEqual(first["runtime_sha256"], second["runtime_sha256"])
            self.assertNotEqual(first["java_adapter_sha256"], second["java_adapter_sha256"])
            self.assertNotEqual(digest(first), digest(second))


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def archive(self, entries):
        path = self.root / "input.tar.gz"
        with tarfile.open(path, "w:gz") as stream:
            for name, kind, content in entries:
                entry = tarfile.TarInfo("repo/" + name)
                if kind == "file":
                    data = content.encode()
                    entry.size = len(data)
                    stream.addfile(entry, io.BytesIO(data))
                else:
                    entry.type = {"link": tarfile.SYMTYPE, "hard": tarfile.LNKTYPE,
                                  "dir": tarfile.DIRTYPE, "fifo": tarfile.FIFOTYPE}[kind]
                    entry.linkname = content
                    stream.addfile(entry)
        return path

    def test_internal_directory_link_preserves_changed_python_file(self):
        archive = self.archive([("scons_local", "dir", ""), ("site_scons", "link", "scons_local"),
                                ("src/agent_utils.py", "file", "value = 1\n")])
        source = self.root / "source"
        result = snapshots.extract(archive, source)
        self.assertTrue((source / "site_scons").is_dir())
        self.assertFalse((source / "site_scons").is_symlink())
        self.assertEqual((source / "src/agent_utils.py").read_text(), "value = 1\n")
        self.assertEqual(result["unresolved_links"], {})

    def test_internal_aliases_materialized_without_os_links(self):
        archive = self.archive([
            ("actual/helper.py", "file", "x = 1\n"),
            ("alias", "link", "actual"),
            ("copy.py", "link", "alias/helper.py"),
            ("direct.py", "hard", "repo/actual/helper.py"),
        ])
        source = self.root / "source"
        result = snapshots.extract(archive, source)
        for name in ("alias/helper.py", "copy.py", "direct.py"):
            self.assertEqual((source / name).read_text(), "x = 1\n")
            self.assertFalse((source / name).is_symlink())
            self.assertEqual(result["materialized_aliases"][name], "actual/helper.py")

    def test_missing_submodule_target_is_audited_not_fabricated(self):
        archive = self.archive([("site_scons", "link", "scons_local"),
                                ("src/agent.py", "file", "x = 1\n")])
        source = self.root / "source"
        result = snapshots.extract(archive, source)
        self.assertEqual(result["unresolved_links"], {"site_scons": "target_absent_from_archive"})
        self.assertFalse((source / "site_scons").exists())
        self.assertIn("src/agent.py", result["original_files"])

    def test_escaping_links_rejected(self):
        for index, target in enumerate(("../outside", "/etc/passwd", "C:/outside")):
            with self.subTest(target=target):
                archive = self.archive([("a.py", "file", "x=1"), ("escape", "link", target)])
                with self.assertRaises(Incomplete):
                    snapshots.extract(archive, self.root / ("source" + str(index)))

    def test_cycle_and_descendant_of_link_rejected(self):
        archive = self.archive([("a.py", "file", "x=1"), ("a", "link", "b"), ("b", "link", "a")])
        with self.assertRaisesRegex(Incomplete, "cyclic"):
            snapshots.extract(archive, self.root / "cycle")
        archive = self.archive([("alias", "link", "actual"), ("alias/a.py", "file", "x=1")])
        with self.assertRaisesRegex(Incomplete, "child_under"):
            snapshots.extract(archive, self.root / "descendant")

    def test_special_files_duplicates_and_expansion_limits_rejected(self):
        cases = [
            ([("a.py", "file", "x=1"), ("fifo", "fifo", "")], "special"),
            ([("a.py", "file", "x=1"), ("a.py", "file", "x=2")], "duplicate"),
        ]
        for entries, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(Incomplete, message):
                    snapshots.extract(self.archive(entries), self.root / message)
        archive = self.archive([("a.py", "file", "12345"), ("alias.py", "link", "a.py")])
        with self.assertRaisesRegex(Incomplete, "expanded"):
            snapshots.extract(archive, self.root / "expanded", max_bytes=9)

    def test_parent_traversal_rejected(self):
        with self.assertRaisesRegex(Incomplete, "unsafe"):
            snapshots.extract(self.archive([("../escaped.py", "file", "bad")]), self.root / "unsafe")
        self.assertFalse((self.root / "escaped.py").exists())


class NativeReasonTests(unittest.TestCase):
    def test_native_root_cause_is_retained_with_missing_coverage(self):
        class NativeGap(ValueError):
            reasons = ["magic_number_literal"]

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            (source / "A.java").write_text("class A {}")
            native = SimpleNamespace(
                execute=Mock(side_effect=NativeGap()),
                NativeAnalysisIncomplete=NativeGap,
                ReportAttributionIncomplete=type("AttributionGap", (ValueError,), {}),
            )
            with patch.object(analysis.parser_tools, "index", return_value={"A.java": {"status": "complete"}}):
                result = analysis.analyze_source(
                    SimpleNamespace(parser_tools=root, scratch=root), source, {"A.java": "java"},
                    root / "audit", {}, {}, root, Mock(), native)
            self.assertEqual("pending", result["status"])
            self.assertEqual(["A.java:uncovered_changed_file", "java:native:magic_number_literal"],
                             result["reasons"])
            self.assertEqual([], result["findings"])


class PairProofTests(unittest.TestCase):
    def info(self):
        return {"repository": "owner/repo", "revision": "a" * 40,
                "url": "https://github.com/owner/repo/pull/1",
                "provenance": {"merge_sha": "b" * 40},
                "files": [{"path": "after.py", "previous_path": "before.py", "status": "renamed",
                           "blob_sha": blob_sha(b"x=1\n")}]}

    def test_verified_merge_base_and_rename(self):
        info = self.info()
        calls = []
        class GitHub:
            def get(self, path):
                calls.append(path)
                if "/commits/" in path:
                    return {"sha": "b" * 40, "parents": [{"sha": "c" * 40}]}
                return {"merge_base_commit": {"sha": "d" * 40},
                        "files": [{"filename": "after.py", "previous_filename": "before.py",
                                   "status": "renamed", "sha": info["files"][0]["blob_sha"]}]}
        result = pairs.prove(info, GitHub())
        self.assertEqual(result["before"], "d" * 40)
        self.assertEqual(result["after"], "a" * 40)
        self.assertEqual(result["files"][0]["before"], "before.py")
        self.assertIn("c" * 40 + "..." + "a" * 40, calls[1])

    def test_different_or_truncated_diff_is_unknown(self):
        info = self.info()
        class GitHub:
            def get(self, path):
                if "/commits/" in path:
                    return {"sha": "b" * 40, "parents": [{"sha": "c" * 40}]}
                return {"merge_base_commit": {"sha": "d" * 40}, "files": []}
        with self.assertRaisesRegex(Incomplete, "does_not_match"):
            pairs.prove(info, GitHub())

    def test_added_deleted_and_language_changed_files(self):
        value = pairs.supported_files([
            {"path": "new.py", "status": "added", "blob_sha": "new"},
            {"path": "old.java", "status": "removed", "blob_sha": "old"},
            {"path": "notes.txt", "previous_path": "old.py", "status": "renamed", "blob_sha": "renamed"},
        ])
        self.assertEqual(value[0]["before"], None)
        self.assertEqual(value[1]["after"], None)
        self.assertEqual(value[2]["before_language"], "python")
        self.assertEqual(value[2]["after_language"], None)


class MissingHistoryTests(unittest.TestCase):
    def get(self, path, status, message):
        response = Mock(status_code=status, headers={})
        response.json.return_value = {"message": message}
        response.raise_for_status.side_effect = RuntimeError("unexpected HTTP response")
        github = pairs.GitHub.__new__(pairs.GitHub)
        github.session = Mock()
        github.session.get.return_value = response
        requests = SimpleNamespace(ConnectionError=ConnectionError, Timeout=TimeoutError,
                                   exceptions=SimpleNamespace(SSLError=type("SSLError", (Exception,), {})))
        with patch.dict(sys.modules, {"requests": requests}):
            return github.get(path)

    def test_explicit_missing_requested_commit_is_incomplete(self):
        for path in ("/repos/owner/repo/commits/" + "a" * 40,
                     "/repos/owner/repo/compare/" + "b" * 40 + "..." + "a" * 40):
            with self.subTest(path=path):
                with self.assertRaisesRegex(Incomplete, "comparison_commit_unavailable"):
                    self.get(path, 422, "No commit found for SHA: " + "a" * 40)

    def test_other_422_and_unrelated_commit_messages_still_fail(self):
        for message in ("Validation Failed", "No commit found for SHA: " + "b" * 40):
            with self.subTest(message=message):
                with self.assertRaisesRegex(RuntimeError, "unexpected HTTP"):
                    self.get("/repos/owner/repo/commits/" + "a" * 40, 422, message)

    def test_only_explicit_empty_repository_is_incomplete(self):
        path = "/repos/owner/repo/commits/" + "a" * 40
        with self.assertRaisesRegex(Incomplete, "comparison_repository_empty"):
            self.get(path, 409, "Git Repository is empty.")
        with self.assertRaisesRegex(RuntimeError, "unexpected HTTP"):
            self.get(path, 409, "Unexplained conflict")

    def test_missing_commit_preparation_seals_pending_proof(self):
        selection = {"source_sha256": pairs.source_hash(),
                     "pairs": {"one": {"metadata_sha256": "metadata", "value": PairProofTests().info()}}}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(pairs, "prove", side_effect=Incomplete("comparison_commit_unavailable")):
                seal = pairs.prepare(root, selection, None)
            proof = read(root / "pairs/one/proof.json")
            self.assertEqual(proof["status"], "pending")
            self.assertEqual(proof["reason"], "comparison_commit_unavailable")
            self.assertEqual(set(seal["proofs"]), {"one"})


class FindingTransitionTests(unittest.TestCase):
    def index(self, text):
        return {"status": "complete", "language": "python", **entities.python_index(text)}

    def finding(self, index, name, path="file.py", rule="R0913"):
        entity = next(e for e in index["entities"] if e["qualified"] == name)
        return {"path": path, "language": "python", "rule": rule,
                "target": "python.pylint." + rule, "object": name,
                "line": entity["start"]}

    def files(self, before="file.py", after="file.py"):
        return [{"before": before, "after": after,
                 "before_language": "python" if before else None,
                 "after_language": "python" if after else None}]

    def test_equal_counts_can_mean_one_introduced_and_one_resolved(self):
        old = self.index("def alpha(a,b,c,d,e,f):\n    return a\n\ndef beta(a):\n    return a\n")
        new = self.index("def alpha(a):\n    return a\n\ndef beta(a,b,c,d,e,f):\n    return a\n")
        changes = matching.transitions([self.finding(old, "alpha")], [self.finding(new, "beta")],
                                       {"file.py": old}, {"file.py": new}, self.files())
        self.assertEqual({c["state"] for c in changes}, {"introduced", "resolved"})
        self.assertEqual(len(changes), 2)

    def test_line_shifts_and_file_rename_do_not_introduce_smell(self):
        text = "def alpha(a,b,c,d,e,f):\n    return a\n"
        old, new = self.index(text), self.index("# shifted\n\n" + text)
        changes = matching.transitions(
            [self.finding(old, "alpha", "old.py")], [self.finding(new, "alpha", "new.py")],
            {"old.py": old}, {"new.py": new}, self.files("old.py", "new.py"))
        self.assertEqual([c["state"] for c in changes], ["persisting"])

    def test_pure_function_rename_preserves_finding(self):
        old = self.index("def alpha(a,b,c,d,e,f):\n    return a + b\n")
        new = self.index("def renamed(a,b,c,d,e,f):\n    return a + b\n")
        changes = matching.transitions([self.finding(old, "alpha")], [self.finding(new, "renamed")],
                                       {"file.py": old}, {"file.py": new}, self.files())
        self.assertEqual([c["state"] for c in changes], ["persisting"])

    def test_added_and_deleted_files_are_explicit_absence(self):
        index = self.index("def alpha(a,b,c,d,e,f):\n    return a\n")
        finding = self.finding(index, "alpha")
        added = matching.transitions([], [finding], {}, {"file.py": index}, self.files(None, "file.py"))
        removed = matching.transitions([finding], [], {"file.py": index}, {}, self.files("file.py", None))
        self.assertEqual(added[0]["state"], "introduced")
        self.assertEqual(removed[0]["state"], "resolved")

    def test_identical_controls_in_different_functions_remain_distinct(self):
        body = "\n    if a and b and c and d and e and f:\n        return True\n"
        text = "def alpha(a,b,c,d,e,f):" + body + "\ndef beta(a,b,c,d,e,f):" + body
        old, new = self.index(text), self.index("# shifted\n" + text)
        before = [self.finding(old, name + ".<if>", rule="R0916") for name in ("alpha", "beta")]
        after = [self.finding(new, name + ".<if>", rule="R0916") for name in ("alpha", "beta")]
        changes = matching.transitions(before, after, {"file.py": old}, {"file.py": new}, self.files())
        self.assertEqual([c["state"] for c in changes], ["persisting", "persisting"])

    def test_ambiguous_rename_and_rewrite_is_not_counted_as_new(self):
        old = self.index("def alpha(a,b,c,d,e,f):\n    return a + b + c + d + e + f\n")
        new = self.index("def beta(a,b,c,d,e,f):\n    return a * b * c * d * e * f\n")
        with self.assertRaisesRegex(Incomplete, "ambiguous_finding_lineage"):
            matching.transitions([self.finding(old, "alpha")], [self.finding(new, "beta")],
                                 {"file.py": old}, {"file.py": new}, self.files())

    def test_failed_index_does_not_mean_zero_findings(self):
        with self.assertRaisesRegex(Incomplete, "incomplete_entity_index"):
            matching.transitions([], [], {"file.py": {"status": "incomplete"}}, {}, self.files())

    def test_omitted_index_does_not_mean_zero_findings(self):
        with self.assertRaisesRegex(Incomplete, "incomplete_entity_index"):
            matching.transitions([], [], {}, {}, self.files())

    def test_native_entity_attribution_must_be_unique(self):
        index = {"entities": [{"id": "one", "kind": "function", "name": "work", "qualified": "Class.work"},
                              {"id": "two", "kind": "function", "name": "work", "qualified": "Class.work"}]}
        with self.assertRaisesRegex(Incomplete, "ambiguous_native"):
            matching.bind({"entity": "Class|work"}, index, "java")


class CheckpointTests(unittest.TestCase):
    def test_story_process_preserves_splits_shares_pr_and_repairs_exports(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = SimpleNamespace(output=root / "output", parser_tools=root / "parsers",
                                   study=root / "study", analysis=root / "metadata",
                                   source=None, story=None, limit=1)
            selection = {"stories": [
                {"row_id": "Apache:ONE", "source": "Apache", "partition": "train", "pairs": ["one"]},
                {"row_id": "Apache:TWO", "source": "Apache", "partition": "test", "pairs": ["one"]}],
                "pairs": {"one": {"value": {"files": [{"path": "file.py", "status": "modified",
                                                      "blob_sha": "a" * 40}]}}}}
            targets = {"any_supported_smell": {"language": None},
                       "python.pylint.R0913": {"language": "python"}}
            pair = {"url": "https://github.com/owner/repo/pull/1", "status": "complete", "reasons": [],
                    "transitions": [{"state": "introduced", "target": "python.pylint.R0913"}]}
            bundles.save(args.parser_tools / "comparisons" / digest({}), {}, {"status": "succeeded"})
            write(args.output / "pairs/one/proof.json", {"status": "ready"})
            with patch.object(pairs, "select", return_value=selection), \
                    patch.object(pairs, "validate_prepared", return_value={}), \
                    patch.object(workflow, "context", return_value=({}, targets, None, None)), \
                    patch.object(workflow, "pair_result", return_value=pair) as compare:
                workflow.process(args, None, None, None)
                rows = list(csv.DictReader(io.StringIO((args.output / "story_labels.csv").read_text())))
                self.assertEqual([r["status"] for r in rows], ["complete", "not_processed"])
                self.assertEqual(rows[1]["introduced::any_supported_smell"], "")
                (args.output / "story_labels.csv").write_text("interrupted export")
                args.limit = None
                workflow.process(args, None, None, None)
                rows = list(csv.DictReader(io.StringIO((args.output / "story_labels.csv").read_text())))
                self.assertEqual([r["partition"] for r in rows], ["train", "test"])
                self.assertEqual([r["introduced::any_supported_smell"] for r in rows], ["1", "1"])
                self.assertEqual(compare.call_count, 2)
                self.assertFalse(read(args.output / "progress.json")["sources"]["Apache"]["meets_story_count_minimum"])
                compare.return_value = {**pair, "transitions": []}
                with self.assertRaisesRegex(ValueError, "checkpoint differs"):
                    workflow.process(args, None, None, None)

    def test_checkpoint_reuse_and_tampering(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            audit = root / "audit"
            audit.mkdir()
            (audit / "native.log").write_text("controlled report\n")
            identity, value = {"revision": "a" * 40}, {"status": "complete", "findings": []}
            bundles.save(root / "saved", identity, value, audit)
            self.assertEqual(bundles.load(root / "saved", identity), value)
            with self.assertRaisesRegex(ValueError, "changed"):
                bundles.load(root / "saved", {"revision": "b" * 40})
            (root / "saved/audit/native.log").write_text("changed\n")
            with self.assertRaisesRegex(ValueError, "changed"):
                bundles.load(root / "saved", identity)

    def test_checkpoint_value_tampering_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "saved"
            bundles.save(directory, {}, {"status": "pending"})
            value = read(directory / "record.json")
            value["value"]["status"] = "complete"
            write(directory / "record.json", value)
            with self.assertRaisesRegex(ValueError, "changed"):
                bundles.load(directory, {})

    def test_prepare_seal_rejects_changed_base_and_does_not_refetch(self):
        info = PairProofTests().info()
        selection = {"source_sha256": pairs.source_hash(),
                     "pairs": {"one": {"metadata_sha256": "metadata", "value": info}}}
        proof = {"repository": info["repository"], "url": info["url"],
                 "before": "c" * 40, "after": info["revision"], "merge_sha": "b" * 40,
                 "all_files": pairs.changed_files(info["files"]), "files": pairs.supported_files(info["files"])}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(pairs, "prove", return_value=proof) as prove:
                pairs.prepare(root, selection, None)
                pairs.prepare(root, selection, None)
                self.assertEqual(prove.call_count, 1)
            value = read(root / "pairs/one/proof.json")
            value["before"] = "d" * 40
            write(root / "pairs/one/proof.json", value)
            with self.assertRaisesRegex(ValueError, "proof changed"):
                pairs.validate_prepared(root, selection)

    def test_sides_cleanup_source_and_resume_without_downloading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            scratch = root / "scratch"
            scratch.mkdir()
            args = SimpleNamespace(output=root / "output", scratch=scratch)
            proof = {"repository": "owner/repo", "before": "a" * 40, "after": "b" * 40,
                     "files": [{"before": "file.py", "after": "file.py", "status": "modified",
                                "before_language": "python", "after_language": "python",
                                "blob_sha": blob_sha(b"value = 2\n")}]}
            sources = []
            def snapshot(directory, repository, revision):
                self.assertTrue(all(not p.exists() for p in sources))
                source = directory / "source"
                source.mkdir(parents=True)
                (source / "file.py").write_text("value = " + ("1" if revision == "a" * 40 else "2") + "\n")
                sources.append(source)
                files = {"file.py": sha(source / "file.py")}
                return directory, {"files": files, "original_files": files}
            def analyze(args, source, required, *unused):
                return {"status": "complete", "reasons": [], "findings": [], "indexes": {},
                        "source_files": {"file.py": sha(source / "file.py")}}
            common = SimpleNamespace(verify_original_files=lambda source, files:
                                     self.assertEqual({p: sha(source / p) for p in files}, files))
            with patch.object(snapshots, "snapshot", side_effect=snapshot) as download, \
                    patch.object(analysis, "analyze_source", side_effect=analyze):
                for name in ("before", "after", "before", "after"):
                    result = analysis.side(args, "one", proof, name, {}, {}, None, None, common, None)
                    self.assertEqual(result["status"], "complete")
                self.assertEqual(download.call_count, 2)
            self.assertEqual(list(scratch.iterdir()), [])

    def test_missing_side_blocks_whole_story_labels(self):
        result = workflow.compare_sides({"files": []},
                                       {"status": "pending", "reasons": ["no_coverage"]},
                                       {"status": "complete", "reasons": []})
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["transitions"], [])
        labels = workflow.labels(result, {"any_supported_smell": {"language": None},
                                          "python.pylint.R0913": {"language": "python"}})
        self.assertTrue(all(value is None for value in labels.values()))

    def test_applicability_and_transition_labels_are_separate(self):
        story = {"status": "complete", "languages": ["python"],
                 "changes": {"introduced": ["python.pylint.R0913"], "resolved": [], "persisting": []}}
        targets = {"any_supported_smell": {"language": None},
                   "python.pylint.R0913": {"language": "python"}, "java.example": {"language": "java"}}
        labels = workflow.labels(story, targets)
        self.assertEqual(labels["introduced::python.pylint.R0913"], 1)
        self.assertEqual(labels["resolved::any_supported_smell"], 0)
        self.assertIsNone(labels["introduced::java.example"])


if __name__ == "__main__":
    unittest.main()

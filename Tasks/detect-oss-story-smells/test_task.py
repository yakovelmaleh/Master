import csv
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import cohort
import run_task
import tools


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_whole_story_unknown_and_language_na(self):
        targets = {"any_supported_smell": {"language": None},
                   "python.pylint.R0913": {"language": "python"},
                   "java.example": {"language": "java"}}
        value = {"status": "pending", "languages": ["python"], "smells": ["python.pylint.R0913"]}
        self.assertEqual(set(run_task.labels(value, targets).values()), {None})
        value["status"] = "complete"
        self.assertEqual(run_task.labels(value, targets),
                         {"any_supported_smell": 1, "python.pylint.R0913": 1, "java.example": None})
        value["smells"] = []
        self.assertEqual(run_task.labels(value, targets)["python.pylint.R0913"], 0)

    def test_missing_native_coverage_is_not_clean(self):
        with self.assertRaisesRegex(ValueError, "omitted"):
            tools.validate_report({"coverage": [], "findings": [], "errors": {}}, "python", {"a.py"})
        tools.validate_report({"coverage": [], "findings": [], "errors": {"a.py": "parse"}},
                              "python", {"a.py"})
        with self.assertRaisesRegex(ValueError, "uncovered"):
            tools.validate_report({"coverage": [], "findings": [{"path": "a.py", "rule": "R0913", "line": 1}],
                                   "errors": {"a.py": "parse"}}, "python", {"a.py"})

    def test_portable_native_replay_and_tampering(self):
        source = self.root / "output"
        source.mkdir()
        tools.write(source / "native.json", {"coverage": ["a.py"], "findings": [], "errors": {}})
        for name in ("stdout.log", "stderr.log"):
            (source / name).write_text("")
        snapshot = {"repository": "owner/repo", "revision": "a" * 40, "files": {"a.py": "hash"}}
        identity = run_task.native_key(snapshot, "python", {"qualified": "pin"})
        target = self.root / "portable" / tools.digest(identity)
        value, saved = run_task.save_native(target, identity, snapshot, source)
        self.assertEqual(saved, snapshot)
        self.assertEqual(value["coverage"], ["a.py"])
        self.assertEqual(run_task.load_native(target, identity), (value, snapshot))
        (target / "native.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            run_task.load_native(target, identity)

    def test_frozen_selection_preserves_partitions(self):
        story = {"source": "Apache", "row_id": "Apache:ONE-1", "partition": "test",
                 "status": "done", "raw_sha256": "raw", "links": []}
        study, analysis, output = [self.root / s for s in ("study", "analysis", "output")]
        tools.write(study / "splits/Apache.json", {"assignment": {"Apache:ONE-1": "test"}})
        tools.write(analysis / "summary.json", {})
        (analysis / "stories.csv").write_text("row_id,has_supported_merged_pr\nApache:ONE-1,True\n")
        with patch.object(cohort, "EXPECTED", {"Apache": 1}), \
                patch.object(cohort, "verify_inputs", return_value=({"binding": {}}, {"stories": [story]})), \
                patch.object(cohort, "references", return_value={"revisions": [], "reasons": []}):
            result = cohort.initialize(study, analysis, output, None, None)
            self.assertEqual(result["stories"][0]["partition"], "test")
            self.assertEqual(cohort.initialize(study, analysis, output, None, None), result)
            story["partition"] = "train"
            with self.assertRaisesRegex(ValueError, "partition"):
                cohort.initialize(study, analysis, output, None, None)

    def test_metadata_checksum_and_unsupported_links(self):
        import re
        study, analysis = self.root / "study", self.root / "analysis"
        url = "https://github.com/owner/repo/pull/1"
        unsupported = "https://other.example/merge_requests/1"
        story = {"source": "Apache", "row_id": "Apache:ONE-1", "links": [url]}
        raw = study / "raw/Apache/ONE-1.json"
        tools.write(raw, {})
        story["raw_sha256"] = tools.sha(raw)
        evidence = SimpleNamespace(links=lambda _: [url, unsupported], LINK=re.compile(re.escape(url)))
        decision = {"status": "resolved", "value": {
            "url": url, "repository": "owner/repo", "revision": "a" * 40,
            "provenance": {"merged_at": "2026-01-01"},
            "files": [{"path": "a.py", "status": "modified"}]}}
        path = analysis / "decisions" / (tools.digest(url) + ".json")
        packet = {"url": url, "decision": decision, "decision_sha256": tools.digest(decision)}
        tools.write(path, packet)
        result = cohort.references(story, study, analysis, evidence)
        self.assertEqual(result["reasons"], ["unsupported_delivery_reference"])
        self.assertEqual(result["revisions"][0]["files"], {"a.py": "python"})
        packet["decision_sha256"] = "wrong"
        tools.write(path, packet)
        with self.assertRaisesRegex(ValueError, "checksum"):
            cohort.references(story, study, analysis, evidence)

    def test_transient_snapshot_failure_is_not_a_story_exclusion(self):
        args = SimpleNamespace(output=self.root / "run", study=self.root / "study", scratch=self.root)
        info = {"repository": "owner/repo", "revision": "a" * 40, "files": {"a.py": "python"}}
        class Excluded(Exception):
            pass
        evidence = SimpleNamespace(EvidenceExcluded=Excluded)
        with patch.object(evidence, "snapshot", create=True, side_effect=Excluded("archive_http_500")) as fetch, \
                patch.object(run_task.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "Transient"):
                run_task.revision(args, info, {}, {}, None, None, evidence, None, None)
        self.assertEqual(fetch.call_count, 4)
        self.assertFalse((args.output / "snapshot_failures").exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_known_snapshot_failure_resumes_without_downloading(self):
        args = SimpleNamespace(output=self.root / "run", study=self.root / "study", scratch=self.root)
        info = {"repository": "owner/repo", "revision": "a" * 40, "files": {"a.py": "python"}}
        class Excluded(Exception):
            pass
        evidence = SimpleNamespace(EvidenceExcluded=Excluded)
        with patch.object(evidence, "snapshot", create=True, side_effect=Excluded("archive_http_404")) as fetch:
            for _ in range(2):
                with self.assertRaisesRegex(Excluded, "404"):
                    run_task.revision(args, info, {}, {}, None, None, evidence, None, None)
            self.assertEqual(fetch.call_count, 1)

    def test_native_environment_drops_credentials_and_project_pythonpath(self):
        with patch.dict("os.environ", {"GITHUB_TOKEN": "test-not-secret", "PYTHONPATH": "/untrusted",
                                       "HOME": "/shared"}):
            env = tools.environment(self.root / "private")
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn("PYTHONPATH", env)
        self.assertEqual(env["HOME"], str(self.root / "private"))
        with patch.dict(os.environ, {"GITHUB_TOKEN": "test-not-secret"}):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                with run_task.java_environment(self.root / "java-private"):
                    self.assertNotIn("GITHUB_TOKEN", os.environ)
                    raise RuntimeError("failed")
            self.assertEqual(os.environ["GITHUB_TOKEN"], "test-not-secret")

    def test_validated_java_reuse_never_fetches_source(self):
        args = SimpleNamespace(output=self.root / "new", study=self.root / "old")
        info = {"repository": "owner/repo", "revision": "a" * 40, "files": {"a.java": "java"}}
        def directory(root, *_):
            return root / "streaming/revisions/key"
        original = directory(args.study)
        value = {"status": "analyzed", "coverage": ["a.java"], "findings": []}
        tools.write(original / "result.json", value)
        tools.write(original / "audit/snapshot.json",
                    {"repository": info["repository"], "revision": info["revision"], "files": {"a.java": "hash"}})
        before = tools.sha(original / "result.json")
        validations = []
        def validate(path, profile, result):
            self.assertEqual(tools.read(path / "result.json"), result)
            validations.append(str(path))
            return result
        def load(root, *unused):
            path = directory(root)
            return validate(path, {}, tools.read(path / "result.json"))
        streaming = SimpleNamespace(revision_directory=directory, load_revision=load, validate_revision=validate)
        result = run_task.revision(args, info, {}, {}, None, None, None, None, streaming)
        self.assertEqual(result["java"][0], value)
        self.assertEqual(len(validations), 3)
        self.assertEqual(tools.sha(original / "result.json"), before)
        self.assertTrue((directory(args.output / "java") / "result.json").exists())

    def test_revision_cleanup_on_native_failure(self):
        args = SimpleNamespace(output=self.root / "run", study=self.root / "study",
                               scratch=self.root / "scratch", tools=self.root / "tools")
        args.scratch.mkdir()
        info = {"repository": "owner/repo", "revision": "a" * 40, "files": {"a.py": "python"}}
        def snapshot(root, repository, revision):
            cache = root / "cache"
            (cache / "source").mkdir(parents=True)
            (cache / "source/a.py").write_text("x = 1")
            return cache, {"repository": repository, "revision": revision, "files": {"a.py": "hash"}}
        evidence = SimpleNamespace(snapshot=snapshot, EvidenceExcluded=LookupError)
        common = SimpleNamespace(verify_tree=lambda *_: None)
        with patch.object(tools, "invoke", side_effect=RuntimeError("native failure")):
            with self.assertRaisesRegex(RuntimeError, "native failure"):
                run_task.revision(args, info, {}, {}, None, common, evidence, None, None)
        self.assertEqual(list(args.scratch.iterdir()), [])
        self.assertFalse((args.output / "revisions").exists())

    def test_partial_revision_does_not_export_positive_story(self):
        args = SimpleNamespace(output=self.root)
        directory = self.root / "revisions/one"
        tools.write(directory / "result.json", {})
        story = {"row_id": "Apache:ONE-1", "source": "Apache", "partition": "train",
                 "evidence": {"reasons": [], "revisions": [
                     {"files": {"a.py": "python", "b.py": "python"}}]}}
        targets = {"any_supported_smell": {"language": None},
                   "python.pylint.R0913": {"language": "python", "rule": "R0913"}}
        result = {"python": ({"coverage": ["a.py"], "findings": [
            {"path": "a.py", "rule": "R0913", "line": 1}]}, {"files": {"a.py": "", "b.py": ""}}, directory)}
        with patch.object(run_task, "revision", return_value=result):
            saved = run_task.story_result(args, story, {}, targets, {}, None, None,
                                         SimpleNamespace(EvidenceExcluded=LookupError), None, None)
        self.assertEqual(saved["status"], "pending")
        self.assertEqual(saved["smells"], [])
        self.assertTrue(all(v is None for v in run_task.labels(saved, targets).values()))

    def test_java_crash_preserves_logs_before_scratch_cleanup(self):
        args = SimpleNamespace(output=self.root / "run", study=self.root / "old",
                               scratch=self.root / "scratch")
        args.scratch.mkdir()
        info = {"repository": "owner/repo", "revision": "a" * 40, "files": {"A.java": "java"}}
        def snapshot(root, repository, revision):
            cache = root / "cache"
            (cache / "source").mkdir(parents=True)
            return cache, {"repository": repository, "revision": revision, "files": {}}
        def execute(tool, profile, source, output, **kwargs):
            output.with_suffix(".err").write_text("native crash details")
            raise RuntimeError("native crash")
        streaming = SimpleNamespace(
            revision_directory=lambda root, *_: root / "streaming/revisions/key",
            revision_identity=lambda *_: {"key": "java"})
        detectors = SimpleNamespace(execute=execute, NativeAnalysisIncomplete=LookupError,
                                    ReportAttributionIncomplete=EOFError)
        with self.assertRaisesRegex(RuntimeError, "native crash"):
            run_task.revision(args, info, {}, {}, None,
                              SimpleNamespace(verify_tree=lambda *_: None),
                              SimpleNamespace(snapshot=snapshot, EvidenceExcluded=LookupError),
                              detectors, streaming)
        self.assertEqual(list(args.scratch.iterdir()), [])
        self.assertEqual(next((args.output / "errors").rglob("native.err")).read_text(),
                         "native crash details")

    def test_process_resume_and_export_rejects_changed_checkpoint(self):
        args = SimpleNamespace(output=self.root / "run", study=self.root / "old",
                               analysis=self.root / "metadata", tools=self.root / "tools",
                               java_profile=self.root / "java-profile.json", storage=self.root,
                               source=None, limit=None)
        java_tool = self.root / "java-tool"
        tools.write(java_tool / "qualified.json", {"status": "succeeded"})
        java_profile = {"catalog": {"implementation": ["Long Method"], "design": ["God Class"]}}
        detectors = SimpleNamespace(load_profile=lambda _: java_profile, qualified=lambda *_: java_tool)
        stories = []
        for key, filename in (("ONE-1", "a.py"), ("ONE-2", "b.py")):
            stories.append({"row_id": "Apache:" + key, "source": "Apache", "partition": "test",
                            "evidence": {"reasons": [], "revisions": [{
                                "repository": "owner/repo", "revision": key, "files": {filename: "python"}}]}})
        def revision(_args, info, *_):
            name = next(iter(info["files"]))
            directory = args.output / "revisions" / info["revision"]
            covered = name == "a.py"
            value = {"coverage": [name] if covered else [],
                     "findings": [{"path": name, "rule": "R0913", "line": 1}] if covered else []}
            tools.immutable(directory / "result.json", value)
            return {"python": (value, {"files": {name: "hash"}}, directory)}
        with patch.object(cohort, "validate_cohort", return_value={"stories": stories}), \
                patch.object(tools, "verify_installation"), \
                patch.object(tools, "require_qualified", return_value={"status": "succeeded"}), \
                patch.object(run_task, "revision", side_effect=revision):
            for _ in range(2):
                run_task.process(args, None, SimpleNamespace(EvidenceExcluded=LookupError), detectors, None)
                with (args.output / "story_labels.csv").open(newline="") as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual(rows[0]["python.pylint.R0913"], "1")
                self.assertEqual(rows[1]["any_supported_smell"], "")
                self.assertEqual(rows[1]["status"], "pending")
                self.assertEqual([r["partition"] for r in rows], ["test", "test"])
            path = args.output / "stories" / (tools.digest(stories[0]["row_id"]) + ".json")
            altered = tools.read(path)
            altered["smells"] = []
            tools.write(path, altered)
            with self.assertRaisesRegex(ValueError, "differs from preserved"):
                run_task.process(args, None, SimpleNamespace(EvidenceExcluded=LookupError), detectors, None)


if __name__ == "__main__":
    unittest.main()

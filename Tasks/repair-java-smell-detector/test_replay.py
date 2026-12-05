from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compare-pr-code-smells"))
import bundles
import analysis
import snapshots
from shared import digest, write
from smoke_pr import reparse_sides


class ReplayTests(unittest.TestCase):
    def test_replay_rejects_different_profile_before_using_native_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write(root / "run.json", {"profile_sha256": "other", "proof_sha256": "proof"})
            with patch.object(snapshots, "snapshot") as fetch, self.assertRaisesRegex(
                    ValueError, "another tool/profile"):
                reparse_sides(root, None, {"proof_sha256": "proof"}, {}, {}, {}, None, None)
            fetch.assert_not_called()

    def test_replay_rejects_different_snapshot_before_parsing_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            profile = {"version": "test"}
            proof = {"proof_sha256": "proof", "url": "https://github.com/a/b/pull/1",
                     "repository": "a/b", "before": "a" * 40,
                     "files": [{"before": "A.java", "before_language": "java"}]}
            prior_run = {"profile_sha256": digest(profile), "proof_sha256": "proof"}
            write(root / "run.json", prior_run)
            bundles.save(root / "pairs" / digest(proof["url"]) / "before",
                         {"run_sha256": digest(prior_run), "proof_sha256": digest(proof), "side": "before"},
                         {"source_files": {"A.java": "original"}})
            native = Mock()
            with patch.object(snapshots, "snapshot", return_value=(root, {"files": {"A.java": "changed"}})), (
                    self.assertRaisesRegex(ValueError, "snapshot differs")):
                reparse_sides(root, SimpleNamespace(scratch=root), proof, {}, profile, {}, None, native)
            native.parse_reports.assert_not_called()

    def test_replay_bundles_are_reusable_by_existing_side_reader(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            previous = root / "previous"
            profile = {"version": "test"}
            proof = {"proof_sha256": "sealed-proof", "url": "https://github.com/a/b/pull/1",
                     "repository": "a/b", "before": "a" * 40, "after": "b" * 40,
                     "files": [{"before": "A.java", "before_language": "java",
                                "after": "A.java", "after_language": "java"}]}
            prior_run = {"profile_sha256": digest(profile), "proof_sha256": "sealed-proof"}
            write(previous / "run.json", prior_run)
            artifacts = root / "artifacts"
            native_dir = artifacts / "native/java"
            native_dir.mkdir(parents=True)
            for suffix in (".out", ".err"):
                (native_dir / ("output" + suffix)).write_text("")
            key = digest(proof["url"])
            for side in ("before", "after"):
                bundles.save(previous / "pairs" / key / side,
                             {"run_sha256": digest(prior_run), "proof_sha256": digest(proof), "side": side},
                             {"source_files": {"A.java": "original"}, "indexes": {},
                              "status": "pending", "reasons": ["report_attribution"], "findings": []},
                             artifacts)
            native = Mock()
            native.parse_reports.return_value = {"coverage": ["A.java"], "findings": []}
            common = Mock()
            common.source_hash.return_value = "new-runtime"
            args = SimpleNamespace(scratch=root, output=root / "replayed")
            run = {"mode": "replay"}
            with patch.object(snapshots, "snapshot",
                              return_value=(root, {"files": {"A.java": "original"}})):
                reparse_sides(previous, args, proof, run, profile, {}, common, native)
            for side in ("before", "after"):
                value = analysis.side(args, key, proof, side, run, {}, profile, None, common, native)
                self.assertEqual("complete", value["status"])
                self.assertEqual([], value["reasons"])
            self.assertEqual(2, native.parse_reports.call_count)
            native.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()

import json
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest

TASK = Path(__file__).resolve().parents[1]


class RunnerBindingTests(unittest.TestCase):
    def child(self, source):
        setup = """
import sys
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
network = patch('socket.socket.connect', side_effect=AssertionError('no network'))
network.start()
"""
        result = subprocess.run([sys.executable, "-c", setup + textwrap.dedent(source), str(TASK)],
                                text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    def test_fresh_process_reproduces_collision_without_fixture_imports(self):
        value = self.child("""
            import runner_binding
            try:
                from run_experiment import score_request
            except ImportError:
                print('{"collision": true}')
            else:
                raise AssertionError("Regression probe unexpectedly imported the original runner")
        """)
        self.assertTrue(value["collision"])

    def test_bound_fresh_process_reads_completed_cache_without_model_or_cloud(self):
        value = self.child("""
            import json
            from pathlib import Path
            import tempfile
            import runner_binding
            original = runner_binding.bind_original()
            from run_experiment import score_request
            assert score_request is original.score_request
            from prompt_inference import batch_scores
            from protocol import write_json, file_hash
            class Forbidden:
                def __getattr__(self, name):
                    raise AssertionError("Existing cache must not need a model or cloud query")
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                write_json(root / "study.json", {"synthetic": True})
                path = root / "batches/validation/cell/0.json"
                scores = [{"row_id": "a", "label": 0, "score": .1},
                          {"row_id": "b", "label": 1, "score": .9}]
                write_json(path, scores)
                marker = {"start": 0, "rows": 2, "scores_sha256": file_hash(path)}
                assert batch_scores(root, {"batch_rows": 2}, Forbidden(), "cell",
                                    "validation", 0, [], scores, marker) == scores
            print('{"completed_cache_read": true}')
        """)
        self.assertTrue(value["completed_cache_read"])

    def test_existing_wrong_module_is_rejected_not_silently_replaced(self):
        value = self.child("""
            import runner_binding
            import run_experiment
            from cloud_control import ControlError
            try:
                runner_binding.bind_original()
            except ControlError:
                assert sys.modules["run_experiment"] is run_experiment
                print('{"conflict_rejected": true}')
            else:
                raise AssertionError("Conflicting module was accepted")
        """)
        self.assertTrue(value["conflict_rejected"])


if __name__ == "__main__":
    unittest.main()

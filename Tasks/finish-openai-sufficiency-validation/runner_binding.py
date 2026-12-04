"""Bind the shared helpers' unqualified import to the fingerprinted original file."""

import importlib.util
from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
sys.path.insert(0, str(TASK.parent / "canonicalize-openai-sufficiency-scoring"))
import canonical_scoring
from cloud_control import ControlError
from protocol import digest, file_hash

ORIGINAL = TASK.parent / "train-openai-instability-within-project/run_experiment.py"


def implementation_hash():
    return digest({p.name: file_hash(p) for p in (TASK / "runner_binding.py", TASK / "bound_scoring.py")})


def bind_original():
    current = sys.modules.get("run_experiment")
    if current is None:
        spec = importlib.util.spec_from_file_location("run_experiment", ORIGINAL)
        current = importlib.util.module_from_spec(spec)
        sys.modules["run_experiment"] = current
        try:
            spec.loader.exec_module(current)
        except BaseException:
            del sys.modules["run_experiment"]
            raise
    if (Path(getattr(current, "__file__", "")).resolve() != ORIGINAL.resolve()
            or not callable(getattr(current, "score_request", None))
            or Path(current.score_request.__code__.co_filename).resolve() != ORIGINAL.resolve()):
        raise ControlError("Conflicting runner already imported; never replace it silently.")
    return current

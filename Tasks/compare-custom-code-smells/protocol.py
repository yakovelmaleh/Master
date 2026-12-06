"""Independent custom-detector protocol; frozen native inputs stay read-only."""

from importlib.metadata import version
from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
REPO = TASK.parents[1]
sys.path.insert(0, str(TASK.parent / "compare-pr-code-smells"))
import bundles
import entities
import matching
import pairs
from shared import Incomplete, blob_sha, digest, immutable, read, sha, write

sys.path.insert(0, str(TASK.parent / "syntax-smell-detectors"))
import detector

VERSION = "custom-changed-file-smell-delta-v1"
STATES = ("introduced", "resolved", "persisting")


def engine():
    requirements = TASK.parent / "syntax-smell-detectors/requirements.txt"
    packages = {}
    for line in requirements.read_text().splitlines():
        name, expected = line.split("==")
        packages[name] = version(name)
        if packages[name] != expected:
            raise ValueError("Parser version differs from protocol: " + name)
    return {"protocol": VERSION, "detector": detector.VERSION,
            "detector_sha256": sha(Path(detector.__file__)), "packages": packages,
            "rules": detector.RULES,
            "implementation": {p.name: sha(p) for p in sorted(TASK.glob("*.py"))
                               if not p.name.startswith("test_")},
            "shared": {name: sha(TASK.parent / "compare-pr-code-smells" / name)
                       for name in ("bundles.py", "entities.py", "matching.py", "pairs.py", "shared.py")}}


def load_prepared(directory):
    selection = read(directory / "cohort.json")
    pairs.validate_prepared(directory, selection)
    counts = {source: sum(s["source"] == source for s in selection["stories"])
              for source in pairs.population.EXPECTED}
    if len(selection["stories"]) != 860 or counts != pairs.population.EXPECTED:
        raise ValueError("Not the frozen 860-story selection.")
    return selection

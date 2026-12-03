"""Shared primitives and unchanged, previously qualified detector adapters."""

import hashlib
import importlib
from pathlib import Path
import sys


TASK = Path(__file__).resolve().parent
REPO = TASK.parents[1]
LEGACY = REPO / "Tasks/detect-oss-story-smells"
sys.path.insert(0, str(LEGACY))
tools = importlib.import_module("tools")
after = importlib.import_module("run_task")
population = importlib.import_module("cohort")
digest, sha, read, write, immutable = tools.digest, tools.sha, tools.read, tools.write, tools.immutable
LANGUAGES = {".java": "java", ".py": "python", ".cs": "csharp"}
PROTOCOL = "verified-merged-pr-smell-delta-v1"


class Incomplete(Exception):
    """A documented evidence/coverage gap, never a negative label."""


def source_hash():
    files = [p for p in TASK.rglob("*") if p.is_file() and
             p.suffix in (".py", ".json", ".txt", ".java", ".cs", ".csproj", ".Config") and
             not p.name.startswith(("test_", ".")) and
             not {"__pycache__", "cluster_runs"} & set(p.parts)]
    return digest({"comparison": {p.relative_to(TASK).as_posix(): sha(p) for p in sorted(files)},
                   "detectors": tools.task_hash()})


def blob_sha(content):
    return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()


def runtime(repo):
    sys.path.insert(0, str(repo))
    return tuple(importlib.import_module("Code_Smells_Detection.runtime." + name)
                 for name in ("common", "evidence", "detectors", "streaming"))

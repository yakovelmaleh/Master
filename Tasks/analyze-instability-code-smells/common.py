"""Versioned experiment identities and atomic, immutable artifacts."""

import hashlib
import json
import os
from pathlib import Path
import tempfile

TASK = Path(__file__).resolve().parent
LEVELS = (5, 10, 15, 20)
STATES = ("introduced", "resolved", "persisting")
RULES = ("any_custom_smell", "SYN001", "SYN002", "SYN003", "SYN004")
TARGETS = tuple(f"{state}::{rule}" for state in STATES for rule in RULES)
K_COLUMNS = tuple(f"is_change_text_num_words_{k}" for k in LEVELS)
LABEL_SHA = "07397bd989fecb0ad1a44e43fba28970842140469dd9647cbb4d904dd4f9a82e"
CUSTOM_RUN = "656f76b449a03e1120c16824367fee1647bfeab4131c5207d02f66266fdf3421"
PARTITIONS = ("train", "validation", "test")


def read(path):
    return json.loads(Path(path).read_text())


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        stream.write(raw)
        name = stream.name
    os.replace(name, path)


def immutable(path, value):
    path = Path(path)
    if path.exists():
        if read(path) != value:
            raise ValueError(f"Immutable artifact changed: {path}")
    else:
        write(path, value)


def source_identity():
    return {p.name: sha(p) for p in sorted(TASK.iterdir())
            if p.suffix in (".py", ".json", ".txt") and not p.name.startswith("test_")}


def verify(output):
    manifest = read(output / "prepared.json")
    if manifest["implementation"] != source_identity():
        raise ValueError("Implementation changed; use a new experiment output.")
    for name, checksum in manifest["artifacts"].items():
        if sha(output / name) != checksum:
            raise ValueError(f"Prepared artifact changed: {name}")
    for name, checksum in manifest["parent_sources"].items():
        if sha(Path(manifest["parent_repo"]) / name) != checksum:
            raise ValueError("Frozen feature/K implementation changed.")
    return manifest

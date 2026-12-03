"""Atomic portable checkpoints with content and artifact integrity checks."""

import os
from pathlib import Path
import shutil
import tempfile

from shared import digest, read, sha, write


def inventory(directory):
    result = {}
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("Checkpoint artifacts must not contain links.")
        if path.is_file() and path != directory / "record.json":
            result[path.relative_to(directory).as_posix()] = sha(path)
    return result


def load(directory, identity):
    record = read(directory / "record.json")
    payload = {key: value for key, value in record.items() if key != "record_sha256"}
    if (record["identity"] != identity or record["record_sha256"] != digest(payload) or
            record["artifacts"] != inventory(directory)):
        raise ValueError("Comparison checkpoint or artifacts changed.")
    return record["value"]


def save(directory, identity, value, artifacts=None):
    directory.parent.mkdir(parents=True, exist_ok=True)
    if directory.exists():
        prior = load(directory, identity)
        if prior != value:
            raise ValueError("Immutable comparison checkpoint differs.")
        return prior
    with tempfile.TemporaryDirectory(prefix="checkpoint-", dir=directory.parent) as temporary:
        temporary = Path(temporary)
        if artifacts:
            inventory(artifacts)
            shutil.copytree(artifacts, temporary / "audit")
        payload = {"identity": identity, "value": value, "artifacts": inventory(temporary)}
        write(temporary / "record.json", {**payload, "record_sha256": digest(payload)})
        load(temporary, identity)
        os.rename(temporary, directory)
    return load(directory, identity)

"""A small isolated parser environment, separate from qualified detector tools."""

from pathlib import Path
import subprocess
import sys

from shared import TASK, immutable, read, sha, tools, write


def setup(root):
    if (root / "manifest.json").exists():
        return verify(root)
    root.mkdir(parents=True, exist_ok=True)
    python = root / "python/bin/python"
    if not python.exists():
        subprocess.run([sys.executable, "-m", "venv", str(root / "python")], check=True)
    requirements = TASK / "requirements-parsers.txt"
    subprocess.run([str(python), "-m", "pip", "download", "--require-hashes", "--only-binary=:all:",
                    "-r", str(requirements), "-d", str(root / "wheels")], check=True)
    subprocess.run([str(python), "-m", "pip", "install", "--require-hashes", "--no-compile", "--no-index",
                    "--find-links", str(root / "wheels"), "-r", str(requirements)], check=True)
    value = {"requirements_sha256": sha(requirements), "files": tools.installed_files(root),
             "packages": subprocess.check_output([str(python), "-m", "pip", "freeze"], text=True)}
    immutable(root / "manifest.json", value)
    return value


def verify(root):
    value = read(root / "manifest.json")
    if (value["requirements_sha256"] != sha(TASK / "requirements-parsers.txt") or
            value["files"] != tools.installed_files(root)):
        raise ValueError("Parser installation changed.")
    return value


def index(root, source, files, output):
    output.mkdir(parents=True, exist_ok=True)
    write(output / "requests.json", files)
    with (output / "stdout.log").open("w") as stdout, (output / "stderr.log").open("w") as stderr:
        subprocess.run([str(root / "python/bin/python"), "-I", "-B", str(TASK / "entities.py"),
                        str(source), str(output / "requests.json"), str(output / "index.json")],
                       cwd=output, env=tools.environment(output / "home"),
                       stdout=stdout, stderr=stderr, timeout=600, check=True)
    value = read(output / "index.json")
    if set(value) != set(files):
        raise ValueError("Entity index silently omitted requested files.")
    for name, item in value.items():
        if item["status"] == "complete" and (
                item["language"] != files[name] or item["sha256"] != sha(source / name)):
            raise ValueError("Entity index source identity changed.")
    return value

"""Pinned tool installation, isolated invocation and native qualification."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

from fixtures import csharp_fixture, python_fixture


TASK = Path(__file__).resolve().parent


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def immutable(path, value):
    if Path(path).exists():
        if read(path) != value:
            raise ValueError(f"Immutable record changed: {path}")
    else:
        write(path, value)


def task_hash():
    files = list(TASK.glob("*.py")) + [TASK / name for name in
                                      ("catalog.json", "toolchain.json", "requirements.txt")]
    files += [TASK / "csharp" / name for name in ("Program.cs", "Runner.csproj", "NuGet.Config")]
    return digest({p.relative_to(TASK).as_posix(): sha(p) for p in files
                   if not p.name.startswith("test_")})


def adapter_hash():
    names = ("catalog.json", "toolchain.json", "requirements.txt", "tools.py", "fixtures.py",
             "python_runner.py", "python_probe.py", "csharp/Program.cs",
             "csharp/Runner.csproj", "csharp/NuGet.Config")
    return digest({name: sha(TASK / name) for name in names})


def environment(home, dotnet=None):
    home.mkdir(parents=True, exist_ok=True)
    env = {key: os.environ[key] for key in ("PATH", "JAVA_HOME", "LANG", "LC_ALL") if key in os.environ}
    env.update(HOME=str(home), TMPDIR=str(home), DOTNET_CLI_HOME=str(home),
               DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1",
               DOTNET_NOLOGO="1", PYTHONDONTWRITEBYTECODE="1")
    if dotnet:
        env["DOTNET_ROOT"] = str(dotnet)
    return env


def installed_files(root):
    folders = ("python", "wheels", "dotnet", "csharp")
    result = {}
    for folder in folders:
        for path in sorted((root / folder).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                result[path.relative_to(root).as_posix()] = sha(path)
    return result


def setup(root):
    root.mkdir(parents=True, exist_ok=True)
    if (root / "manifest.json").exists():
        verify_installation(root)
        return
    pin = read(TASK / "toolchain.json")
    python = root / "python/bin/python"
    if not python.exists():
        subprocess.run([sys.executable, "-m", "venv", str(root / "python")], check=True)
    subprocess.run([str(python), "-m", "pip", "download", "--only-binary=:all:",
                    "-r", str(TASK / "requirements.txt"), "-d", str(root / "wheels")], check=True)
    subprocess.run([str(python), "-m", "pip", "install", "--no-compile", "--no-index",
                    "--find-links", str(root / "wheels"), "-r", str(TASK / "requirements.txt")], check=True)
    sdk = pin["dotnet_sdk"]
    archive = root / "sdk.tar.gz"
    if not archive.exists():
        urllib.request.urlretrieve(sdk["url"], archive)
    h = hashlib.sha512()
    with archive.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    if h.hexdigest() != sdk["sha512"]:
        raise ValueError("Official SDK archive checksum mismatch.")
    if not (root / "dotnet/dotnet").exists():
        (root / "dotnet").mkdir(exist_ok=True)
        with tarfile.open(archive) as stream:
            stream.extractall(root / "dotnet", filter="data")
    build = root / "csharp-build"
    build.mkdir(exist_ok=True)
    for name in ("Runner.csproj", "Program.cs", "NuGet.Config"):
        shutil.copy2(TASK / "csharp" / name, build / name)
    env = environment(root / "setup-home", root / "dotnet")
    subprocess.run([str(root / "dotnet/dotnet"), "build", str(build / "Runner.csproj"),
                    "--configuration", "Release", "--output", str(root / "csharp"),
                    "--nologo"], cwd=build, env=env, check=True)
    packages = subprocess.check_output([str(python), "-m", "pip", "freeze"], text=True)
    value = {"adapter_sha256": adapter_hash(), "toolchain": pin, "packages": packages,
             "files": installed_files(root)}
    immutable(root / "manifest.json", value)
    archive.unlink()


def verify_installation(root):
    value = read(root / "manifest.json")
    if value["adapter_sha256"] != adapter_hash() or installed_files(root) != value["files"]:
        raise ValueError("Tool installation or task implementation changed; use a new tool directory.")
    return value


def invoke(root, language, source, destination):
    destination.mkdir(parents=True, exist_ok=True)
    report = destination / "native.json"
    if language == "python":
        command = [str(root / "python/bin/python"), "-I", "-B", str(TASK / "python_runner.py"),
                   str(source), str(TASK / "catalog.json"), str(report)]
    elif language == "csharp":
        command = [str(root / "dotnet/dotnet"), str(root / "csharp/Runner.dll"),
                   str(source), str(root / "dotnet"), str(TASK / "catalog.json"), str(report)]
    else:
        raise ValueError("Unexpected native language.")
    with (destination / "stdout.log").open("w") as out, (destination / "stderr.log").open("w") as err:
        subprocess.run(command, stdout=out, stderr=err, check=True, cwd=destination,
                       env=environment(destination / "home", root / "dotnet"), timeout=14400)
    value = read(report)
    validate_report(value, language, {p.relative_to(source).as_posix()
                                     for p in source.rglob("*.py" if language == "python" else "*.cs")})
    return value


def validate_report(value, language, files):
    rules = read(TASK / "catalog.json")[language]["rules"]
    coverage = value["coverage"]
    if len(set(coverage)) != len(coverage) or not set(coverage) <= files:
        raise ValueError("Invalid native coverage inventory.")
    if set(coverage) & value["errors"].keys():
        raise ValueError("Failed files cannot also have usable coverage.")
    for finding in value["findings"]:
        if finding["path"] not in coverage or finding["rule"] not in rules or finding["line"] < 1:
            raise ValueError("Unexpected/uncovered native finding.")
    if not value["errors"] and set(coverage) != files:
        raise ValueError("Native tool silently omitted source files.")


def qualify(root, scratch):
    manifest = verify_installation(root)
    for language, fixture, clean_name, bad_name in (
            ("python", python_fixture, "clean.py", "bad.py"),
            ("csharp", csharp_fixture, "Clean.cs", "Bad.cs")):
        destination = root / "qualification" / language
        if (destination / "qualified.json").exists():
            require_qualified(root, language)
            continue
        with tempfile.TemporaryDirectory(prefix="oss-qualification-", dir=scratch) as temporary:
            temporary = Path(temporary)
            source = temporary / "source"
            fixture(source)
            if language == "python":
                (source / "pyproject.toml").write_text(
                    '[tool.pylint.main]\ninit-hook = \'raise RuntimeError("Unexpected project hook")\'\n')
                (source / ".pylintrc").write_text("[MESSAGES CONTROL]\ndisable=all\n")
            source_hashes = {p.name: sha(p) for p in source.iterdir()}
            good = invoke(root, language, source, temporary / "positive")
            expected = set(read(TASK / "catalog.json")[language]["rules"])
            observed = {f["rule"] for f in good["findings"] if f["path"] == bad_name}
            if (good["errors"] or observed != expected or clean_name not in good["coverage"] or
                    any(f["path"] == clean_name for f in good["findings"])):
                raise ValueError(f"{language} qualification failed: expected {expected}, observed {observed}, errors {good['errors']}")
            broken = temporary / "broken"
            broken.mkdir()
            (broken / clean_name).write_text("def broken(:\n" if language == "python" else "class Broken {")
            failure = invoke(root, language, broken, temporary / "failure")
            if failure["coverage"] or not failure["errors"] or failure["findings"]:
                raise ValueError("Syntax failure was not classified as incomplete.")
            guarded = temporary / "guarded"
            fixture(guarded)
            bad_path = guarded / bad_name
            bad_path.write_text(("# pylint: disable=all\n" if language == "python" else
                                 "// <auto-generated/>\n") + bad_path.read_text())
            suppression = invoke(root, language, guarded, temporary / "suppression")
            if bad_name in suppression["coverage"] or bad_name not in suppression["errors"]:
                raise ValueError("Suppressed/generated source was accepted as clean.")
            if language == "python":
                unresolved = temporary / "unresolved"
                unresolved.mkdir()
                (unresolved / "unknown.py").write_text(
                    "from nonexistent_study_module import Missing\n"
                    "class Parent(Missing):\n    pass\nclass Child(Parent):\n    pass\n")
                unknown = invoke(root, language, unresolved, temporary / "unknown")
                if unknown["coverage"] or "unknown.py" not in unknown["errors"]:
                    raise ValueError("Unresolved ancestry was accepted as complete.")
            else:
                unresolved = temporary / "unresolved"
                unresolved.mkdir()
                (unresolved / "Unknown.cs").write_text("public class Unknown : MissingType {}")
                unknown = invoke(root, language, unresolved, temporary / "unknown")
                if unknown["coverage"] or not unknown["errors"]:
                    raise ValueError("Unresolved C# references were accepted as complete.")
            if {p.name: sha(p) for p in source.iterdir()} != source_hashes:
                raise ValueError("Qualification mutated source files.")
            destination.mkdir(parents=True, exist_ok=True)
            write(destination / "positive.json", good)
            write(destination / "failure.json", failure)
            write(destination / "suppression.json", suppression)
            write(destination / "unresolved.json", unknown)
            write(destination / "fixture.json", source_hashes)
            for p in source.iterdir():
                shutil.copy2(p, destination / p.name)
            value = {"status": "succeeded", "adapter_sha256": adapter_hash(),
                     "installation_sha256": digest(manifest),
                     "files": {p.name: sha(p) for p in destination.iterdir() if p.is_file()}}
            immutable(destination / "qualified.json", value)
            print(f"{language}: all {len(expected)} rules, clean control and syntax-error gate qualified.", flush=True)


def require_qualified(root, language):
    value = read(root / "qualification" / language / "qualified.json")
    if (value["status"] != "succeeded" or value["adapter_sha256"] != adapter_hash() or
            value["installation_sha256"] != digest(read(root / "manifest.json"))):
        raise ValueError("Detector qualification identity changed.")
    for name, expected in value["files"].items():
        if sha(root / "qualification" / language / name) != expected:
            raise ValueError("Qualification reports changed.")
    return value

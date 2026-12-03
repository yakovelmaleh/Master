"""Bounded archive extraction with audited, internal link materialization."""

from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import tarfile
import time

from shared import Incomplete, sha, write


def safe_path(value):
    if (not value or value.startswith("/") or "\\" in value or
            re.match(r"^[A-Za-z]:", value) or
            any(p in ("", ".", "..") for p in value.split("/"))):
        raise Incomplete("unsafe_archive_path")
    return PurePosixPath(value).as_posix()


def link_target(name, value, prefix, hard=False):
    if not value or value.startswith("/") or "\\" in value or re.match(r"^[A-Za-z]:", value):
        raise Incomplete("external_archive_link")
    if hard:
        if not value.startswith(prefix + "/"):
            raise Incomplete("external_archive_hardlink")
        target = value[len(prefix) + 1:]
    else:
        target = posixpath.join(posixpath.dirname(name), value)
    target = posixpath.normpath(target)
    if target == ".." or target.startswith("../") or target.startswith("/"):
        raise Incomplete("escaping_archive_link")
    return "" if target == "." else safe_path(target)


def extract(archive, source, max_bytes=20 * 1024**3, max_entries=250000):
    source.mkdir(parents=True, exist_ok=False)
    entries, links, originals = {}, {}, {}
    prefix, total, count = None, 0, 0
    with tarfile.open(archive, "r:gz") as stream:
        for item in stream:
            count += 1
            if count > max_entries:
                raise Incomplete("archive_entry_limit")
            original = safe_path(item.name.rstrip("/"))
            parts = original.split("/")
            if prefix is None:
                prefix = parts[0]
            if parts[0] != prefix:
                raise Incomplete("multiple_archive_roots")
            if len(parts) == 1:
                if not item.isdir():
                    raise Incomplete("invalid_archive_root")
                continue
            name = "/".join(parts[1:])
            if name in entries:
                raise Incomplete("duplicate_archive_path")
            if item.isdir():
                entries[name] = "directory"
            elif item.issym() or item.islnk():
                entries[name] = "link"
                links[name] = {"target": link_target(name, item.linkname, prefix, item.islnk()),
                               "kind": "hardlink" if item.islnk() else "symlink"}
            elif item.isfile():
                entries[name] = "file"
                total += item.size
                if total > max_bytes:
                    raise Incomplete("snapshot_size_limit")
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with stream.extractfile(item) as incoming, path.open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
                if path.stat().st_size != item.size:
                    raise Incomplete("truncated_archive_file")
                originals[name] = sha(path)
            else:
                raise Incomplete("archive_special_file")
    if not originals:
        raise Incomplete("empty_snapshot")
    for name in list(entries):
        parent = posixpath.dirname(name)
        while parent:
            if entries.get(parent, "directory") != "directory":
                raise Incomplete("archive_child_under_file_or_link")
            entries.setdefault(parent, "directory")
            parent = posixpath.dirname(parent)
    children = {}
    for name in entries:
        children.setdefault(posixpath.dirname(name), []).append(name)
    aliases, unresolved = {}, {}

    def materialize(origin, destination, ancestry):
        nonlocal total, count
        if origin in ancestry:
            raise Incomplete("cyclic_archive_link")
        ancestry = ancestry | {origin}
        kind = entries.get(origin, "directory" if origin == "" else None)
        if kind is None:
            parts = origin.split("/")
            for length in range(len(parts) - 1, 0, -1):
                parent = "/".join(parts[:length])
                if parent in links:
                    if parent in ancestry:
                        raise Incomplete("cyclic_archive_link")
                    redirected = posixpath.join(links[parent]["target"], *parts[length:])
                    materialize(redirected, destination, ancestry | {parent})
                    return
            unresolved[destination] = "target_absent_from_archive"
        elif kind == "link":
            if links[origin]["kind"] == "hardlink" and entries.get(links[origin]["target"]) != "file":
                raise Incomplete("nonregular_hardlink_target")
            materialize(links[origin]["target"], destination, ancestry)
        elif kind == "directory":
            (source / destination).mkdir(parents=True, exist_ok=True)
            for child in sorted(children.get(origin, [])):
                materialize(child, posixpath.join(destination, posixpath.basename(child)), ancestry)
        else:
            count += 1
            total += (source / origin).stat().st_size
            if count > max_entries or total > max_bytes:
                raise Incomplete("expanded_link_size_limit")
            path = source / destination
            if path.exists():
                raise Incomplete("materialized_link_collision")
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / origin, path)
            aliases[destination] = origin

    for name in sorted(links):
        materialize(name, name, set())
    for name, kind in entries.items():
        if kind == "directory":
            (source / name).mkdir(parents=True, exist_ok=True)
    files = {p.relative_to(source).as_posix(): sha(p) for p in source.rglob("*") if p.is_file()}
    return {"files": files, "original_files": originals, "links": links,
            "materialized_aliases": aliases, "unresolved_links": unresolved}


def download(archive, url):
    import requests

    with requests.Session() as session:
        session.trust_env = False
        for attempt in range(5):
            try:
                with session.get(url, stream=True, timeout=120, allow_redirects=False) as response:
                    if response.status_code in (429, 500, 502, 503, 504):
                        if attempt == 4:
                            response.raise_for_status()
                        time.sleep(max(2 ** attempt, float(response.headers.get("Retry-After", "0"))))
                        continue
                    if response.status_code in (404, 410):
                        raise Incomplete("source_revision_unavailable")
                    response.raise_for_status()
                    if response.status_code != 200:
                        raise Incomplete("unexpected_archive_redirect")
                    size = 0
                    with archive.open("wb") as stream:
                        for data in response.iter_content(1024 * 1024):
                            size += len(data)
                            if size > 4 * 1024**3:
                                raise Incomplete("compressed_snapshot_size_limit")
                            stream.write(data)
                return
            except requests.exceptions.SSLError:
                raise
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 4:
                    raise
                time.sleep(2 ** attempt)
    raise RuntimeError("Source download exhausted.")


def snapshot(directory, repository, revision):
    if (not re.fullmatch(r"[\w.-]+/[\w.-]+", repository) or
            not re.fullmatch(r"[a-f0-9]{40}", revision)):
        raise ValueError("Unpinned repository/revision.")
    directory.mkdir(parents=True, exist_ok=False)
    archive = directory / "source.tar.gz"
    download(archive, f"https://codeload.github.com/{repository}/tar.gz/{revision}")
    value = {"repository": repository, "revision": revision, "archive_sha256": sha(archive),
             **extract(archive, directory / "source")}
    write(directory / "manifest.json", value)
    archive.unlink()
    return directory, value

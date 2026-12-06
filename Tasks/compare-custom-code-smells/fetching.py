"""Fetch only verified regular changed files, never whole source snapshots."""

import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from protocol import Incomplete, blob_sha, bundles, detector, digest, immutable, read


def source_path(name):
    if (not isinstance(name, str) or not name or "\\" in name or
            PurePosixPath(name).is_absolute() or
            any(part in ("", ".", "..") for part in name.split("/")) or
            any(ord(c) < 32 for c in name)):
        raise ValueError("Unsafe source path.")
    return name


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        raise ValueError("Unexpected download redirect; review repository identity.")


class GitHubFiles:
    def __init__(self, cache):
        self.token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not self.token:
            raise ValueError("Fetch requires an authenticated GitHub environment.")
        self.cache = cache
        self.opener = urllib.request.build_opener(NoRedirect)

    def request(self, url, limit, api=False):
        expected = "api.github.com" if api else "raw.githubusercontent.com"
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != expected:
            raise ValueError("Unexpected download origin.")
        headers = {"User-Agent": "custom-changed-file-smells-v1"}
        if api:
            headers.update(Authorization="Bearer " + self.token,
                           Accept="application/vnd.github+json",
                           **{"X-GitHub-Api-Version": "2022-11-28"})
        try:
            with self.opener.open(urllib.request.Request(url, headers=headers), timeout=60) as response:
                data = response.read(limit + 1)
        except urllib.error.HTTPError as error:
            if error.code in (404, 410):
                raise Incomplete("pinned_file_or_tree_unavailable") from error
            raise
        if len(data) > limit:
            raise Incomplete("download_exceeds_size_limit")
        return data

    def tree(self, repository, revision, recursive=True):
        identity = {"repository": repository, "revision": revision, "recursive": recursive}
        path = self.cache / (digest(identity) + ".json")
        if path.exists():
            packet = read(path)
            if packet["identity"] != identity or packet["sha256"] != digest(packet["value"]):
                raise ValueError("Cached tree changed.")
            return packet["value"]
        suffix = "?recursive=1" if recursive else ""
        value = json.loads(self.request(
            f"https://api.github.com/repos/{repository}/git/trees/{revision}{suffix}",
            16 * 1024 * 1024, api=True))
        if not isinstance(value.get("tree"), list) or not isinstance(value.get("truncated"), bool):
            raise ValueError("Invalid tree response.")
        immutable(path, {"identity": identity, "value": value, "sha256": digest(value)})
        return value

    def entry(self, repository, revision, name):
        tree = self.tree(repository, revision)
        candidates = [entry for entry in tree["tree"] if entry["path"] == name]
        if not candidates and tree["truncated"]:
            parts = name.split("/")
            for position, part in enumerate(parts):
                tree = self.tree(repository, revision, recursive=False)
                if tree["truncated"]:
                    raise Incomplete("truncated_directory_inventory")
                candidates = [entry for entry in tree["tree"] if entry["path"] == part]
                if len(candidates) != 1:
                    break
                if position < len(parts) - 1:
                    if candidates[0]["type"] != "tree":
                        raise Incomplete("non_directory_source_ancestor")
                    revision = candidates[0]["sha"]
        if not candidates:
            raise Incomplete("changed_file_absent_from_pinned_tree")
        if len(candidates) != 1:
            raise ValueError("Duplicate tree entry.")
        return candidates[0]

    def file(self, repository, revision, name, expected=None):
        source_path(name)
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository) or not re.fullmatch("[0-9a-f]{40}", revision):
            raise ValueError("Unpinned repository or revision.")
        entry = self.entry(repository, revision, name)
        if entry["type"] != "blob" or entry["mode"] not in ("100644", "100755"):
            raise Incomplete("changed_file_is_not_regular")
        if not re.fullmatch("[0-9a-f]{40}", entry["sha"]):
            raise ValueError("Invalid blob identity.")
        if expected is not None and entry["sha"] != expected:
            raise ValueError("Tree blob differs from verified PR inventory.")
        url = f"https://raw.githubusercontent.com/{repository}/{revision}/" + urllib.parse.quote(name, safe="/")
        content = self.request(url, detector.MAX_FILE_BYTES)
        if blob_sha(content) != entry["sha"]:
            raise ValueError("Downloaded content differs from pinned tree blob.")
        return content, {"revision": revision, "path": name, "blob_sha": entry["sha"],
                         "mode": entry["mode"], "url": url}


def fetch_pair(output, key, proof, run, client, scratch):
    identity = {"run_sha256": digest(run), "proof_sha256": digest(proof)}
    destination = output / "fetched" / key
    if destination.exists():
        return bundles.load(destination, identity)
    value = {"status": "complete", "reasons": [], "files": {"before": {}, "after": {}}}
    if proof["status"] != "ready":
        value.update(status="pending", reasons=["proof:" + proof["reason"]])
        return bundles.save(destination, identity, value)
    with tempfile.TemporaryDirectory(prefix="custom-files-", dir=scratch) as temporary:
        artifacts = Path(temporary)
        for side in ("before", "after"):
            (artifacts / side).mkdir()
            for change in proof["files"]:
                if not change[side + "_language"]:
                    continue
                name = source_path(change[side])
                expected = change["blob_sha"] if side == "after" or change["status"] == "removed" else None
                try:
                    data, provenance = client.file(proof["repository"], proof[side], name, expected)
                    path = artifacts / side / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as stream:
                        stream.write(data)
                    value["files"][side][name] = {
                        **provenance, "language": change[side + "_language"]}
                except Incomplete as error:
                    value["status"] = "pending"
                    value["reasons"].append(side + ":" + name + ":" + str(error))
        return bundles.save(destination, identity, value, artifacts)

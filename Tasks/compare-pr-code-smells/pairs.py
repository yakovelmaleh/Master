"""Frozen PR-only selection and verified before/after comparison bases."""

import csv
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import time

from shared import Incomplete, LANGUAGES, PROTOCOL, digest, immutable, population, read, sha, source_hash


def changed_files(files, api=False):
    result = {}
    for f in files:
        path = f["filename"] if api else f["path"]
        previous = f.get("previous_filename") if api else f.get("previous_path")
        checksum = f["sha"] if api else f["blob_sha"]
        if path in result:
            raise ValueError("Duplicate PR file.")
        result[path] = {"status": f["status"], "previous_path": previous, "blob_sha": checksum}
    return result


def supported_files(files):
    result = []
    for f in files:
        status = f["status"]
        if status not in ("added", "copied", "modified", "changed", "removed", "renamed"):
            raise Incomplete("unsupported_file_change_status")
        if status == "renamed" and not f.get("previous_path"):
            raise Incomplete("rename_origin_missing")
        before = None if status in ("added", "copied") else f.get("previous_path") or f["path"]
        after = None if status == "removed" else f["path"]
        before_language = LANGUAGES.get(Path(before).suffix.lower()) if before else None
        after_language = LANGUAGES.get(Path(after).suffix.lower()) if after else None
        if before_language or after_language:
            for name in (before, after):
                if name and (Path(name).is_absolute() or ".." in Path(name).parts or "\\" in name):
                    raise ValueError("Unsafe PR file path.")
            result.append({"before": before, "after": after, "status": status,
                           "before_language": before_language, "after_language": after_language,
                           "blob_sha": f["blob_sha"]})
    return result


def select(study, analysis, common, evidence):
    summary, inventory = population.verify_inputs(study, analysis, common)
    with (analysis / "stories.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len({r["row_id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate metadata rows.")
    selected = {r["row_id"] for r in rows if r["has_supported_merged_pr"] == "True"}
    stories = [s for s in inventory["stories"] if s["row_id"] in selected]
    if (len(stories) != 860 or len(selected) != 860 or
            {s: sum(r["source"] == s for r in stories) for s in population.EXPECTED} != population.EXPECTED):
        raise ValueError("Not the approved 860-story selection.")
    comparisons = {}
    for story in stories:
        source, key = story["row_id"].split(":", 1)
        raw = study / "raw" / source / (key + ".json")
        if sha(raw) != story["raw_sha256"]:
            raise ValueError("Frozen story changed.")
        split = read(study / "splits" / (source + ".json"))
        if split["assignment"][story["row_id"]] != story["partition"]:
            raise ValueError("Frozen partition changed.")
        if [u for u in evidence.links(read(raw)) if evidence.LINK.fullmatch(u)] != story["links"]:
            raise ValueError("Frozen story link inventory changed.")
        chosen, omitted = [], []
        for url in story["links"]:
            packet = read(analysis / "decisions" / (digest(url) + ".json"))
            decision = packet["decision"]
            if packet["url"] != url or digest(decision) != packet["decision_sha256"]:
                raise ValueError("Metadata decision checksum changed.")
            if "/pull/" not in url:
                omitted.append({"url": url, "reason": "direct_commit_out_of_scope"})
                continue
            if decision["status"] != "resolved" or not decision["value"]["provenance"].get("merged_at"):
                omitted.append({"url": url, "reason": "not_a_verified_merged_pr"})
                continue
            info = decision["value"]
            if info["url"] != url:
                raise ValueError("PR identity changed.")
            if not supported_files(info["files"]):
                omitted.append({"url": url, "reason": "no_supported_changes"})
                continue
            chosen.append(digest(url))
            comparisons[digest(url)] = {"metadata_sha256": digest(decision), "value": info}
        if not chosen:
            raise ValueError("Selected story has no supported verified merged PR.")
        story.update(pairs=sorted(chosen), omitted_references=omitted)
    return {"protocol": PROTOCOL, "source_sha256": source_hash(), "parent": summary["binding"],
            "summary_sha256": sha(analysis / "summary.json"), "stories": stories, "pairs": comparisons}


class GitHub:
    def __init__(self):
        import requests

        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not token:
            raise ValueError("Preparation requires an authenticated GitHub submission environment.")
        self.session.headers["Authorization"] = "Bearer " + token

    def get(self, path):
        import requests

        if not path.startswith("/repos/") or "://" in path:
            raise ValueError("Unexpected GitHub API scope.")
        for attempt in range(6):
            try:
                response = self.session.get("https://api.github.com" + path, timeout=60, allow_redirects=False)
            except requests.exceptions.SSLError:
                raise
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 5:
                    raise
                time.sleep(2 ** attempt)
                continue
            retry = response.status_code in (429, 500, 502, 503, 504) or (
                response.status_code == 403 and
                (response.headers.get("X-RateLimit-Remaining") == "0" or response.headers.get("Retry-After")))
            if retry:
                if attempt == 5:
                    response.raise_for_status()
                delay = max(2 ** attempt, float(response.headers.get("Retry-After", "0")))
                if response.headers.get("X-RateLimit-Remaining") == "0":
                    delay = max(delay, float(response.headers["X-RateLimit-Reset"]) - time.time() + 2)
                time.sleep(max(1, delay))
                continue
            if response.status_code in (404, 410):
                raise Incomplete("comparison_history_unavailable")
            if response.status_code == 409 and response.json().get("message") == "Git Repository is empty.":
                raise Incomplete("comparison_repository_empty")
            if response.status_code == 422:
                reference = re.fullmatch(
                    r"/repos/[\w.-]+/[\w.-]+/(?:commits/([a-f0-9]{40})|"
                    r"compare/([a-f0-9]{40})\.\.\.([a-f0-9]{40}))", path)
                if reference and response.json().get("message") in {
                        "No commit found for SHA: " + sha for sha in reference.groups() if sha}:
                    raise Incomplete("comparison_commit_unavailable")
            response.raise_for_status()
            if response.status_code != 200:
                raise Incomplete("comparison_repository_redirect")
            return response.json()
        raise RuntimeError("GitHub request exhausted.")


def prove(info, github):
    repo, head, merge = info["repository"], info["revision"], info["provenance"]["merge_sha"]
    if (not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or
            any(not re.fullmatch(r"[a-f0-9]{40}", sha) for sha in (head, merge))):
        raise ValueError("Comparison requires pinned commit SHAs.")
    merged = github.get(f"/repos/{repo}/commits/{merge}")
    if merged["sha"] != merge or not merged["parents"]:
        raise Incomplete("merge_parent_unavailable")
    base = merged["parents"][0]["sha"]
    if not re.fullmatch(r"[a-f0-9]{40}", base):
        raise ValueError("Merge parent is not a pinned commit.")
    comparison = github.get(f"/repos/{repo}/compare/{base}...{head}")
    before = comparison["merge_base_commit"]["sha"]
    if not re.fullmatch(r"[a-f0-9]{40}", before) or before == head:
        raise Incomplete("degenerate_pr_comparison")
    if changed_files(comparison.get("files", []), api=True) != changed_files(info["files"]):
        raise Incomplete("comparison_diff_does_not_match_saved_pr")
    return {"repository": repo, "url": info["url"], "before": before, "after": head,
            "merge_sha": merge, "merge_first_parent": base, "comparison_sha256": digest(comparison),
            "files": supported_files(info["files"]), "all_files": changed_files(info["files"])}


def prepare(output, selection, github):
    immutable(output / "cohort.json", selection)
    if (output / "prepared.json").exists():
        return validate_prepared(output, selection)
    for key, item in selection["pairs"].items():
        destination = output / "pairs" / key / "proof.json"
        if destination.exists():
            prior = read(destination)
            validate_proof(prior, item)
            continue
        try:
            result = {"status": "ready", **prove(item["value"], github)}
        except Incomplete as error:
            result = {"status": "pending", "reason": str(error), "url": item["value"]["url"]}
        value = {**result, "metadata_sha256": item["metadata_sha256"],
                 "observed_at": datetime.now(timezone.utc).isoformat()}
        immutable(destination, {**value, "proof_sha256": digest(value)})
        print(f"Prepared {item['value']['url']}: {result['status']}", flush=True)
    immutable(output / "prepared.json", {
        "cohort_sha256": digest(selection),
        "proofs": {key: sha(output / "pairs" / key / "proof.json") for key in selection["pairs"]}})
    return validate_prepared(output, selection)


def validate_proof(value, item):
    payload = {key: item for key, item in value.items() if key != "proof_sha256"}
    if (value["proof_sha256"] != digest(payload) or
            value["metadata_sha256"] != item["metadata_sha256"] or value["url"] != item["value"]["url"]):
        raise ValueError("Prepared comparison proof changed.")
    if value["status"] == "ready":
        info = item["value"]
        if (value["repository"] != info["repository"] or value["after"] != info["revision"] or
                value["merge_sha"] != info["provenance"]["merge_sha"] or
                value["all_files"] != changed_files(info["files"]) or
                value["files"] != supported_files(info["files"])):
            raise ValueError("Prepared comparison differs from frozen metadata.")
    elif value["status"] != "pending" or not value.get("reason"):
        raise ValueError("Invalid proof status.")


def validate_prepared(output, selection):
    seal = read(output / "prepared.json")
    if (seal["cohort_sha256"] != digest(selection) or
            set(seal["proofs"]) != set(selection["pairs"]) or
            selection["source_sha256"] != source_hash()):
        raise ValueError("Prepared cohort or controller changed; use a new output.")
    for key, item in selection["pairs"].items():
        path = output / "pairs" / key / "proof.json"
        if sha(path) != seal["proofs"][key]:
            raise ValueError("Sealed comparison proof changed.")
        validate_proof(read(path), item)
    return seal

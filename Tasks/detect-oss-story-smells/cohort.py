"""Import the exact completed-story subset without modifying its frozen parent."""

import csv
from pathlib import Path
import re

from tools import digest, immutable, read, sha, task_hash


EXPECTED = {"Apache": 78, "IntelDAOS": 39, "MongoDB": 78, "RedHat": 665}
APPROVED = {
    "study": "0be46196b9abfaf1f7e00ff1b5a6f85ae71a3d7d32eea838a554fffad11eadf3",
    "inventory": "438225297446b88fab1722996a079a1eaf3cc4eb9fcfd0963d4e4153e7793cb7",
    "stories": "a4073533eb82f00e73f94a96f9b00884519e9304a080764b94f29fd5ad58d877",
}
EXTENSIONS = {".java": "java", ".py": "python", ".cs": "csharp"}
BENIGN = {"pr_not_merged", "commit_not_on_default_history", "no_supported_post_change_files"}


def verify_inputs(study, analysis, common):
    common.verify_study(study)
    summary = read(analysis / "summary.json")
    binding = summary["binding"]
    if (binding["study_sha256"] != APPROVED["study"] or
            summary["inventory_sha256"] != APPROVED["inventory"] or
            summary["export_sha256"]["stories.csv"] != APPROVED["stories"]):
        raise ValueError("Not the approved completed-story analysis.")
    if (sha(study / "study.json") != binding["study_sha256"] or
            common.source_hash() != binding["runtime_sha256"] or
            sha(analysis / "inventory.json") != summary["inventory_sha256"]):
        raise ValueError("Completed-story analysis no longer matches its frozen parent.")
    for source in EXPECTED:
        if (sha(study / "splits" / (source + ".json")) != binding["splits"][source] or
                sha(study / "raw" / source / "manifest.json") != binding["raw_manifests"][source]):
            raise ValueError("Frozen split or raw manifest changed.")
    for name, expected in summary["export_sha256"].items():
        if sha(analysis / name) != expected:
            raise ValueError("Completed-story export changed.")
    inventory = read(analysis / "inventory.json")
    if inventory["binding"] != binding:
        raise ValueError("Analysis and inventory bindings disagree.")
    return summary, inventory


def references(story, study, analysis, evidence):
    key = story["row_id"].split(":", 1)[1]
    path = study / "raw" / story["source"] / (key + ".json")
    if sha(path) != story["raw_sha256"]:
        raise ValueError("Frozen Jira story changed.")
    urls = evidence.links(read(path))
    if [u for u in urls if evidence.LINK.fullmatch(u)] != story["links"]:
        raise ValueError("Recognized story links differ from analysis.")
    revisions, reasons, decisions = {}, [], {}
    verified_supported_pr = False
    for url in urls:
        if not evidence.LINK.fullmatch(url):
            reasons.append("unsupported_delivery_reference")
            continue
        packet = read(analysis / "decisions" / (digest(url) + ".json"))
        item = packet["decision"]
        if packet["url"] != url or digest(item) != packet["decision_sha256"]:
            raise ValueError("Metadata decision identity or checksum changed.")
        decisions[url] = packet["decision_sha256"]
        if item["status"] == "excluded":
            reasons.append(item["reason"])
            continue
        if item["status"] != "resolved" or item["value"]["url"] != url:
            raise ValueError("Unexpected delivery decision.")
        info = item["value"]
        if (not re.fullmatch(r"[\w.-]+/[\w.-]+", info["repository"]) or
                not re.fullmatch(r"[a-fA-F0-9]{40}", info["revision"])):
            raise ValueError("Noncanonical repository/revision.")
        files = {}
        for f in info["files"]:
            name = f["path"]
            p = Path(name)
            if p.is_absolute() or ".." in p.parts or "\\" in name:
                raise ValueError("Unsafe changed-file path.")
            language = EXTENSIONS.get(p.suffix.lower())
            if f["status"] != "removed" and language:
                files[name] = language
        if not files:
            reasons.append("no_supported_post_change_files")
            continue
        verified_supported_pr |= "/pull/" in url and bool(info["provenance"].get("merged_at"))
        identity = (info["repository"], info["revision"])
        revisions.setdefault(identity, {}).update(files)
    if not verified_supported_pr:
        raise ValueError("Selected story no longer has a verified supported merged PR.")
    return {"decisions": decisions, "reasons": sorted(set(reasons)),
            "revisions": [{"repository": repo, "revision": revision, "files": files}
                          for (repo, revision), files in sorted(revisions.items())]}


def initialize(study, analysis, output, common, evidence):
    summary, inventory = verify_inputs(study, analysis, common)
    with (analysis / "stories.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len({r["row_id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate analysis rows.")
    selected = {r["row_id"] for r in rows if r["has_supported_merged_pr"] == "True"}
    stories = [s for s in inventory["stories"] if s["row_id"] in selected]
    if (len(stories) != len(selected) or len(selected) != sum(EXPECTED.values()) or
            {source: sum(s["source"] == source for s in stories) for source in EXPECTED} != EXPECTED):
        raise ValueError("Selection differs from the approved 860-story cohort.")
    splits = {s: read(study / "splits" / (s + ".json")) for s in EXPECTED}
    for story in stories:
        if (story["partition"] != splits[story["source"]]["assignment"][story["row_id"]] or
                story["status"] not in ("closed", "resolved", "done")):
            raise ValueError("Original partition or completion proxy changed.")
        story["evidence"] = references(story, study, analysis, evidence)
    value = {"schema": "oss-story-smells-v1", "task_sha256": task_hash(),
             "summary_sha256": sha(analysis / "summary.json"), "parent": summary["binding"],
             "expected_counts": EXPECTED, "stories": stories}
    immutable(output / "cohort.json", value)
    return value


def validate_cohort(study, analysis, output, common, evidence):
    before = read(output / "cohort.json")
    if before != initialize(study, analysis, output, common, evidence):
        raise ValueError("Cohort changed.")
    return before

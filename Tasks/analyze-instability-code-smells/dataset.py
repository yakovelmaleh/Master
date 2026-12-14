"""Read-only joins against frozen evidence; a new finish-ordered split."""

from collections import Counter
from datetime import datetime, timezone
import importlib
from pathlib import Path
import sys

import pandas as pd

from common import (
    CUSTOM_RUN, K_COLUMNS, LABEL_SHA, PARTITIONS, TARGETS, digest, read, sha,
    source_identity, write,
)

DONE = {"closed", "resolved", "done"}


def instant(value, frozen_utc=False):
    if not isinstance(value, str):
        raise ValueError("Missing timestamp.")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        if not frozen_utc:
            raise ValueError("Timestamp must include a timezone.")
        # The frozen preprocessor explicitly serializes UTC after tz_convert(None).
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def completion(record):
    """Use final saved history; reject a contradictory snapshot when present."""
    events = []
    for history in record.get("changelog", []):
        for item in history.get("items", []):
            if item.get("field") == "status":
                events.append((instant(history["created"]), str(item.get("toString") or "").strip().lower()))
    if not events:
        raise ValueError("missing_status_history")
    last = max(at for at, _ in events)
    statuses = {status for at, status in events if at == last}
    snapshot = record["issue"]["fields"].get("status") or {}
    current = str(snapshot.get("name") or "").strip().lower()
    if len(statuses) != 1 or (current and current not in statuses):
        raise ValueError("conflicting_final_status")
    final = next(iter(statuses))
    if final not in DONE:
        raise ValueError("not_completed")
    if last > instant(record["collected_at"]):
        raise ValueError("completion_after_observation")
    return last


def chronological_assignment(rows):
    ordered = sorted(rows, key=lambda row: (instant(row["finish_at"]), row["row_id"]))
    if len(ordered) < 30:
        raise ValueError("Fewer than30 eligible stories; cannot freeze this experiment.")
    boundaries = [i for i in range(1, len(ordered))
                  if ordered[i]["finish_at"] != ordered[i - 1]["finish_at"]]
    if len(boundaries) < 2:
        raise ValueError("Fewer than three distinct finish-time groups.")
    # Pick the pair closest to the requested global proportions, not class counts.
    first, second = min(
        ((a, b) for a in boundaries for b in boundaries if a < b),
        key=lambda pair: (abs(pair[0] - .6 * len(rows)) + abs(pair[1] - .8 * len(rows)), pair),
    )
    return {row["row_id"]: ("train" if i < first else "validation" if i < second else "test")
            for i, row in enumerate(ordered)}


def evidence_components(rows):
    parents = {row["row_id"]: row["row_id"] for row in rows}

    def find(key):
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    owners = {}
    for row in rows:
        for token in row["evidence_keys"]:
            if token in owners:
                a, b = find(row["row_id"]), find(owners[token])
                parents[max(a, b)] = min(a, b)
            else:
                owners[token] = row["row_id"]
    return {key: find(key) for key in parents}


def purged_rows(rows):
    rank = {name: i for i, name in enumerate(PARTITIONS)}
    latest = {}
    for row in rows:
        group = row["evidence_group"]
        latest[group] = max(latest.get(group, 0), rank[row["partition"]])
    return {row["row_id"] for row in rows
            if rank[row["partition"]] < latest[row["evidence_group"]]}


def parent_modules(parent):
    folder = str(parent / "Tasks/jira-url-to-instability-model")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    return (importlib.import_module("jira_pipeline.preprocessing"),
            importlib.import_module("unstable_model.data"))


def prepare(study, labels_root, proofs_root, parent, output, config):
    for protected in (study, labels_root, proofs_root, parent):
        if output == protected or output in protected.parents or protected in output.parents:
            raise ValueError("Output must be separate from input/source paths.")
    if (output / "prepared.json").exists():
        raise FileExistsError("Already prepared; existing outputs are immutable.")
    progress, run = read(labels_root / "progress.json"), read(labels_root / "run.json")
    if (sha(labels_root / "story_labels.csv") != LABEL_SHA or digest(run) != CUSTOM_RUN
            or progress["labels_sha256"] != LABEL_SHA or not progress["scan_complete"]):
        raise ValueError("Expected the verified full custom-smell experiment.")
    cohort = read(labels_root / "cohort.json")
    if digest(cohort) != run["cohort_sha256"] or sha(proofs_root / "prepared.json") != run["preparation_sha256"]:
        raise ValueError("Frozen cohort/preparation identity mismatch.")
    labels = pd.read_csv(labels_root / "story_labels.csv", keep_default_na=False).set_index("row_id")
    if len(labels) != 860 or not labels.index.is_unique or set(labels.index) != {s["row_id"] for s in cohort["stories"]}:
        raise ValueError("Unexpected/duplicate story population.")
    preprocessing, feature_data = parent_modules(parent)
    feature_columns = (feature_data.IDENTIFIER_COLUMNS + feature_data.TEXT_COLUMNS
                       + feature_data.CATEGORICAL_COLUMNS + feature_data.NUMERIC_COLUMNS)
    features, maps, raw_manifests = {}, {}, {}
    input_hashes = {str(labels_root / name): sha(labels_root / name)
                    for name in ("story_labels.csv", "run.json", "cohort.json", "progress.json")}
    for source in sorted({s["source"] for s in cohort["stories"]}):
        split_path = study / "splits" / f"{source}.json"
        split = read(split_path)
        path = study / "features" / source / "features.csv"
        raw_manifest_path = study / "raw" / source / "manifest.json"
        if sha(path) != split["feature_sha256"] or sha(raw_manifest_path) != split["raw_manifest_sha256"]:
            raise ValueError("Frozen feature/raw manifest changed.")
        frame = pd.read_csv(path, keep_default_na=False).set_index("row_id")
        if not frame.index.is_unique:
            raise ValueError("Duplicate frozen feature row.")
        features[source] = frame
        raw_manifests[source] = read(raw_manifest_path)
        map_path = study / "raw" / source / "field_map.json"
        if sha(map_path) != raw_manifests[source]["field_map"]:
            raise ValueError("Field map changed.")
        maps[source] = read(map_path)
        for artifact in (split_path, path, raw_manifest_path, map_path):
            input_hashes[str(artifact)] = sha(artifact)
    ledger, eligible = [], []
    for story in cohort["stories"]:
        row_id, source = story["row_id"], story["source"]
        label = labels.loc[row_id]
        if label["partition"] != story["partition"] or label["source"] != source:
            raise ValueError("Label identity differs from original cohort.")
        entry = {"row_id": row_id, "source": source, "original_partition": story["partition"]}
        if label["status"] != "complete":
            if any(label[target] != "" for target in TARGETS):
                raise ValueError("Incomplete smell labels must remain blank.")
            ledger.append({**entry, "eligible": False, "reason": "incomplete_smell_analysis"})
            continue
        if any(str(label[target]) not in ("0", "1") for target in TARGETS):
            raise ValueError("Nonbinary complete label.")
        key = row_id.split(":", 1)[1]
        path = study / "raw" / source / f"{key}.json"
        checksum = sha(path)
        if checksum != story["raw_sha256"] or checksum != raw_manifests[source]["records"][key]:
            raise ValueError("Raw record differs from frozen smell cohort.")
        input_hashes[str(path)] = checksum
        record = read(path)
        if not record.get("collection_complete") or record["issue"]["key"] != key:
            raise ValueError("Incomplete/wrong raw record.")
        feature = features[source].loc[row_id]
        try:
            finished = completion(record)
            sprint = instant(feature["time_add_to_sprint"], frozen_utc=True)
            if finished < sprint:
                raise ValueError("completion_before_sprint_entry")
        except (ValueError, KeyError) as error:
            ledger.append({**entry, "eligible": False, "reason": str(error)})
            continue
        observed = instant(record["collected_at"])
        if observed < sprint:
            raise ValueError("Snapshot collected before feature time.")
        reconstructed, reason = preprocessing.preprocess_record(record, maps[source])
        values = {k: (int(reconstructed[k]) if reconstructed is not None else None) for k in K_COLUMNS}
        if reconstructed is not None and any(values[a] < values[b] for a, b in zip(K_COLUMNS, K_COLUMNS[1:])):
            raise ValueError("K labels are not nested.")
        tokens, available_times = [], []
        for pair in story["pairs"]:
            proof_path = proofs_root / "pairs" / pair / "proof.json"
            proof = read(proof_path)
            input_hashes[str(proof_path)] = sha(proof_path)
            if proof["status"] != "ready":
                raise ValueError("Complete story has a pending proof.")
            repository = proof["repository"].lower()
            tokens.extend(["pr:" + proof["url"].lower(),
                           *["commit:" + repository + ":" + proof[side] for side in ("before", "after")]])
            available_times.append(instant(proof["observed_at"]))
        result = {**entry, **{c: feature[c] for c in feature_columns},
                  **{target: int(label[target]) for target in TARGETS}, **values,
                  "time_add_to_sprint": sprint.isoformat(),
                  "finish_at": finished.isoformat(), "k_observed_at": observed.isoformat(),
                  "smell_observed_at": max(available_times).isoformat(),
                  "k_reason": "" if reconstructed is not None else reason,
                  "evidence_keys": sorted(set(tokens))}
        eligible.append(result)
        ledger.append({**entry, "eligible": True, "reason": "", "finish_at": result["finish_at"]})
    output.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(ledger).to_csv(output / "retention.csv", index=False)
    write(output / "eligibility_audit.json", {
        "total": len(labels), "eligible": len(eligible),
        "reasons": dict(Counter(r["reason"] for r in ledger if not r["eligible"])),
        "finish_definition": "Final completed transition in saved history; snapshot status checked when collected.",
    })
    assignment = chronological_assignment(eligible)
    components = evidence_components(eligible)
    for row in eligible:
        row["partition"] = assignment[row["row_id"]]
        row["evidence_group"] = components[row["row_id"]]
    purged = purged_rows(eligible)
    for row in eligible:
        row["purged_shared_evidence"] = row["row_id"] in purged
    earliest_k = min(instant(r["k_observed_at"]) for r in eligible)
    latest_entry = max(instant(r["time_add_to_sprint"]) for r in eligible)
    audit = {
        "total": len(labels), "eligible": len(eligible), "excluded": len(labels) - len(eligible),
        "exclusion_reasons": dict(Counter(r["reason"] for r in ledger if not r["eligible"])),
        "partitions": dict(Counter(assignment.values())),
        "sources": dict(Counter(r["source"] for r in eligible)),
        "shared_evidence_purged": len(purged),
        "missing_k": sum(r[K_COLUMNS[0]] is None for r in eligible),
        "earliest_k_observation": earliest_k.isoformat(), "latest_sprint_entry": latest_entry.isoformat(),
        "any_k_outcome_available_before_any_prediction": earliest_k < latest_entry,
        "interpretation": "Pooled finish-ordered retrospective evaluation; prospective validity requires separate availability gates.",
    }
    frame = pd.DataFrame(sorted(eligible, key=lambda r: (r["finish_at"], r["row_id"])))
    frame.drop(columns=["evidence_keys"]).to_csv(output / "dataset.csv", index=False)
    write(output / "evidence_groups.json", {r["row_id"]: r["evidence_keys"] for r in eligible})
    write(output / "protocol.json", config)
    write(output / "audit.json", audit)
    parent_files = sorted((parent / "Tasks/jira-url-to-instability-model").glob("*/*.py"))
    write(output / "prepared.json", {
        "version": "pooled-finish-instability-smells-v1", "implementation": source_identity(),
        "parent_repo": str(parent), "parent_sources": {str(p.relative_to(parent)): sha(p) for p in parent_files},
        "inputs": input_hashes, "custom_run_sha256": CUSTOM_RUN, "config_sha256": digest(config),
        "artifacts": {name: sha(output / name) for name in
                      ("dataset.csv", "retention.csv", "audit.json", "eligibility_audit.json",
                       "protocol.json", "evidence_groups.json")},
    })
    return audit

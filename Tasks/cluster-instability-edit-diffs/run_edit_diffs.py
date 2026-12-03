#!/usr/bin/env python3
"""Prepare directional edits, encode them once, then fit each K-positive subset."""

import argparse
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import sys

from diff_contracts import (
    COUNTS, FIELDS, HF, LEVELS, PROJECTS, REPO, SCHEMA, SCOPE, TASK, code_hash,
    digest, exclusive_lock, external_path, file_hash, read_json, run_contract,
    slug, verify_inputs, write_json,
)
from edit_diff import story_diff
import run_clustering as original
from run_comparison import quality
from evidence import population as frozen_population
from support import inside, label_column, np, pd


def jsonl_write(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=True, allow_nan=False) + "\n")


def load_prepared(root, run):
    stage_status(root, "prepare", run)
    with (root / "stories.jsonl").open(encoding="utf-8") as stream:
        records = [json.loads(line) for line in stream]
    if len({r["row_id"] for r in records}) != len(records):
        raise ValueError("Duplicate prepared story identities.")
    return records


def stage_status(root, stage, run):
    state = read_json(root / f"{stage}_status.json")
    if state["status"] != "succeeded" or state["run_sha256"] != digest(run):
        raise ValueError(f"Successful matching {stage} stage is required.")
    for relative, expected in state["outputs_sha256"].items():
        if file_hash(inside(root, relative)) != expected:
            raise ValueError(f"Stage artifact changed: {relative}")
    return state


def prepare(root, run):
    reference = read_json(HF / "reference_contract.json")["projects"]
    records, coverage = [], []
    for project in PROJECTS:
        canonical, _ = frozen_population(project, reference[project])
        raw = pd.read_csv(REPO / run["datasets"][project]["path"], low_memory=False)
        required = [*FIELDS, *[f"original_{f}_sprint" for f in FIELDS]]
        if not set(required).issubset(raw.columns):
            raise ValueError(f"{project}: before/after fields are missing; no fallback.")
        indexed = raw.assign(issue_key=raw.issue_key.astype(str)).set_index("issue_key")
        selected = canonical[canonical[label_column(5)].eq(1)]
        current = []
        for _, story in selected.iterrows():
            source = indexed.loc[str(story.issue_key)]
            fields = {}
            for name in FIELDS:
                old, new = source[f"original_{name}_sprint"], source[name]
                old_missing, new_missing = bool(pd.isna(old)), bool(pd.isna(new))
                before, after = "" if old_missing else str(old), "" if new_missing else str(new)
                if before != story[f"original_{name}_sprint"]:
                    raise ValueError("Before text differs from the frozen canonical story.")
                fields[name] = {"before": before, "after": after,
                                "before_missing": old_missing, "after_missing": new_missing}
            diff = story_diff(fields)
            row = {
                "row_id": str(story.row_id), "issue_key": str(story.issue_key),
                "project": project, "split": str(story.split),
                **{label_column(k): int(story[label_column(k)]) for k in LEVELS}, **diff,
            }
            current.append(row)
        for k in LEVELS:
            subset = [r for r in current if r[label_column(k)] == 1]
            coverage.append({
                "project": project, "K": k, "selected_rows": len(subset),
                "clusterable_rows": sum(r["diff_status"] == "available" for r in subset),
                "no_observable_diff_rows": sum(r["diff_status"] != "available" for r in subset),
                "missing_fields": {f: {
                    side: sum(r["fields"][f][side + "_missing"] for r in subset)
                    for side in ("before", "after")} for f in FIELDS},
            })
        records.extend(current)
        print(f"{project}: prepared {len(current)} K5-positive before/after pairs", flush=True)
    jsonl_write(root / "stories.jsonl", records)
    write_json(root / "coverage.json", {
        "scope": SCOPE, "unique_stories": len(records), "cells": coverage,
        "versions": "Stored sprint-entry fields -> latest text in the frozen export, not live Jira.",
        "histories_verified": False, "diff_token_counts_are_not_label_counts": True,
    })
    return {"status": "succeeded", "unique_stories": len(records)}, ["stories.jsonl", "coverage.json"]


def available_frame(records, project):
    columns = ["row_id", "issue_key", "project", "split", "model_text",
               "diff_status", "added_tokens", "removed_tokens"] + [label_column(k) for k in LEVELS]
    return pd.DataFrame(
        [r for r in records if r["project"] == project and r["diff_status"] == "available"],
        columns=columns,
    )


def embed(root, run, cache, encoder_factory=original.FrozenEncoder):
    records = load_prepared(root, run)
    config = run["configuration"]["encoder"]
    groups = {p: available_frame(records, p) for p in PROJECTS}
    pending = []
    for project, group in groups.items():
        if not len(group):
            continue
        if (root / "embeddings" / project / "manifest.json").exists():
            original.embedding_record(root, project, group, run, config)
        else:
            pending.append(project)
    provenance_path = root / "encoder.json"
    if pending:
        encoder = encoder_factory(cache, config)
        try:
            provenance = {**encoder.provenance, "input_representation": SCHEMA,
                          "diff_policy": run["configuration"]["diff"]}
            if provenance_path.exists() and read_json(provenance_path) != provenance:
                raise ValueError("Encoder environment changed; do not mix embeddings.")
            write_json(provenance_path, provenance)
            for project in pending:
                group = groups[project]
                print(f"Encoding edit diffs: {project}, {len(group)} stories", flush=True)
                vectors, counts = encoder.encode(group.model_text.tolist())
                vectors = original.normalized(vectors, len(group), config)
                if len(counts) != len(group):
                    raise ValueError("Missing tokenizer coverage.")
                directory = root / "embeddings" / project
                original.save_array(directory / "vectors.npy", vectors)
                rows = group[["row_id", "issue_key", "project", "split"]].copy()
                rows["tokens"] = counts
                rows["truncated"] = rows.tokens > config["max_length"]
                rows.to_csv(directory / "rows.csv", index=False)
                write_json(directory / "manifest.json", {
                    "status": "succeeded", "run_sha256": digest(run),
                    "project": project, "row_contract": original.row_contract(group),
                    "encoder_sha256": file_hash(provenance_path), "shape": list(vectors.shape),
                    "files": {name: file_hash(directory / name) for name in ("vectors.npy", "rows.csv")},
                })
                original.embedding_record(root, project, group, run, config)
        finally:
            encoder.close()
    files, projects = [], {}
    for project, group in groups.items():
        projects[project] = len(group)
        if len(group):
            _, _, manifest = original.embedding_record(root, project, group, run, config)
            if manifest["encoder_sha256"] != file_hash(provenance_path):
                raise ValueError("Mixed encoder provenance.")
            files += [f"embeddings/{project}/{name}" for name in ("manifest.json", "rows.csv", "vectors.npy")]
    if files:
        files.append("encoder.json")
    return {"status": "succeeded", "embedded_rows": sum(projects.values()),
            "project_rows": projects}, files


def representative_html(rep):
    esc = lambda value: html.escape(str(value), quote=True)
    parts = [f'<h3>{esc(rep["cluster"])} / {esc(rep["row_id"])}</h3>'
             f'<pre>{esc(rep["model_text"])}</pre>']
    for field, values in rep["fields"].items():
        parts.append(f'<details><summary>{esc(field)}: before / after '
                     f'(missing flags: {values["before_missing"]} / {values["after_missing"]})</summary>'
                     f'<h4>Sprint entry</h4><pre>{esc(values["before"])}</pre>'
                     f'<h4>Latest export</h4><pre>{esc(values["after"])}</pre></details>')
    return parts


def render_report(cells, representatives):
    esc = lambda value: html.escape(str(value), quote=True)
    parts = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>Clustering edits to unstable user stories</title>',
        '<style>body{font:16px system-ui;max-width:1200px;margin:2em auto;padding:0 1em}'
        'table{border-collapse:collapse;width:100%;margin:1em 0}th,td{border:1px solid #ccc;padding:.5em}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere}.note{background:#fff3cd;padding:1em}'
        '.bar{display:inline-block;width:180px;background:#e5eaf0}.fill{display:block;height:15px;background:#147dad}</style>',
        '<h1>What kinds of edits occur in unstable stories?</h1>',
        '<p class="note">Each project and each K-positive subset is fitted separately. '
        'Vectors represent field-tagged added/removed text from stored sprint-entry to latest exported versions, '
        'not original-story text and not a numeric subtraction of embeddings. '
        'All original splits are pooled; this describes observed outcomes, not predictive performance.</p>',
        '<p>K=5/10/15/20 selects recorded instability labels; 4/8/16 is the requested cluster count. '
        'The same story may participate in multiple K analyses. IDs are local to project, K AND count. '
        'Every selected story is positive at its selected K by construction.</p>',
        '<p>CSV missing fields are rendered empty with explicit flags, not proven historical deletions. '
        'Edit histories and exact sprint-end timing remain unverified. Whitespace-only edits are ignored. '
        'Empty token diffs stay in assignments but are not embedded or clustered. Token counts are not the '
        'original label counters. ModernBERT input is truncated at 512 tokens; coverage is recorded.</p>',
        '<p>All clusterable stories enter each fit. Cosine silhouette uses a fixed sample of at most 500; '
        'seed agreement uses one alternate seed. No automatic optimum or semantic cluster names are claimed.</p>',
    ]
    for cell in cells:
        project, k, count = cell["project"], cell["K"], cell["requested_clusters"]
        parts.append(f'<h2>{esc(project)} | K={k} | {count} requested clusters</h2>'
                     f'<p>Selected: {cell["selected_rows"]}; clustered: {cell["clustered_rows"]}; '
                     f'not clustered: {cell["selected_rows"] - cell["clustered_rows"]}.</p>')
        if cell["status"] != "succeeded":
            parts.append(f'<p>{esc(cell["status"])}: {esc(cell["reason"])}</p>')
            continue
        q = cell["quality"]
        parts.append(f'<p>Populated clusters: {q["populated_clusters"]}; effective centers: {q["effective_centers"]}; '
                     f'seed ARI: {q["alternate_seed_adjusted_rand"]:.3f}; sample cosine silhouette: '
                     f'{esc(q["sample_cosine_silhouette"])}; iteration limit reached: {q["iteration_limit_reached"]}; '
                     f'truncated diff inputs: {cell["truncated_rows"]}.</p>')
        parts.append('<table><tr><th>Cluster</th><th>Stories</th><th>Share of clustered subset</th>'
                     '<th>Mean added / removed tokens</th></tr>')
        for profile in cell["clusters"]:
            fraction = profile["rows"] / cell["clustered_rows"]
            parts.append(f'<tr><td>{esc(profile["cluster"])}</td><td>{profile["rows"]}</td>'
                         f'<td><span class="bar"><span class="fill" style="width:{fraction * 100:.6f}%">'
                         f'</span></span> {fraction:.1%}</td>'
                         f'<td>{profile["mean_added_tokens"]:.1f} / {profile["mean_removed_tokens"]:.1f}</td></tr>')
        parts.append('</table><details><summary>Representative diffs and paired versions</summary>')
        for rep in representatives:
            if (rep["project"], rep["K"], rep["requested_clusters"]) != (project, k, count):
                continue
            parts.extend(representative_html(rep))
        parts.append('</details>')
    return "\n".join(parts + ["</html>"])


def cluster(root, run):
    records = load_prepared(root, run)
    stage_status(root, "embed", run)
    config = run["configuration"]["encoder"]
    cells, all_assignments, representatives = [], [], []
    keyed = {r["row_id"]: r for r in records}
    for project in PROJECTS:
        available = available_frame(records, project)
        if len(available):
            vectors, coverage, _ = original.embedding_record(root, project, available, run, config)
        else:
            vectors = np.empty((0, 1), dtype=np.float32)
            coverage = pd.DataFrame({"tokens": []})
        for k in LEVELS:
            selected = [r for r in records if r["project"] == project and r[label_column(k)] == 1]
            mask = available[label_column(k)].eq(1).to_numpy()
            group, values = available.loc[mask].copy(), vectors[mask]
            for count in COUNTS:
                settings = {**config, "clusters": count}
                cell = {"project": project, "K": k, "requested_clusters": count,
                        "selected_rows": len(selected), "clustered_rows": 0,
                        "no_observable_diff_rows": len(selected) - len(group)}
                assigned_by_id = {}
                if not selected:
                    cell.update(status="not_applicable", reason="No recorded positives at this K.")
                elif len(group) < 2 or len(np.unique(values, axis=0)) < 2:
                    cell.update(status="blocked", reason="Fewer than two distinct clusterable diff vectors.")
                else:
                    print(f"Fitting diffs: {project}, K={k}, {len(group)} rows, {count} clusters", flush=True)
                    assigned, centers, fit, reps = original.fit_all(group, values, settings)
                    fit.update(scope=SCOPE, K=k,
                               method="Spherical k-means on every nonempty edit diff in this project's K-positive subset.")
                    assigned["tokens"] = coverage.loc[mask, "tokens"].to_numpy()
                    assigned["added_tokens"] = group.added_tokens.to_numpy()
                    assigned["removed_tokens"] = group.removed_tokens.to_numpy()
                    assigned_by_id = assigned.set_index("row_id").to_dict("index")
                    directory = root / "clusters" / project / f"K-{k:02d}" / f"count-{count:02d}"
                    original.save_array(directory / "centers.npy", centers)
                    cell.update(
                        status="succeeded", clustered_rows=len(group), fit=fit,
                        quality=quality(group, values, assigned, fit, settings),
                        truncated_rows=int((assigned.tokens > config["max_length"]).sum()),
                        clusters=[{"cluster": label, "rows": len(part),
                                   "mean_added_tokens": float(part.added_tokens.mean()),
                                   "mean_removed_tokens": float(part.removed_tokens.mean())}
                                  for label, part in assigned.groupby("cluster", sort=True)],
                    )
                    for rep in reps:
                        source = keyed[rep["row_id"]]
                        representatives.append({
                            **rep, "project": project, "K": k, "requested_clusters": count,
                            "model_text": source["model_text"], "fields": source["fields"],
                        })
                for record in selected:
                    result = assigned_by_id.get(record["row_id"])
                    all_assignments.append({
                        **{key: record[key] for key in ("row_id", "project", "issue_key", "split",
                                                        *[label_column(v) for v in LEVELS])},
                        "K": k, "requested_clusters": count,
                        "cluster": result["cluster"] if result else "",
                        "assignment_status": ("clustered" if result else
                                              record["diff_status"] if record["diff_status"] != "available"
                                              else "blocked_cell"),
                        "added_tokens": record["added_tokens"], "removed_tokens": record["removed_tokens"],
                    })
                cells.append(cell)
    frame = pd.DataFrame(all_assignments, columns=[
        "row_id", "project", "issue_key", "split", *[label_column(k) for k in LEVELS],
        "K", "requested_clusters", "cluster", "assignment_status", "added_tokens", "removed_tokens",
    ])
    if len(frame) and frame.duplicated(["row_id", "K", "requested_clusters"]).any():
        raise ValueError("Duplicate story membership within a fit.")
    expected = sum(sum(r[label_column(k)] for r in records) for k in LEVELS) * len(COUNTS)
    if len(frame) != expected:
        raise ValueError("Selected stories were lost from assignments.")
    frame.to_csv(root / "assignments.csv", index=False)
    write_json(root / "clusters.json", {"scope": SCOPE, "cells": cells})
    jsonl_write(root / "representatives.jsonl", representatives)
    (root / "report.html").write_text(render_report(cells, representatives), encoding="utf-8")
    files = ["assignments.csv", "clusters.json", "representatives.jsonl", "report.html"]
    files += [str(p.relative_to(root)) for p in sorted((root / "clusters").rglob("centers.npy"))]
    blocked = sum(c["status"] == "blocked" for c in cells)
    return {"status": "blocked" if blocked else "succeeded", "unique_stories": len(records),
            "cells": len(cells), "successful_cells": sum(c["status"] == "succeeded" for c in cells),
            "blocked_cells": blocked}, files


def density(root, run):
    import sklearn
    from density_clustering import fit_density, render_density_report

    records = load_prepared(root, run)
    stage_status(root, "embed", run)
    settings = run["configuration"]["density"]
    encoder = run["configuration"]["encoder"]
    cells, assignments, representatives = [], [], []
    for project in PROJECTS:
        available = available_frame(records, project)
        if len(available):
            vectors, coverage, _ = original.embedding_record(root, project, available, run, encoder)
        else:
            vectors, coverage = np.empty((0, 1)), pd.DataFrame({"tokens": []})
        for k in LEVELS:
            selected = [r for r in records if r["project"] == project and r[label_column(k)] == 1]
            mask = available[label_column(k)].eq(1).to_numpy()
            group, values = available.loc[mask], vectors[mask]
            cell = {
                "project": project, "K": k, "selected_rows": len(selected),
                "empty_diff_rows": len(selected) - len(group), "fitted_rows": 0,
                "clustered_rows": 0, "noise_rows": 0, "blocked_rows": len(group),
                "clusters_found": 0, "clusters": [],
            }
            results = {}
            if not selected:
                cell.update(status="not_applicable", reason="No recorded positives at this K.")
            elif not settings["min_cluster_size"] <= len(group) <= settings["maximum_rows_per_fit"]:
                cell.update(status="blocked", reason="Clusterable population outside declared density-fitting bounds.")
            elif len(np.unique(values, axis=0)) < 2:
                cell.update(status="blocked", reason="Fewer than two distinct clusterable diff vectors.")
            else:
                print(f"Density fitting diffs: {project}, K={k}, {len(group)} stories", flush=True)
                labels, strengths = fit_density(values, settings)
                labels_by_id = dict(zip(group.row_id, labels))
                results = {row_id: {"cluster": f"D{int(label):02d}" if label >= 0 else "",
                                   "assignment_status": "clustered" if label >= 0 else "noise",
                                   "membership_strength": float(strength)}
                           for row_id, label, strength in zip(group.row_id, labels, strengths)}
                counts = {int(label): int((labels == label).sum()) for label in sorted(set(labels)) if label >= 0}
                cell.update(
                    status="succeeded", fitted_rows=len(group), blocked_rows=0,
                    clustered_rows=sum(counts.values()), noise_rows=int((labels == -1).sum()),
                    clusters_found=len(counts),
                    truncated_rows=int((coverage.loc[mask, "tokens"] > encoder["max_length"]).sum()),
                    clusters=[{"cluster": f"D{label:02d}", "rows": size} for label, size in counts.items()],
                )
                for label in counts:
                    members = [r for r in selected if labels_by_id.get(r["row_id"]) == label]
                    members.sort(key=lambda r: (-results[r["row_id"]]["membership_strength"], r["row_id"]))
                    for record in members[:encoder["representatives"]]:
                        representatives.append({
                            "project": project, "K": k, "row_id": record["row_id"],
                            **results[record["row_id"]], "fields": record["fields"],
                            "model_text": record["model_text"],
                        })
            for record in selected:
                assignments.append({
                    **{key: record[key] for key in ("row_id", "project", "issue_key", "split",
                                                    *[label_column(v) for v in LEVELS])},
                    "K": k, **results.get(record["row_id"], {
                        "cluster": "", "membership_strength": None,
                        "assignment_status": record["diff_status"] if record["diff_status"] != "available"
                                             else "blocked_cell",
                    }),
                })
            if sum(cell[key] for key in ("clustered_rows", "noise_rows", "blocked_rows", "empty_diff_rows")) != len(selected):
                raise ValueError("Density population accounting differs.")
            cells.append(cell)
    frame = pd.DataFrame(assignments, columns=[
        "row_id", "project", "issue_key", "split", *[label_column(k) for k in LEVELS],
        "K", "cluster", "membership_strength", "assignment_status",
    ])
    expected = sum(sum(r[label_column(k)] for r in records) for k in LEVELS)
    if len(frame) != expected or (len(frame) and frame.duplicated(["row_id", "K"]).any()):
        raise ValueError("Density assignments omit or duplicate selected stories.")
    frame.to_csv(root / "density_assignments.csv", index=False)
    write_json(root / "density_clusters.json", {
        "scope": SCOPE, "configuration": settings, "sklearn_version": sklearn.__version__, "cells": cells,
    })
    jsonl_write(root / "density_representatives.jsonl", representatives)
    (root / "density_report.html").write_text(
        render_density_report(cells, representatives, settings, representative_html), encoding="utf-8")
    blocked = sum(c["status"] == "blocked" for c in cells)
    return {"status": "blocked" if blocked else "succeeded", "unique_stories": len(records),
            "cells": len(cells), "successful_cells": sum(c["status"] == "succeeded" for c in cells),
            "blocked_cells": blocked}, [
                "density_assignments.csv", "density_clusters.json",
                "density_representatives.jsonl", "density_report.html",
            ]


def execute(args):
    os.umask(0o077)
    root = external_path(args.output_root) / slug(args.run_id)
    run = run_contract(args.run_id)
    if (getattr(args, "expected_code_sha256", None) is not None
            and args.expected_code_sha256 != run["code_sha256"]):
        raise ValueError("Code changed since submission.")
    if args.stage == "embed":
        if args.cache is None:
            raise ValueError("Embedding requires the existing offline model cache.")
        cache = external_path(args.cache)
        if cache == root or cache in root.parents or root in cache.parents:
            raise ValueError("Cache and result directories must be separate.")
    elif args.cache is not None:
        raise ValueError("Only the embed stage accepts a cache.")
    with exclusive_lock(root.parent / f".{root.name}.lock"):
        verify_inputs(run)
        if args.stage == "prepare":
            root.mkdir(parents=True, exist_ok=False)
            write_json(root / "run.json", run)
        elif read_json(root / "run.json") != run:
            raise ValueError("Existing run differs from current code, configuration or inputs.")
        if args.stage != "prepare":
            stage_status(root, "prepare", run)
        if args.stage in ("cluster", "density"):
            stage_status(root, "embed", run)
        state_path = root / f"{args.stage}_status.json"
        if state_path.exists() and read_json(state_path)["status"] == "succeeded":
            stage_status(root, args.stage, run)
            print(f"{args.stage} already succeeded and was verified; no work rerun.")
            return 0
        if args.stage in ("cluster", "density") and state_path.exists():
            raise ValueError("Clustering output exists; preserve it and use a new run ID.")
        state = {"run_id": args.run_id, "run_sha256": digest(run), "stage": args.stage, "scope": SCOPE}
        write_json(state_path, {**state, "status": "running"})
        try:
            if args.stage == "prepare":
                result, files = prepare(root, run)
            elif args.stage == "embed":
                result, files = embed(root, run, cache)
            elif args.stage == "cluster":
                result, files = cluster(root, run)
            else:
                result, files = density(root, run)
            verify_inputs(run)
            if args.stage != "prepare":
                stage_status(root, "prepare", run)
            if args.stage in ("cluster", "density"):
                stage_status(root, "embed", run)
            write_json(state_path, {
                **state, **result, "outputs_sha256": {name: file_hash(root / name) for name in files},
                "finished_at": datetime.now(timezone.utc).isoformat(),
            })
            print(f"{args.stage}: {result['status']}; {root}", flush=True)
            return 0 if result["status"] == "succeeded" else 2
        except Exception as exc:
            write_json(state_path, {**state, "status": "failed",
                                    "error_type": type(exc).__name__, "reason": str(exc)})
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("prepare", "embed", "cluster", "density"), required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output-root", type=Path, default=Path.home() / "master-hf/edit-diff-clusters")
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--expected-code-sha256")
    args = parser.parse_args()
    try:
        return execute(args)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Edit-diff task failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

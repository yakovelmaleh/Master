#!/usr/bin/env python3
"""Refit bounded cluster counts on verified saved embeddings; never load a model."""

import argparse
from datetime import datetime, timezone
import html
from itertools import combinations
import os
from pathlib import Path
import sys

from comparison_contracts import (
    COUNTS, LEVELS, PROJECTS, SILHOUETTE_ROWS, code_hash, digest, exclusive_lock,
    external_path, file_hash, read_json, scope_for, separate_output, slug,
    source_hash, storage_for, validate_config, write_json,
)
import run_clustering as original
from support import inside, label_column, np, pd, row_hash
from milestone2_embeddings import adjusted_rand, bank_indices
from sklearn.metrics import silhouette_score


def verify_hashes(root, hashes):
    for relative, expected in hashes.items():
        if file_hash(inside(root, relative)) != expected:
            raise ValueError(f"Source artifact changed: {relative}")


def source_inputs(source):
    run = read_json(source / "run.json")
    config = run["configuration"]
    validate_config(config)
    if (run["configuration_sha256"] != digest(config)
            or run["source_sha256"] != source_hash() or config["clusters"] != 8):
        raise ValueError("Source must be the unchanged eight-cluster producer/configuration.")
    embedding = read_json(source / "embedding_status.json")
    clustered = read_json(source / "cluster_status.json")
    for state in (embedding, clustered):
        if state["status"] != "succeeded" or state["run_sha256"] != digest(run):
            raise ValueError("Both original stages must have succeeded with the same run contract.")
    diagnostic_source = external_path(run["source_run"])
    inputs = original.inputs_for(diagnostic_source, config)
    if (inputs["input_sha256"] != run["input_sha256"]
            or original.row_contract(inputs["population"]) != run["row_contract"]):
        raise ValueError("Diagnostic population differs from the original embedding run.")
    if (set(embedding["projects"]) != set(PROJECTS)
            or embedding["encoder_sha256"] != file_hash(source / "encoder.json")):
        raise ValueError("Incomplete or changed frozen encoder coverage.")
    snapshot = {name: file_hash(source / name) for name in
                ("run.json", "embedding_status.json", "cluster_status.json", "encoder.json")}
    required = {"assignments.csv", "profiles.json"} | {
        f"clusters/{p}/centers.npy" for p in PROJECTS}
    if not required.issubset(clustered["outputs_sha256"]):
        raise ValueError("Original cluster outputs are incomplete.")
    snapshot.update(clustered["outputs_sha256"])
    for project in PROJECTS:
        name = f"embeddings/{project}/manifest.json"
        if file_hash(source / name) != embedding["projects"][project]:
            raise ValueError("Embedding completion manifest changed.")
        record = read_json(source / name)
        if (record["encoder_sha256"] != embedding["encoder_sha256"]
                or record["run_sha256"] != digest(run)):
            raise ValueError("Mixed embedding provenance.")
        snapshot[name] = embedding["projects"][project]
        for filename in ("vectors.npy", "rows.csv"):
            snapshot[f"embeddings/{project}/{filename}"] = record["files"][filename]
    verify_hashes(source, snapshot)
    baseline = pd.read_csv(source / "assignments.csv", keep_default_na=False)
    population = inputs["population"]
    if baseline.row_id.duplicated().any() or set(baseline.row_id) != set(population.row_id):
        raise ValueError("Baseline assignments do not cover the original population exactly.")
    baseline = baseline.set_index("row_id").loc[population.row_id].reset_index()
    for column in ("project", "split", *[label_column(k) for k in LEVELS]):
        if not np.array_equal(baseline[column].to_numpy(), population[column].to_numpy()):
            raise ValueError(f"Baseline assignment contract differs: {column}")
    return run, inputs, snapshot, baseline, read_json(source / "profiles.json")["fits"]


def select_rows(group, vectors, coverage, population):
    mask = (np.ones(len(group), dtype=bool) if population == "all"
            else group[label_column(5)].to_numpy() == 1)
    return group.loc[mask].copy(), vectors[mask], coverage.loc[mask].copy()


def quality(group, vectors, assignments, fit, config):
    sizes = assignments.cluster.value_counts()
    indices = bank_indices(group.row_id.to_numpy(), SILHOUETTE_ROWS,
                           config["seed"], "cluster-count-silhouette")
    labels = assignments.cluster.to_numpy()[indices]
    distinct = len(set(labels))
    silhouette = None
    reason = None
    if 1 < distinct < len(indices):
        silhouette = float(silhouette_score(vectors[indices], labels, metric="cosine"))
    else:
        reason = "Sample requires at least two groups and fewer groups than rows."
    return {
        "rows": len(group), "requested_clusters": config["clusters"],
        "effective_centers": fit["effective_clusters"], "populated_clusters": len(sizes),
        "smallest_cluster": int(sizes.min()), "largest_cluster": int(sizes.max()),
        "empty_centers": fit["empty_clusters"], "iterations": fit["iterations"],
        "iteration_limit_reached": fit["iterations"] >= config["cluster_iterations"],
        "alternate_seed_adjusted_rand": fit["stability_adjusted_rand"],
        "sample_cosine_silhouette": silhouette, "silhouette_unavailable_reason": reason,
        "silhouette_sample_rows": len(indices),
        "silhouette_sample_row_ids_sha256": row_hash(group.iloc[indices].row_id),
        "silhouette_sample_groups": distinct,
    }


def report(variants, summary, population):
    esc = lambda value: html.escape(str(value), quote=True)
    parts = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>Story cluster-count comparison</title>',
        '<style>body{font:16px system-ui;max-width:1250px;margin:2em auto;padding:0 1em}'
        'table{border-collapse:collapse;width:100%;margin:1em 0}td,th{border:1px solid #ccc;padding:.4em}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere}.bar{display:inline-block;width:180px;'
        'background:#e5eaf0;height:16px;margin-right:.5em}.blue{display:block;background:#147dad;height:100%}'
        '.note{background:#fff3cd;padding:1em}summary{cursor:pointer}</style>',
        '<h1>Similar stories at different clustering resolutions</h1>',
        '<p class="note">Exploratory: all original splits pooled within each project. '
        'No independent evaluation, causal claim, verified edit histories, or automatically selected winner.</p>',
        '<p>' + ("All eligible stories. The existing eight-cluster result is reused, not refitted."
                  if population == "all" else
                  "Only stories with recorded K=5 label = 1. K=5 is therefore 100% by selection. "
                  "These groups are newly fitted on this subset, not filtered old clusters. "
                  "K=10/15/20 describe larger recorded edits, not stable-vs-unstable predictive performance.") + '</p>',
        '<p>Blue: unstable at K; gray: stable at K (possibly smaller edits). Each bar uses its own '
        'cluster denominator. IDs are local to project AND cluster count; C00 need not match across fits.</p>',
        '<h2>Comparison summary</h2><p>Silhouette uses the same deterministic sample of up to 500 stories '
        'per project/population across counts. Higher indicates better text separation on this sample. '
        'Alternate-seed adjusted Rand (ARI) measures membership agreement, not label quality. '
        'One alternate seed is not a full stability study. Neither metric alone establishes an optimum. '
        'Small groups and iteration limits remain visible.</p>',
        '<table><tr><th>Project</th><th>Requested / populated</th><th>Origin</th><th>Rows</th>'
        '<th>Smallest / largest</th><th>Cosine silhouette</th><th>Seed ARI</th><th>Iteration limit hit</th></tr>',
    ]
    for row in summary["comparisons"]:
        q = row["quality"]
        silhouette = ("unavailable" if q["sample_cosine_silhouette"] is None
                      else f'{q["sample_cosine_silhouette"]:.3f}')
        parts.append(f'<tr><td>{esc(row["project"])}</td><td>{row["clusters"]} / {q["populated_clusters"]}</td>'
                     f'<td>{esc(row["origin"])}</td><td>{q["rows"]}</td>'
                     f'<td>{q["smallest_cluster"]} / {q["largest_cluster"]}</td><td>{silhouette}</td>'
                     f'<td>{q["alternate_seed_adjusted_rand"]:.3f}</td>'
                     f'<td>{q["iteration_limit_reached"]}</td></tr>')
    parts.append('</table><p>Cross-count membership ARI is saved in comparison.json. Different resolutions '
                 'need not agree; it is not a quality ranking. All counts retain the same population.</p>')
    for count, variant in sorted(variants.items()):
        parts.append(f'<h2>{count} requested clusters ({esc(variant["origin"])})</h2>')
        for project in PROJECTS:
            profiles = [p for p in variant["profiles"] if p["project"] == project and p["split"] == "all"]
            parts.append(f'<h3>{esc(project)}</h3>')
            for k in LEVELS:
                visible_level = 5 if population == "all" else 10
                parts.append(f'<details{" open" if k == visible_level else ""}><summary>K={k} recorded labels</summary>'
                             '<table><tr><th>Cluster</th><th>Rows</th><th>Unstable / total</th><th>Unstable share</th></tr>')
                for p in profiles:
                    values = p["labels"][str(k)]
                    rate = values["prevalence"]
                    parts.append(f'<tr><td>{esc(p["cluster"])}</td><td>{p["rows"]}</td>'
                                 f'<td>{values["positive"]} / {p["rows"]}</td>'
                                 f'<td><span class="bar"><span class="blue" style="width:{100 * rate:.6f}%">'
                                 f'</span></span>{rate:.1%}</td></tr>')
                parts.append('</table></details>')
            parts.append('<details><summary>Representative stories (closest to centroids)</summary>')
            if variant["origin"] == "saved baseline":
                parts.append('<p>See the unchanged source run report for its representatives.</p>')
            for r in variant["representatives"]:
                if r["project"] == project:
                    parts.append(f'<h4>{esc(r["cluster"])} / {esc(r["row_id"])} ({esc(r["split"])})</h4>'
                                 f'<p>Recorded labels: {esc(r["labels"])}</p><pre>{esc(r["model_text"])}</pre>')
            parts.append('</details>')
    return "\n".join(parts + ["</html>"])


def compute(root, source, source_run, inputs, baseline, baseline_fits, population):
    config = source_run["configuration"]
    counts = COUNTS[population]
    scope = scope_for(population)
    variants = {k: {"origin": "new fit", "assignments": [], "fits": {}, "representatives": []}
                for k in counts}
    if population == "all":
        variants[8] = {"origin": "saved baseline", "assignments": [], "fits": baseline_fits,
                       "representatives": []}
    comparisons, agreements = [], []
    selected_ids, project_rows = [], {}
    for project in PROJECTS:
        full = inputs["population"][inputs["population"].project == project]
        vectors, coverage, _ = original.embedding_record(source, project, full, source_run, config)
        group, vectors, coverage = select_rows(full, vectors, coverage, population)
        if len(group) < 2 or len(np.unique(vectors, axis=0)) < 2:
            raise ValueError(f"{project}: selected population needs at least two distinct vectors.")
        selected_ids.extend(group.row_id)
        project_rows[project] = len(group)
        project_labels = {}
        for count, variant in sorted(variants.items()):
            settings = {**config, "clusters": count}
            if variant["origin"] == "saved baseline":
                assigned = baseline[baseline.project == project].set_index("row_id").loc[group.row_id].reset_index()
                fit = baseline_fits[project]
                if (fit["requested_clusters"] != 8 or fit["fit_rows"] != len(group)
                        or fit["fit_row_ids_sha256"] != row_hash(group.row_id)):
                    raise ValueError("Saved baseline fit population differs.")
            else:
                print(f"{population}: {project}, {len(group)} rows, {count} clusters", flush=True)
                assigned, centers, fit, representatives = original.fit_all(group, vectors, settings)
                fit.update(scope=scope, population_selection=population,
                           method="Spherical k-means on EVERY selected story in this project; all splits pooled. "
                           "Labels select the unstable-only population but are never vector features.")
                variant["fits"][project] = fit
                original.save_array(root / f"clusters-{count:02d}" / "centers" / f"{project}.npy", centers)
                keyed = group.set_index("row_id")
                for rep in representatives:
                    row = keyed.loc[rep["row_id"]]
                    variant["representatives"].append({
                        **rep, "project": project, "split": row.split, "model_text": row.model_text,
                        "labels": {str(k): int(row[label_column(k)]) for k in LEVELS},
                    })
            assigned["tokens"] = coverage.tokens.to_numpy()
            assigned["truncated"] = assigned.tokens > config["max_length"]
            variant["assignments"].append(assigned)
            project_labels[count] = assigned.cluster.to_numpy()
            comparisons.append({"project": project, "clusters": count, "origin": variant["origin"],
                                "quality": quality(group, vectors, assigned, fit, settings)})
        for a, b in combinations(sorted(project_labels), 2):
            agreements.append({"project": project, "clusters_a": a, "clusters_b": b,
                               "adjusted_rand": adjusted_rand(project_labels[a], project_labels[b])})
    for count, variant in variants.items():
        combined = pd.concat(variant.pop("assignments"), ignore_index=True)
        if combined.row_id.duplicated().any() or combined.row_id.tolist() != selected_ids:
            raise ValueError("Assignments must contain every selected story exactly once and in source order.")
        if population == "unstable-k5" and not combined[label_column(5)].eq(1).all():
            raise ValueError("Stable stories entered the unstable-only fit.")
        variant["profiles"] = original.profiles_for(combined)
        if variant["origin"] == "new fit":
            directory = root / f"clusters-{count:02d}"
            combined.to_csv(directory / "assignments.csv", index=False)
            write_json(directory / "profiles.json", {
                "scope": scope, "profiles": variant["profiles"], "fits": variant["fits"]})
            write_json(directory / "representatives.json", {
                "scope": scope, "stories": variant["representatives"]})
    summary = {
        "scope": scope, "population": population, "rows": len(selected_ids),
        "selected_row_ids_sha256": row_hash(selected_ids), "project_rows": project_rows,
        "new_cluster_counts": list(counts), "comparisons": comparisons,
        "cross_count_agreement": agreements, "labels_verified_from_histories": False,
        "selection_policy": "No automatic best count; no choice based on instability separation.",
        "model_evaluation": "Not performed. K=5 has only positives in the unstable-only population.",
        "sampling": "Every selected story used in both fits. Only silhouette uses a fixed hash sample up to 500.",
    }
    write_json(root / "comparison.json", summary)
    (root / "report.html").write_text(report(variants, summary, population), encoding="utf-8")
    return summary


def execute(args):
    os.umask(0o077)
    source, root = separate_output(args.source_run, external_path(args.output_root) / slug(args.run_id))
    with exclusive_lock(root.parent / f".{root.name}.lock"):
        if root.exists():
            raise ValueError("Output already exists; preserve it and use a new run ID.")
        fingerprint = code_hash()
        if (getattr(args, "expected_code_sha256", None) is not None
                and args.expected_code_sha256 != fingerprint):
            raise ValueError("Code changed since submission; submit a reviewed checkout with a new run ID.")
        run, inputs, snapshot, baseline, fits = source_inputs(source)
        diagnostic_source = external_path(run["source_run"])
        separate_output(diagnostic_source, root)
        contract = {
            "schema": "story-cluster-count-comparison-v1", "run_id": args.run_id,
            "population": args.population, "scope": scope_for(args.population),
            "source_run": str(source), "source_run_sha256": digest(run),
            "source_artifacts_sha256": snapshot, "code_sha256": fingerprint,
            "new_cluster_counts": list(COUNTS[args.population]),
            "fit_configuration": run["configuration"], "silhouette_sample_rows": SILHOUETTE_ROWS,
        }
        root.mkdir(parents=True, exist_ok=False)
        write_json(root / "run.json", contract)
        state = {"run_id": args.run_id, "run_sha256": digest(contract), "scope": contract["scope"]}
        write_json(root / "status.json", {**state, "status": "running"})
        try:
            summary = compute(root, source, run, inputs, baseline, fits, args.population)
            original.verify_source(diagnostic_source, inputs)
            verify_hashes(source, snapshot)
            if code_hash() != contract["code_sha256"]:
                raise ValueError("Code changed during execution.")
            outputs = {str(p.relative_to(root)): file_hash(p) for p in sorted(root.rglob("*"))
                       if p.is_file() and p.name != "status.json"}
            write_json(root / "status.json", {
                **state, "status": "succeeded", "rows": summary["rows"],
                "project_rows": summary["project_rows"], "outputs_sha256": outputs,
                "finished_at": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as exc:
            write_json(root / "status.json", {**state, "status": "failed",
                                             "error_type": type(exc).__name__, "reason": str(exc)})
            raise
    print(f"Completed {args.population}: {root}\nReport: {root / 'report.html'}", flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--population", choices=tuple(COUNTS), required=True)
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--expected-code-sha256")
    args = parser.parse_args()
    args.output_root = args.output_root or storage_for(args.population)
    try:
        return execute(args)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Clustering comparison failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

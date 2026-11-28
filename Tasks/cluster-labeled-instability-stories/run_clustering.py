#!/usr/bin/env python3
"""Exploratory per-project clustering fitted on ALL frozen labeled stories."""

import argparse
from datetime import datetime, timezone
import html
import os
from pathlib import Path
import sys
import tempfile

from contracts import (
    TASK, REPO, HF, DIAG, PROJECTS, LEVELS, digest, exclusive_lock,
    external_path, file_hash, model_registry, read_json, separate_output,
    slug, source_hash, validate_config, write_json,
)

sys.path.insert(0, str(DIAG / "scripts"))
from support import align_predictions, label_column, np, pd, row_hash  # noqa: E402
from prepare_review import load_inputs  # noqa: E402
from evidence import verify_population  # noqa: E402
from errors import paired  # noqa: E402
from milestone2_embeddings import cluster_fit, affinities, adjusted_rand  # noqa: E402

SCOPE = "exploratory_all_splits_per_project_not_independent_evaluation"


def inputs_for(source, config):
    inputs = load_inputs(source)
    population = inputs["population"]
    reference = read_json(HF / "reference_contract.json")
    if file_hash(HF / "reference_contract.json") != inputs["run"]["reference_sha256"]:
        raise ValueError("Source population reference changed.")
    if set(population.project) != set(PROJECTS) or not 0 < len(population) <= config["maximum_rows"]:
        raise ValueError("Expected the complete six-project population within the resource bound.")
    if set(population.split) != {"train", "validation", "test"}:
        raise ValueError("All three original splits are required.")
    for project, group in population.groupby("project"):
        verify_population(group, [group[group.split == split] for split in
                                  ("train", "validation", "test")], reference["projects"][project])
    for key in ("minimum_slice_rows", "minimum_slice_positives", "minimum_slice_negatives"):
        if inputs["run"]["configuration"][key] != config[key]:
            raise ValueError("Do not loosen existing support thresholds.")
    if population.model_text.isna().any() or not population.model_text.map(lambda x: isinstance(x, str)).all():
        raise ValueError("Every story must have its exact frozen model_text, including empty strings.")
    inputs["input_sha256"]["reference_contract"] = file_hash(HF / "reference_contract.json")
    return inputs


def verify_source(source, inputs):
    for relative, expected in inputs["input_sha256"].items():
        path = HF / "reference_contract.json" if relative == "reference_contract" else source / relative
        if file_hash(path) != expected:
            raise ValueError(f"Source evidence changed: {relative}")


def row_contract(group):
    return {"rows": len(group), "row_ids_sha256": row_hash(group.row_id),
            "texts_sha256": digest(group.model_text.tolist())}


def save_array(path, array):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".writing-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            np.save(stream, array, allow_pickle=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def normalized(values, rows, config):
    values = np.asarray(values)
    if (values.ndim != 2 or values.shape[0] != rows or values.dtype.kind != "f"
            or not 1 <= values.shape[1] <= config["maximum_embedding_dimensions"]):
        raise ValueError("Incomplete or malformed embedding matrix.")
    values = np.array(values, dtype=np.float32, copy=True)
    norms = np.sqrt(np.einsum("ij,ij->i", values, values, dtype=np.float64))
    if not np.isfinite(values).all() or not np.isfinite(norms).all() or (norms <= 0).any():
        raise ValueError("Nonfinite or zero-norm embeddings.")
    values /= norms[:, None]
    return values


def embedding_record(root, project, group, run, config):
    directory = root / "embeddings" / project
    record = read_json(directory / "manifest.json")
    if (record["row_contract"] != row_contract(group) or record["run_sha256"] != digest(run)
            or record["status"] != "succeeded"):
        raise ValueError("Embedding manifest does not match all current stories/run.")
    for name in ("vectors.npy", "rows.csv"):
        if file_hash(directory / name) != record["files"][name]:
            raise ValueError(f"Embedding artifact changed: {project}/{name}")
    rows = pd.read_csv(directory / "rows.csv", keep_default_na=False)
    if (rows.row_id.tolist() != group.row_id.tolist()
            or rows.split.tolist() != group.split.tolist()
            or len(rows) != len(group)):
        raise ValueError("Embedding row sidecar differs from canonical story order.")
    counts = pd.to_numeric(rows.tokens, errors="raise").to_numpy()
    if not np.isfinite(counts).all() or (counts < 1).any() or not np.equal(counts, np.floor(counts)).all():
        raise ValueError("Invalid tokenizer coverage.")
    vectors = normalized(np.load(directory / "vectors.npy", allow_pickle=False), len(group), config)
    if list(vectors.shape) != record["shape"]:
        raise ValueError("Embedding dimensions differ from manifest.")
    return vectors, rows, record


class FrozenEncoder:
    """Lazy GPU-only inference; the CPU clustering stage never imports torch."""

    def __init__(self, cache, config):
        import torch
        from model_adapters import TextBackend, seed_everything, versions

        if not torch.cuda.is_available():
            raise ValueError("Embedding stage requires one allocated CUDA GPU; no CPU fallback.")
        if torch.cuda.device_count() != 1:
            raise ValueError("Exactly one visible GPU is required.")
        seed_everything(config["seed"])
        self.backend = TextBackend(config["encoder"], cache, config, training=False)
        ready = read_json(cache / "ready/modernbert.json")
        self.provenance = {
            "model": model_registry()["modernbert"], "files": ready["files"],
            "ready_sha256": file_hash(cache / "ready/modernbert.json"),
            "versions": versions(), "gpu": torch.cuda.get_device_name(),
            "policy": "Frozen base weights; local_files_only; no adapters; exact model_text; mean pooling.",
        }
        self.config = config

    def encode(self, texts):
        import torch

        vectors, lengths = [], []
        self.backend.model.eval()
        with torch.inference_mode():
            for index, text in enumerate(texts):
                lengths.append(len(self.backend.tokenizer(text, truncation=False)["input_ids"]))
                vectors.append(self.backend.encode_batch([text]).cpu().numpy())
                if (index + 1) % 500 == 0:
                    print(f"Embedded {index + 1}/{len(texts)} stories", flush=True)
        return np.concatenate(vectors), lengths

    def close(self):
        self.backend.close()


def embed(root, inputs, run, config, cache, encoder_factory=FrozenEncoder):
    population = inputs["population"]
    pending = []
    for project in PROJECTS:
        group = population[population.project == project]
        if (root / "embeddings" / project / "manifest.json").exists():
            embedding_record(root, project, group, run, config)
        else:
            pending.append(project)
    if pending:
        encoder = encoder_factory(cache, config)
        try:
            provenance = root / "encoder.json"
            if provenance.exists() and read_json(provenance) != encoder.provenance:
                raise ValueError("Encoder environment changed; use a new run, not mixed embeddings.")
            write_json(provenance, encoder.provenance)
            for project in pending:
                group = population[population.project == project]
                print(f"Embedding {project}: all {len(group)} stories", flush=True)
                vectors, counts = encoder.encode(group.model_text.tolist())
                values = normalized(vectors, len(group), config)
                if len(counts) != len(group):
                    raise ValueError("Token coverage must include every story.")
                directory = root / "embeddings" / project
                save_array(directory / "vectors.npy", values)
                rows = group[["row_id", "project", "split", "issue_key"]].copy()
                rows["tokens"] = counts
                rows["truncated"] = rows.tokens > config["max_length"]
                rows.to_csv(directory / "rows.csv", index=False)
                write_json(directory / "manifest.json", {
                    "status": "succeeded", "run_sha256": digest(run), "project": project,
                    "row_contract": row_contract(group), "shape": list(values.shape),
                    "encoder_sha256": file_hash(provenance),
                    "files": {name: file_hash(directory / name) for name in ("vectors.npy", "rows.csv")},
                })
                embedding_record(root, project, group, run, config)
        finally:
            encoder.close()
    records = {}
    for project in PROJECTS:
        _, _, record = embedding_record(root, project, population[population.project == project], run, config)
        if record["encoder_sha256"] != file_hash(root / "encoder.json"):
            raise ValueError("Projects do not share the same frozen encoder provenance.")
        records[project] = file_hash(root / "embeddings" / project / "manifest.json")
    return {"status": "succeeded", "rows": len(population), "projects": records,
            "encoder_sha256": file_hash(root / "encoder.json")}


def fit_all(group, vectors, config):
    """Every story participates in fitting; labels and splits never enter fitting."""
    values = normalized(vectors, len(group), config)
    centers, fit = cluster_fit(values, config, config["seed"])
    alternate, _ = cluster_fit(values, config, config["seed"] + config["stability_seed_offset"])
    scores = affinities(values, centers)
    labels = np.argmax(scores, axis=1)
    fit.update({
        "method": "Spherical k-means on EVERY labeled story in this project, all original splits together.",
        "fit_rows": len(group), "fit_row_ids_sha256": row_hash(group.row_id),
        "scope": SCOPE, "stability_adjusted_rand": adjusted_rand(
            labels, np.argmax(affinities(values, alternate), axis=1)),
        "stability_policy": "One fixed alternate seed; never select using labels or scores.",
    })
    fit["empty_clusters"] = fit.pop("training_empty_clusters")
    result = group[["row_id", "issue_key", "project", "split"] +
                   [label_column(k) for k in LEVELS]].copy()
    result["cluster"] = [f"C{i:02d}" for i in labels]
    result["centroid_similarity"] = scores.max(axis=1)
    representatives = []
    for cluster, members in result.groupby("cluster", sort=True):
        for _, row in members.sort_values(
                ["centroid_similarity", "row_id"], ascending=[False, True]).head(config["representatives"]).iterrows():
            representatives.append({"row_id": row.row_id, "cluster": cluster,
                                    "centroid_similarity": float(row.centroid_similarity)})
    return result, centers, fit, representatives


def profiles_for(assignments):
    output = []
    for (project, cluster), group in assignments.groupby(["project", "cluster"], sort=True):
        for split in ("all", "train", "validation", "test"):
            current = group if split == "all" else group[group.split == split]
            output.append({
                "project": project, "cluster": cluster, "split": split, "rows": len(current),
                "labels": {str(k): {"positive": int(current[label_column(k)].sum()),
                                   "negative": int(len(current) - current[label_column(k)].sum()),
                                   "prevalence": float(current[label_column(k)].mean()) if len(current) else None}
                           for k in LEVELS},
                "truncated_rows": int(current.truncated.sum()),
            })
    return output


def compare_models(population, assignments, predictions, config):
    comparisons = []
    for (project, split), group in population[population.split != "train"].groupby(["project", "split"]):
        canonical = group.sort_values("time_add_to_sprint", kind="stable")
        clusters = assignments.set_index("row_id").loc[canonical.row_id, "cluster"].to_numpy()
        for k in LEVELS:
            cell = predictions[(predictions.project == project) & (predictions.split == split)
                               & (predictions.level == k)]
            aligned = {}
            for family in ("classical", "SLM1", "SLM2", "Jev"):
                rows = align_predictions(cell[cell.family == family], canonical, k)
                if rows.model.nunique() != 1 or rows.threshold.nunique() != 1:
                    raise ValueError("Mixed selected predictor or threshold within a cell.")
                aligned[family] = rows
            for family in ("SLM1", "SLM2", "Jev"):
                frame = pd.DataFrame({"actual_label": canonical[label_column(k)].to_numpy()})
                for name, key in (("classical", "classical"), ("model", family)):
                    frame[name + "_probability"] = aligned[key].instability_probability.to_numpy()
                    frame[name + "_threshold"] = aligned[key].threshold.to_numpy()
                for cluster in sorted(set(clusters)):
                    result = paired(frame[clusters == cluster], config, uncertainty=False)
                    comparisons.append({
                        "project": project, "split": split, "level": k, "cluster": cluster,
                        "family": family, "model": str(aligned[family].model.iloc[0]),
                        "classical_model": str(aligned["classical"].model.iloc[0]),
                        "scope": SCOPE, **result,
                    })
    return comparisons


def render_report(profiles, representatives, comparisons, fits):
    esc = lambda value: html.escape(str(value), quote=True)
    parts = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>All labeled stories: exploratory clusters</title>',
        '<style>body{font:16px system-ui;max-width:1100px;margin:2em auto;padding:0 1em}'
        'table{border-collapse:collapse;width:100%;margin:1em 0}th,td{border:1px solid #ccc;padding:.5em;text-align:left}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere}meter{width:8em}summary{cursor:pointer}'
        '.note{background:#fff3cd;padding:1em}h2{margin-top:2em}</style>',
        '<h1>Similar stories and their recorded instability labels</h1>',
        '<p class="note">Exploratory only: clusters were fitted on all training, validation and test stories, '
        'separately per project. Labels and model scores were not clustering inputs. '
        'This is not independent evaluation, label verification, or a causal explanation.</p>',
        '<p>Each story appears once with four nested labels. K means changed words, not percent. '
        'Cluster IDs are project-local, not reviewed semantic categories. '
        'No training predictions were generated. JSON/CSV exports contain all details.</p>',
    ]
    for project in sorted(fits):
        fit = fits[project]
        parts += [f'<h2>{esc(project)}</h2><p>{fit["fit_rows"]} stories used in fitting; '
                  f'{fit["effective_clusters"]} requested/effective centers; fixed alternate-seed agreement '
                  f'(adjusted Rand): {fit["stability_adjusted_rand"]:.3f}. '
                  f'Empty centers: {fit["empty_clusters"]}.</p>']
        for profile in [p for p in profiles if p["project"] == project and p["split"] == "all"]:
            cluster = profile["cluster"]
            parts += [f'<h3>{esc(cluster)}: {profile["rows"]} stories</h3>',
                      '<table><tr><th>K</th><th>Unstable</th><th>Stable at K</th><th>Unstable share</th></tr>']
            for k, values in profile["labels"].items():
                p = values["prevalence"]
                parts.append(f'<tr><td>{k}</td><td>{values["positive"]}</td><td>{values["negative"]}</td>'
                             f'<td><meter min="0" max="1" value="{p}"></meter> {p:.1%}</td></tr>')
            parts += ['</table><p>Original split counts: ' + ", ".join(
                f'{p["split"]}: {p["rows"]}' for p in profiles
                if p["project"] == project and p["cluster"] == cluster and p["split"] != "all")
                + f'. Truncated input texts: {profile["truncated_rows"]}.</p>',
                '<details><summary>Representative original stories (closest to centroid)</summary>']
            for row in representatives:
                if row["project"] == project and row["cluster"] == cluster:
                    parts.append(f'<h4>{esc(row["row_id"])} ({esc(row["split"])})</h4>'
                                 f'<p>Recorded labels: {esc(row["labels"])}</p><pre>{esc(row["model_text"])}</pre>')
            parts += ['</details><details><summary>Model comparisons: validation and test kept separate</summary>',
                      '<p>Higher AUC-PRC is better on this metric. No significance test; '
                      'unsupported slices are not wins. Clustering used these texts, so test slices are exploratory.</p>',
                      '<table><tr><th>Split</th><th>K</th><th>Family</th><th>Rows / positives</th>'
                      '<th>Classical AUC-PRC</th><th>Model AUC-PRC</th><th>Difference</th></tr>']
            for row in comparisons:
                if row["project"] != project or row["cluster"] != cluster:
                    continue
                prefix = f'<tr><td>{row["split"]}</td><td>{row["level"]}</td><td>{row["family"]}</td><td>{row["rows"]} / {row["positives"]}</td>'
                if row["adequate_support"]:
                    parts.append(prefix + f'<td>{row["metrics"]["classical"]["auc_prc"]:.4f}</td>'
                                 f'<td>{row["metrics"]["model"]["auc_prc"]:.4f}</td>'
                                 f'<td>{row["auc_prc_difference_model_minus_classical"]:+.4f}</td></tr>')
                else:
                    parts.append(prefix + '<td colspan="3">Insufficient support</td></tr>')
            parts += ['</table></details>']
    return "\n".join(parts + ["</html>"])


def cluster(root, inputs, run, config):
    state = read_json(root / "embedding_status.json")
    if state["status"] != "succeeded" or state["run_sha256"] != digest(run):
        raise ValueError("All-project embedding stage must complete first.")
    if set(state["projects"]) != set(PROJECTS) or state["encoder_sha256"] != file_hash(root / "encoder.json"):
        raise ValueError("Incomplete or changed encoder coverage.")
    assignments, fits, representatives = [], {}, []
    for project in PROJECTS:
        group = inputs["population"][inputs["population"].project == project]
        vectors, coverage, record = embedding_record(root, project, group, run, config)
        if (state["projects"][project] != file_hash(root / "embeddings" / project / "manifest.json")
                or record["encoder_sha256"] != state["encoder_sha256"]):
            raise ValueError("Embedding completion hashes differ.")
        result, centers, fit, selected = fit_all(group, vectors, config)
        result["tokens"] = coverage.tokens.to_numpy()
        result["truncated"] = result.tokens > config["max_length"]
        assignments.append(result)
        fits[project] = fit
        save_array(root / "clusters" / project / "centers.npy", centers)
        keyed = group.set_index("row_id")
        for item in selected:
            row = keyed.loc[item["row_id"]]
            representatives.append({**item, "project": project, "split": row.split,
                                    "model_text": row.model_text,
                                    "labels": {str(k): int(row[label_column(k)]) for k in LEVELS}})
    combined = pd.concat(assignments, ignore_index=True)
    if combined.row_id.duplicated().any() or set(combined.row_id) != set(inputs["population"].row_id):
        raise ValueError("Every story must appear exactly once in assignments.")
    combined.to_csv(root / "assignments.csv", index=False)
    profiles = profiles_for(combined)
    comparisons = compare_models(inputs["population"], combined, inputs["predictions"], config)
    write_json(root / "profiles.json", {"scope": SCOPE, "profiles": profiles, "fits": fits})
    write_json(root / "representatives.json", {"scope": SCOPE, "stories": representatives})
    write_json(root / "model_comparisons.json", {
        "scope": SCOPE, "primary_metric": "auc_prc", "comparisons": comparisons,
        "training_performance": "unavailable; no new predictions",
        "uncertainty": "No new intervals; no independent significance claims.",
    })
    (root / "report.html").write_text(render_report(profiles, representatives, comparisons, fits), encoding="utf-8")
    outputs = ["assignments.csv", "profiles.json", "representatives.json", "model_comparisons.json", "report.html"]
    outputs += [f"clusters/{p}/centers.npy" for p in PROJECTS]
    return {"status": "succeeded", "scope": SCOPE, "rows": len(combined),
            "project_rows": combined.project.value_counts().to_dict(),
            "split_rows": combined.split.value_counts().to_dict(),
            "model_comparisons": len(comparisons),
            "supported_comparisons": sum(c["adequate_support"] for c in comparisons),
            "labels_verified_from_histories": False,
            "outputs_sha256": {name: file_hash(root / name) for name in outputs}}


def execute(args):
    os.umask(0o077)
    config = read_json(args.config)
    validate_config(config)
    if args.stage == "cluster" and args.cache is not None:
        raise ValueError("Clustering uses saved vectors only; omit --cache.")
    source, root = separate_output(args.source_run, external_path(args.output_root) / slug(args.run_id))
    inputs = inputs_for(source, config)
    contract = {
        "schema": config["schema"], "run_id": args.run_id, "scope": SCOPE,
        "source_run": str(source), "input_sha256": inputs["input_sha256"],
        "source_sha256": source_hash(), "configuration": config,
        "configuration_sha256": digest(config),
        "row_contract": row_contract(inputs["population"]),
    }
    lock = root.parent / f".{root.name}.lock"
    with exclusive_lock(lock):
        if root.exists():
            if read_json(root / "run.json") != contract:
                raise ValueError("Existing run has different code, inputs or configuration; use a new run ID.")
        else:
            if args.stage != "embed":
                raise ValueError("Run embedding stage before clustering.")
            root.mkdir(parents=True, exist_ok=False)
            write_json(root / "run.json", contract)
        status_path = root / ("embedding_status.json" if args.stage == "embed" else "cluster_status.json")
        if args.stage == "cluster" and status_path.exists() and read_json(status_path)["status"] == "succeeded":
            raise ValueError("Clustering already completed; do not overwrite results.")
        status_base = {"run_id": args.run_id, "run_sha256": digest(contract), "stage": args.stage, "scope": SCOPE}
        write_json(status_path, {**status_base, "status": "running"})
        try:
            if args.stage == "embed":
                if args.cache is None:
                    raise ValueError("Offline model cache is required for embedding.")
                result = embed(root, inputs, contract, config, external_path(args.cache))
            else:
                result = cluster(root, inputs, contract, config)
            verify_source(source, inputs)
            for project in PROJECTS:
                directory = root / "embeddings" / project
                record = read_json(directory / "manifest.json")
                if record["encoder_sha256"] != file_hash(root / "encoder.json"):
                    raise ValueError("Encoder provenance changed during execution.")
                for name, expected in record["files"].items():
                    if file_hash(directory / name) != expected:
                        raise ValueError("Embedding artifact changed during execution.")
            if source_hash() != contract["source_sha256"]:
                raise ValueError("Code changed during execution.")
            write_json(status_path, {**status_base, **result,
                                     "finished_at": datetime.now(timezone.utc).isoformat()})
            print(f"{args.stage}: succeeded; results: {root}", flush=True)
        except Exception as exc:
            write_json(status_path, {**status_base, "status": "failed",
                                     "error_type": type(exc).__name__, "reason": str(exc)})
            raise
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("embed", "cluster"), required=True)
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output-root", type=Path, default=Path.home() / "master-hf/story-clusters")
    parser.add_argument("--config", type=Path, default=TASK / "configuration.json")
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args()
    try:
        return execute(args)
    except (OSError, ValueError, KeyError) as exc:
        print(f"All-story clustering failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

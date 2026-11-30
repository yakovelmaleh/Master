# Compare all-story cluster counts

## Research question and scope

Does the exploratory text grouping change meaningfully at **4, 8 and 16**
clusters? Refit **4 and 16** on all 23,822 eligible stories, separately per
project; reuse the completed eight-cluster result as the baseline. This is
not a search for the count that best separates instability labels.

All original training, validation and test texts participate in fitting.
No rows are sampled out of either clustering fit. Each story appears once
per count and retains its four nested K=5/10/15/20 labels and original split.
K denotes changed words, not the cluster count. C00 is local to both the
project and the requested count; it need not represent the same stories
across runs. These are exploratory observed-data groups, not independent
evaluation, verified labels, causal effects, or reviewed topic names.

## Inputs and process

Use the completed `cluster-labeled-instability-stories` run:
`$HOME/master-hf/story-clusters/all-stories-20261128-01`.
Its recorded milestone-one source must still be available at its original
path. Both original stages must have succeeded.

The worker verifies the original code/configuration, source population and
text hashes, labels/splits, embedding manifests, encoder provenance and
vector/sidecar checksums. Missing or changed artifacts fail: there is no
download, encoder loading, GPU inference, predictive training, or fallback.
The existing ModernBERT vectors, including their 512-token truncation, are
reused. The original source run and eight-cluster outputs are never changed.

Each new count uses the source seed and iteration limit, the same spherical
k-means implementation, and one fixed alternate seed. Requested, effective
and populated counts are distinguished; identical vectors may reduce the
effective count and empty centers are reported. Fewer than two selected
distinct vectors fails visibly rather than inventing clusters. Iteration
limits are flagged, not treated as proof of convergence.

The report compares cluster sizes, fixed alternate-seed adjusted Rand
agreement, and cosine silhouette on a deterministic sample of at most
**500 stories per project/population**. The identical label-blind sample is
used across counts; fitting itself still uses every story. Silhouette is
explicitly unavailable when its sample has insufficient distinct groups.
Cross-count adjusted Rand is descriptive membership agreement, not a score
to maximize across resolutions. No count is automatically selected. No
model-performance comparisons are regenerated.

## Files

- `run_comparison.py`: shared CPU worker, integrity checks, fitting,
  comparisons, label profiles, representative stories and offline HTML plots.
- `comparison_contracts.py`: approved count lists, code fingerprint and paths.
- `cluster/submit_jobs.sh` / `.py`: task-specific nonblocking SLURM launcher.
- `tests/test_comparison.py`: synthetic end-to-end workflows and safeguards.
- The separate `cluster-unstable-instability-stories` task uses this worker
  with its own fixed population, counts, output root and log directory.

The existing `master-hf` environment supplies NumPy, pandas and scikit-learn;
no dependency changes are needed. Submission uses standard-library Python.

## Run on the cluster

After this code is available in the cluster checkout, run:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" compare-story-cluster-counts \
  --source-run "$HOME/master-hf/story-clusters/all-stories-20261128-01" \
  --run-id all-counts-20261130-01 \
  --partition cpu
```

Add `--dry-run` to print the sbatch script without submitting.
The master launcher's `--pull` can precede the task name once the code is
published to the checkout's tracked branch. It does not publish local code.
Defaults: **one CPU job, four CPUs, 16G RAM, four hours**, `master-hf` conda
environment, anaconda module, existing email notifications. No GPU options
are accepted. Submission returns promptly with job ID and paths. It refuses
submission while another `master-hf-` job is queued/running; submit the
unstable-only task after this job finishes. There is no automatic chaining.

## Outputs and logs

Results:
`$HOME/master-hf/story-cluster-comparisons/all-counts-20261130-01/`

```text
run.json                      source hashes, population, counts and code
status.json                   running / failed / succeeded, output checksums
comparison.json               sizes, stability, silhouette, cross-count ARI
report.html                   offline comparison and all-four-K bar plots
clusters-04/
  assignments.csv             every story once, original split, all K labels
  profiles.json               per-cluster all/split counts and fitting details
  representatives.json        centroid-nearest original texts and labels
  centers/<project>.npy
clusters-16/                  same layout
```

The report includes the saved eight-cluster baseline; no new `clusters-08`
directory is fitted or copied. Blue plus gray is 100% **within a cluster**.
Cluster counts sum to the project population; percentages must not be added.
Outputs contain original texts and row-level data and stay outside Git.

Logs and submission metadata:
`$HOME/Master/Tasks/compare-story-cluster-counts/cluster_runs/<run-id>-<submission-id>/`
with `logs/slurm-<job-id>.out`, `logs/slurm-<job-id>.err`,
`submit.sbatch` and `job_manifest.json`.

```bash
cat "$HOME/master-hf/story-cluster-comparisons/all-counts-20261130-01/status.json"
```

Existing output paths are never overwritten, including incomplete runs.
After a failure, inspect logs/status and use a **new run ID** to retry;
completed source embeddings are reused. Do not retry an uncertain submission
before checking `squeue --me` and the submission manifest.

## Local checks (no real models or cluster jobs)

```bash
python -m unittest discover -s Tasks/compare-story-cluster-counts/tests -v
python -m unittest discover -s Tasks/cluster-labeled-instability-stories/tests -v
```

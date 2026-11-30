# Cluster only recorded unstable user stories

## Question and population

What kinds of text-similar stories appear **among stories that changed**?
For each project, select only stories whose stored **K=5 instability label
equals 1**, then fit fresh **4-, 8- and 16-cluster** groupings on that subset.
This is not filtering the memberships of the old all-story clusters.

The stored label requires at least five changed words and at least one
recorded relevant text edit. The labels are nested, so K=5 includes every
story positive at K=10/15/20. Keep all four labels, original split and row ID.
Pool the original splits only for exploratory analysis; do not relabel or
restore previously excluded stories.

**Every selected story is K=5-positive by construction.** A 100% K=5 bar is
not a clustering success. K=10/15/20 profiles describe how larger recorded
edits vary within this selected population. They do not measure prediction
of stable versus unstable stories in the original dataset. No causal claim
or label verification is supported without edit histories.

Labels select this population but are not clustering features. Fit frozen
text vectors separately per project. Cluster IDs are local to project and
count. Review representative stories before assigning semantic names.

## Implementation and input

`cluster/submit_jobs.sh` and `.py` are this task's dedicated launcher.
They call the shared CPU worker in `../compare-story-cluster-counts/`;
that task's README documents integrity checks, algorithm, metrics and tests.
There is deliberately one worker implementation, not two divergent copies.

Input: the completed original run at
`$HOME/master-hf/story-clusters/all-stories-20261128-01`, plus its unchanged
recorded milestone-one source. The worker verifies full source coverage,
then filters population, vectors and token coverage with the same row mask.
No new inference, weights, downloads, predictive training or GPU is needed.
Existing truncated vectors retain their coverage flags.

All selected stories participate in each primary and alternate-seed fit.
Compare group sizes, seed agreement and a fixed sample's cosine silhouette,
not the maximum apparent K-label separation. Retain all count results with
no automatic winner. Fewer than two distinct selected vectors in a project
fails explicitly; reduced effective counts, empty centers and iteration
limits remain visible.

## Run on the cluster

After this code is available in the cluster checkout, and after the
all-story comparison job has finished:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" cluster-unstable-instability-stories \
  --source-run "$HOME/master-hf/story-clusters/all-stories-20261128-01" \
  --run-id unstable-k5-counts-20261130-01 \
  --partition cpu
```

Use `--dry-run` to inspect without submitting. Defaults: one job, four CPUs,
16G RAM, four hours, existing `master-hf` environment/anaconda module/email.
No GPU flags are accepted. Submission returns immediately with job ID,
results and log paths. The shared Master HF lock prevents overlapping jobs.
No automatic submission of the other task occurs.

## Outputs and logs

Results:
`$HOME/master-hf/unstable-story-clusters/unstable-k5-counts-20261130-01/`

- `run.json`, `status.json`: source/configuration/code provenance, completion
  and hashes. Check `status == succeeded` before interpreting outputs.
- `comparison.json`: selected project counts, fixed-sample silhouette,
  alternate-seed stability, size distributions and cross-count agreement.
- `report.html`: standalone report with label-distribution plots for every
  project/count/K and expandable centroid-nearest original story texts.
- `clusters-04/`, `clusters-08/`, `clusters-16/`: each contains
  `assignments.csv`, `profiles.json`, `representatives.json`, and
  `centers/<project>.npy`. Every selected story appears once per count.

Within each project/count, cluster sizes sum to the **selected unstable-only
population**, not the original full project population. Four K labels reuse
the same stories; do not add them as independent observations. Original text
and row-level outputs stay outside Git.

Logs:
`$HOME/Master/Tasks/cluster-unstable-instability-stories/cluster_runs/<run-id>-<submission-id>/logs/`
contains separate `slurm-<job-id>.out` and `.err`.
The adjacent manifest records exact output paths and submission status.

```bash
cat "$HOME/master-hf/unstable-story-clusters/unstable-k5-counts-20261130-01/status.json"
```

No source or existing output is overwritten. Failed/incomplete outputs are
retained; use a new run ID after diagnosing a failure. Never duplicate an
uncertain submission without checking `squeue --me`.

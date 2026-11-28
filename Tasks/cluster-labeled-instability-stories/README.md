# Cluster every labeled story, separately per project

## What this task answers

**Which stories are similar, how do their recorded instability labels mix,
and where do the saved models rank them better or worse than classical models?**

Unlike the earlier training-only, sampled clustering, this task fits clusters
on **every eligible story in each project**, including its original training,
validation, and test rows. It does not pool the six projects into one clustering.

Status: implemented locally; actual embedding/clustering jobs have not run.
Deployment to the cluster checkout is required before using the commands below.
No PR, push, new model training, or cluster submission is part of implementation.

## Exact population and labels

Input is the verified milestone-one run, normally:

```text
$HOME/master-hf/diagnostics/diag-m1-20261109-02/
```

The existing frozen reference contains **23,822 eligible stories** across
Apache, Hyperledger, IntelDAOS, Jira, MariaDB, and Qt. "All rows" means that
verified population, not reintroducing the 79 rows excluded by the historical
loader, recollecting data, or using only the 20 reviewed stories.

Each story appears once in `assignments.csv`, with its project, issue identity,
original split, and all four binary labels:

```text
unstable_at_K =
    num_different_words_all_text_sprint >= K
    AND num_changes_summary_description_acceptance_sprint > 0

K = 5, 10, 15, 20 words, not percentages
```

The targets are nested, not mutually exclusive. A recorded change of 12 words
with a qualifying edit is positive at K=5 and K=10, negative at K=15 and K=20.
Recorded labels agree with the frozen rule; actual edit histories are still
unavailable, so label validity is not established.

Exact source hashes, ordered identities, original splits and labels must
reconcile before inference. Missing rows cause failure, not partial clustering.
Existing M1 stages must have completed successfully. This task does not require
T4 test caches, a completed validation-ablation study, or fresh human reviews.

## Method

### 1. Frozen embeddings: one GPU job

- Use the already prepared local `answerdotai/ModernBERT-base` snapshot,
  revision `8949b909ec900327062f0ebf497f51aef5e6f0c8`.
- Verify its existing ready manifest and model file hashes through the shared
  `TextBackend`; reject missing/corrupt snapshots. Never download silently.
- Reuse the exact historical `model_text` of each story: original sprint-entry
  summary, description and acceptance criteria as prepared by the existing
  loader. No future edits, labels, model scores, or structured features enter
  the embedding.
- Generate a **consistent new embedding set for all six projects and splits**.
  Do not mix old vectors produced by different environments or fine-tuned models.
- Frozen base model, evaluation/inference mode, no adapters or classifier heads,
  float32, batch size 1, mean pooling, max 512 tokens.
- Count full tokenizer length separately and record truncation for every row.
  A long story is retained with truncated input, not dropped.
- Record exact row/text/vector hashes, model file hashes, runtime versions and
  the shared encoder provenance. These new vectors have explicit numeric
  checksums and row-identity sidecars.

Resources: one visible GPU, four CPUs, 16 GB host RAM, four-hour time limit.
There is no CPU inference fallback. User authorization covers frozen embedding
inference only, not predictive-model training or downloads.

### 2. All-row clustering and report: one CPU job

- Normalize vectors and fit eight initial spherical k-means clusters **per
  project, on every row of all three splits**. No 2,048-row fit sampling cap.
- At most 50 iterations; primary seed 20261128. Fewer distinct vectors can
  reduce the effective number of centers; fewer than two causes failure.
  Empty centers are reported, not fabricated into populated categories.
- Run one fixed alternate seed and report adjusted Rand agreement. Keep the
  primary result regardless of label balance or apparent model wins.
- Preserve repeated-text stories with distinct IDs as separate observations.
  They may influence centers; this is not deduplicated clustering.
- Select up to three examples closest to each centroid, using row IDs for tie
  breaking. Labels and predictions do not choose the examples or clusters.
- Report population and positive/negative counts for each K, both across the
  entire cluster and separately by original split.
- Compare saved SLM1, SLM2 and Jev scores with the saved validation-selected
  classical comparator, matched exactly by project, split, K and story IDs.
  Keep validation and test comparisons separate. Training predictions are
  unavailable and are not regenerated or represented as test predictions.
- Primary comparison metric: **AUC-PRC**. AP and the other existing metrics
  remain in JSON. Supported comparisons require at least 50 rows, 10 positives
  and 10 negatives; preserve the M1 thresholds.
- No new bootstrap or significance tests. Unsupported numeric metrics remain
  explicitly flagged in JSON and are not presented as wins in the HTML report.

Resources: four CPUs, 16 GB RAM, two-hour time limit. No model loading or
inference occurs in this stage.

## Interpretation boundaries

**This is whole-dataset exploratory clustering, not independent evaluation.**
The cluster fit has seen test texts (but not labels). Original split tags are
retained for descriptive breakdowns, not to claim the clusters are train-only.

- Cluster IDs such as `Apache/C02` are project-local, unreviewed numeric groups.
  `Qt/C02` is not the same semantic category.
- Mixed labels among similar texts do not establish label noise, an error in
  extraction, or an upper bound on prediction accuracy.
- Model differences within clusters are descriptive and reuse observed data.
  They do not establish why a model fails or a statistically significant gain.
- AUC-PRC varies with prevalence. Always read row and positive counts alongside
  scores. Labels across K and cluster/split comparisons are not independent.
- The HTML report contains actual original story text. Keep it and row-level
  exports private/outside Git; it is self-contained and makes no external calls.
- Do not select prompts, new labels, optimal cluster counts or predictive models
  using these test results. Fresh confirmation would require a new protocol.
- No T6/Data Maps, relabeling, model retraining or presentation modifications.

## Commands (only after deployment)

The master dispatcher discovers this task's launcher automatically.
Replace `YOUR_GPU_PARTITION` and `YOUR_GPU_TYPE` with the GPU allocation used
for the previously successful ModernBERT profile. These are placeholders,
not a new guess about cluster configuration.

First, inspect the generated job without submitting:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" cluster-labeled-instability-stories \
  --stage embed \
  --source-run "$HOME/master-hf/diagnostics/diag-m1-20261109-02" \
  --run-id all-stories-20261128-01 \
  --cache "$HOME/master-hf/cache" \
  --partition YOUR_GPU_PARTITION --gres gpu:YOUR_GPU_TYPE:1 \
  --dry-run
```

Remove `--dry-run` to submit **one** embedding job. `gpu:1` is also accepted
where the site's partition does not require a GPU type. The launcher refuses
overlap with other `master-hf-*` jobs and keeps existing default email settings.
It does not submit the next stage automatically.

After the job finishes, inspect:

```bash
cat "$HOME/master-hf/story-clusters/all-stories-20261128-01/embedding_status.json"
```

Only after `status` is `succeeded`, submit CPU clustering:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" cluster-labeled-instability-stories \
  --stage cluster \
  --source-run "$HOME/master-hf/diagnostics/diag-m1-20261109-02" \
  --run-id all-stories-20261128-01 \
  --partition main
```

Then inspect `cluster_status.json` and open `report.html` after copying the
report to your machine. No cluster connection or file transfer is performed
by the implementation.

## Results versus logs

Full analysis outputs, outside Git:

```text
$HOME/master-hf/story-clusters/all-stories-20261128-01/
  run.json                         # Frozen input/config/code contract
  encoder.json                     # One encoder environment for all vectors
  embedding_status.json            # All-six-project coverage/completion
  embeddings/<project>/
    vectors.npy                    # All splits, exact row order
    rows.csv                       # IDs, split, token lengths, truncation
    manifest.json                  # Checksums and row/text contract
  clusters/<project>/centers.npy
  assignments.csv                  # One story, one cluster, all four K labels
  profiles.json                    # All/split label mixtures and seed stability
  representatives.json             # Original story texts; keep outside Git
  model_comparisons.json            # Matched validation/test metrics; AP retained
  report.html                      # Offline label-mixture bars, examples, scores
  cluster_status.json              # Completion plus output hashes
```

Each submission has separate logs in the repository's ignored runtime folder:

```text
$HOME/Master/Tasks/cluster-labeled-instability-stories/cluster_runs/<submission-id>/
  configuration.json
  submit.sbatch
  job_manifest.json                # Stage, job ID, result/log paths
  logs/slurm-<job-id>.out
  logs/slurm-<job-id>.err
```

Default external root can be overridden with `--output-root`, identically for
both stages. Old diagnostics and model-run directories remain read-only.

## Failure and resume

- Exit 0 means the requested stage finished and verified its outputs. Errors
  return nonzero with a reason; never call missing coverage successful.
- Completed embedding projects are reused only when their vector/row checksums,
  source text/IDs, code/config and encoder environment match exactly.
- After a timeout, resubmit the same embedding command with unchanged code and
  inputs. Completed projects are verified and skipped; the interrupted project
  is recomputed from its start. There is no automatic job resubmission.
- A different runtime environment, model snapshot, configuration, source
  population or code requires a new run ID rather than mixing vector sets.
- CPU stage refuses partial coverage and completed-result overwrites.
  A failed CPU attempt may be retried with the same unchanged contract.
- No force-reset option or deletion of old experiments is supplied.

## Implementation and validation

- `contracts.py`: lightweight fixed policy, path isolation and provenance.
- `run_clustering.py`: source verification, frozen embeddings, all-row fits,
  per-split descriptive metrics, report and resumable status handling.
- `cluster/submit_jobs.{sh,py}`: separate user-operated GPU and CPU submissions.
- `tests/test_clustering.py`: complete row fitting, label/split independence,
  all-stage synthetic execution, corruption/resume checks, metric matching,
  safe HTML and dependency-free launcher dry runs.

Reuses the diagnostic input verification, metrics and spherical clustering
helpers without changing sealed experiments. The provenance records hash the
shared code too. `cluster_fit`'s earlier training-sample method description is
explicitly replaced in this task's output with the all-row fit contract.

```bash
PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  python3 -W error::RuntimeWarning -m unittest discover \
  -s Tasks/cluster-labeled-instability-stories/tests -v
```

Synthetic vectors validate the pipeline but are not research results or a real
GPU smoke test. Actual model/cache compatibility, runtime, and cluster resource
availability are verified only by the user-operated embedding job.

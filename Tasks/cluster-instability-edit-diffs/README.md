# December sprint: cluster edits to unstable user stories

## Idea

For each project and **each K=5/10/15/20 separately**, select the eligible
stories whose stored label at that K is 1. Cluster their **text changes from
stored sprint-entry to latest exported text**, not their original stories.
Refit 4, 8 and 16 groups on each project/K subset: 72 requested fits in total.
These counts continue the previous comparison; none is claimed optimal.
An additional **HDBSCAN density stage** discovers groups without requesting a
cluster count, still separately for each of the 24 project/K subsets.

Example (illustrative, not a dataset result):

```text
Sprint entry:  Support password login.
Latest export: Support password and passkey login.
Diff input:
FIELD: summary
ADDED: and passkey
```

One story can enter several K subsets because the labels are nested.
Each subset gets its **own fitted centers and memberships**. The K=10 result
is not the K=5 clustering with rows removed. Counts 4/8/16 are different
resolutions, not word thresholds. IDs are local to project, K and count.

## Frozen input and before/after meaning

Use the existing six hash-verified `Data/<project>/features_labels_table_os.csv`
files and immutable HF `reference_contract.json`, preserving the same eligible
23,822-story population, row IDs, chronological split metadata and four labels.
Do not restore the original 79 excluded rows or recalculate labels from diffs.

| Field | Before | After |
|---|---|---|
| Summary | `original_summary_sprint` | `summary` |
| Description | `original_description_sprint` | `description` |
| Acceptance criteria | `original_acceptance_criteria_sprint` | `acceptance_criteria` |

“Latest” means the version **in that frozen export**, not current live Jira.
The exporter reads current issue fields; its sprint-entry fields are legacy
reconstructions from changes. This task does not verify those reconstructions
or labels against actual edit histories and does not impose a sprint-end
cutoff. It describes net before/after changes, not every intermediate edit.
An edit followed by a reversal can disappear from the net diff.

The recorded K5-positive union contains 3,190 eligible stories. The source
audit found acceptance criteria absent for these stories; description fields
also have missing values. Missing CSV values use the existing empty-text
interpretation but retain separate before/after missing flags. An apparent
addition/deletion involving such a field is **not independently verified**.
No field or version is inferred from another field; missing columns fail.

## Diff representation and embedding

- Compare fields separately, case-sensitively. Tokenize Unicode words and
  punctuation with `\w+|[^\w\s]`; whitespace-only differences are ignored.
- Use `SequenceMatcher(autojunk=False)`. Keep directional ADDED/REMOVED spans
  and field markers in source order; omit unchanged spans. Preserve complete
  before/after text, missing flags, operation types and token offsets for audit.
- A replacement contains both removed and added text. Order changes can
  produce deletion/insertion pairs. This is a deterministic sequence diff,
  not a claim of unique minimal edits or semantic equivalence.
- Added/removed token counts **do not redefine the historical K labels**.
- Empty token diffs remain in coverage and assignments as
  `no_observable_token_diff`, with no invented vector or cluster. More than
  20,000 tokens in one field fails preparation rather than silently cutting it.

Encode the nonempty diff text **once per story in the K5-positive union**,
then reuse that exact vector whenever the story belongs to a higher-K subset.
Old original-story embeddings cannot represent this new input and are never
used. This is also not numeric `embedding(after) - embedding(before)`.

Reuse the pinned, offline `answerdotai/ModernBERT-base` encoder/configuration
from `cluster-labeled-instability-stories`: frozen float32 weights, mean
pooling, unit normalization, batch 1, maximum 512 tokens. Truncated diffs
remain included with full token counts and truncation flags; later edits can
be lost to truncation. No model downloads, adapters or predictive training.

## Clustering and interpretation

Each project/K/count fits spherical k-means on **all nonempty selected diffs**,
plus one fixed alternate seed. Original train/validation/test rows are pooled
for exploratory outcome analysis only. Labels choose membership; they are
not vector features. This cannot evaluate prediction: all selected rows
are already positive at their selected K, and diff text contains the outcome.

Reports show cluster sizes, share of the clustered subset, added/removed
token statistics, representative diffs and paired versions. Quality measures
reuse the existing fixed-sample cosine silhouette (up to 500 same rows across
counts within a project/K) and alternate-seed adjusted Rand agreement.
No automatic best-count choice, statistical significance or causal claim.

Requested/effective/populated counts and iteration limits are distinct.
No K positives is `not_applicable`. Fewer than two distinct clusterable
vectors blocks that cell visibly; no substitute population or fake cluster.
The final stage returns exit 2 if any cell is blocked, retaining its report.
Every selected row, including nonclusterable rows, remains in assignments.

### Additional experiment: no fixed number of clusters

The `density` stage runs scikit-learn HDBSCAN on the **same new diff vectors**.
K=5/10/15/20 still selects the unstable population: only the fixed group count
is removed. No further GPU inference is required.

Settings are fixed before seeing results: cosine distance, brute-force
distance computation, minimum cluster size **10**, `min_samples=5`,
excess-of-mass (`eom`) selection, and `allow_single_cluster=True`.
These control granularity/density; HDBSCAN is **not parameter-free** and does
not prove a unique natural number of groups. Settings are not selected by
label separation or by maximizing the number of groups. The existing
environment already pins scikit-learn 1.6.1, which includes HDBSCAN.

- Report however many groups are found, including one or zero.
- Keep noise explicitly as `assignment_status=noise` with no cluster ID.
  Do not turn noise into a catch-all cluster or fall back to k-means.
- Membership strength describes density membership, **not a calibrated
  instability probability**. Representatives have highest membership strength
  within each group, with row-ID tie-breaking.
- All selected nonempty diff vectors participate; no sampling or label inputs.
  The dense pairwise computation is bounded at 5,000 rows per project/K.
  Below 10 usable rows, above that bound, or fewer than two distinct vectors
  blocks the cell without lowering the settings or silently sampling.
- Plots show group sizes **and noise**, which together account for the fitted
  subset. Empty diffs and blocked rows are reported separately. All selected
  stories remain in assignments.

Density results are saved separately from the 4/8/16 experiment. The stage
can run before or after fixed-count clustering, but both require the same
successful embedding stage. It neither overwrites nor depends on fixed-count
clustering results. No independent evaluation or causal claims are supported.

## Files and commands

- `diff_contracts.py`: frozen configuration, source hashes and resource bounds.
- `edit_diff.py`: field-aware added/removed text and audit spans.
- `density_clustering.py`: HDBSCAN fitting, explicit noise and its own report.
- `run_edit_diffs.py`: preparation, new diff embeddings and separate K fits.
- `cluster/submit_jobs.sh` / `.py`: explicit stage launcher, discovered by
  the existing master dispatcher.
- `tests/test_edit_diffs.py`: diff, population, cache and stage/launcher checks.

After this code is published and available in the cluster checkout, run
**one stage at a time**, checking its status before the next:

```bash
# 1. CPU: verify data, pair versions and prepare diffs.
bash "$HOME/Master/Tasks/run_cluster_task.sh" cluster-instability-edit-diffs \
  --stage prepare --run-id edit-diffs-20261203-01 --partition cpu

# 2. One GPU: new vectors for the diffs, existing offline model weights.
bash "$HOME/Master/Tasks/run_cluster_task.sh" cluster-instability-edit-diffs \
  --stage embed --run-id edit-diffs-20261203-01 \
  --partition rtx3090 --gres gpu:rtx_3090:1 \
  --cache "$HOME/master-hf/cache"

# 3. CPU: 4/8/16 clusters for each project and each K-positive subset.
bash "$HOME/Master/Tasks/run_cluster_task.sh" cluster-instability-edit-diffs \
  --stage cluster --run-id edit-diffs-20261203-01 --partition cpu

# 4. CPU: discover density groups without fixing their number.
bash "$HOME/Master/Tasks/run_cluster_task.sh" cluster-instability-edit-diffs \
  --stage density --run-id edit-diffs-20261203-01 --partition cpu
```

Add `--dry-run` to inspect without submitting. CPU stages reject GPU/cache
flags. Prepare requests two hours; embed/cluster/density request four hours each.
All stages request four CPUs and 16G host RAM; embed requires exactly one GPU.
Use the existing `master-hf` environment/anaconda module and default email.
No dependency changes. The launcher imports standard library only and returns
the job ID and log/result paths promptly. Shared Master HF submission locking
prevents overlapping workflow jobs. There is no implicit stage chaining.

## Results, logs and resume

Results stay outside Git:
`$HOME/master-hf/edit-diff-clusters/edit-diffs-20261203-01/`

```text
run.json                            code/configuration/dataset provenance
prepare_status.json                 preparation state and output hashes
stories.jsonl                       before/after pairs, operations, diff text, labels
coverage.json                       selected/nonempty/missing coverage per project/K
embed_status.json                   new diff-vector coverage and hashes
encoder.json                        pinned encoder and diff-input provenance
embeddings/<project>/               vectors.npy, rows.csv, manifest.json
cluster_status.json                 successful/blocked cells and output hashes
assignments.csv                     row / project / K / count / cluster and all labels
clusters.json                       per-cell fit, quality and size summaries
clusters/<project>/K-05/count-04/    centers.npy (analogous paths for every fit)
representatives.jsonl               representative diffs and complete paired versions
report.html                         standalone report with plots and examples
density_status.json                 separate HDBSCAN completion and hashes
density_assignments.csv             row / project / K / group or noise / strength
density_clusters.json               groups, noise, settings and sklearn version
density_representatives.jsonl       representative diffs and paired versions
density_report.html                 separate no-fixed-count report and plots
```

Fixed-count plots use the **clustered project/K subset** as denominator;
density plots use the **fitted subset, including noise**. Selected, grouped,
noise and nonclusterable counts are reported separately where applicable.
Do not sum across K values or count alternatives as if they were distinct stories.

Logs:
`$HOME/Master/Tasks/cluster-instability-edit-diffs/cluster_runs/<run-id>-<stage>-<submission>/logs/`
contains `slurm-<job-id>.out` and `.err`, with an adjacent submission manifest.
Existing outputs, raw text and vectors are not published in a code PR.

Preparation refuses existing runs. Partial embedding can resume complete
projects only with identical input/configuration/code and encoder provenance.
Clustering outputs cannot be overwritten; use a new run ID after diagnosing
a failed/blocked cluster or density stage. A successful stage is verified and not rerun.
Inspect `squeue --me` before retrying an uncertain submission. No automatic
inference, population, or model fallback is permitted.

## Local validation

```bash
python -m unittest discover -s Tasks/cluster-instability-edit-diffs/tests -v
```

Synthetic encoders exercise the pipeline without model downloads or a GPU.
Real embedding/clustering results require the explicit cluster stages above.

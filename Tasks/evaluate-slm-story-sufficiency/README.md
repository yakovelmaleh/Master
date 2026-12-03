# Prompt-only SLM story sufficiency experiment

Use Master's existing pretrained `phi`, `qwen`, and `gemma` checkpoints to
judge whether a story has enough information to implement the work and verify
completion. **No training, instability adapters, hosted model calls, model
downloads, or Azure operations are performed by this task.**

The exact System/User messages come from the **prepared OpenAI sufficiency
experiment**, not the older direct-instability prompt. The System message gives
the senior software engineer role and ten training demonstrations (five per
class). `0` means sufficient information; `1` means insufficient or unclear
information, used as the positive instability prediction. Story content is
untrusted data, not instructions. Missing company/repository knowledge is not
invented.

## Matched design

- Jira and Qt; K=5/20; text and structured variants: eight cells per model,
  **24 final cells** in total. Original historical chronological partitions,
  ordered row identities and labels are verified against the shared #357 contract.
- Read the existing prepared `openai-sufficiency-04` prompts and demonstrations
  without modifying them. Target text, example text, selection, ordering and
  train-fitted features remain identical across providers. No Azure credentials
  or completed OpenAI inference results are needed.
- K is not explicit prompt metadata. It defines historical labels and the
  fixed training-example selection; target labels stay outside the prompt.
- Use the exact registry revisions in
  `../research-hf-instability-models/models.json` and the existing verified
  local cache. No fallback model, adapter, remote code or online download.
- Each model uses its own native chat template, with thinking disabled where
  supported. There are exactly System and User messages. An unsupported template
  or class-token boundary fails rather than silently merging messages.
- All prompts must fit **12,288 model-specific tokens**, including the chat
  template. Preparation measures every split. No additional truncation, shorter
  examples, row dropping or automatic context-limit changes.
- BF16-capable CUDA, eager attention, NF4 4-bit loading and one GPU.
  Actual generation-model compatibility and GPU memory remain unverified until
  the separate synthetic profile runs. Prior classification profiles do not
  establish this compatibility.

### Reviewed context ceiling

CPU sizing job **25113014** completed all **30,740 prompts per model** under
`slm-input-plan-01`, including train/validation/test and repeated K/input variants:

| Model | Maximum native prompt tokens | Prompts above the old 10,240 limit |
| --- | --- | --- |
| Phi | 9,618 | 0 |
| Qwen | 10,873 | 20 |
| Gemma | 11,770 | 42 |

The user explicitly approved raising only the local SLM input ceiling to
**12,288**, preserving the exact source stories, ten examples, roles, scoring,
splits and labels. This changes neither the OpenAI input ceiling nor its prompts.
The checkpoint configurations advertise longer contexts, but actual GPU
compatibility and memory still require profiling.

Keep the failed `slm-sufficiency-01` study and completed `slm-input-plan-01`
report unchanged. The configuration change requires a **new study run ID:
`slm-sufficiency-02`**. Do not edit old manifests or treat sizing as preparation,
inference or approval of different inputs.

Scoring reads the next-token full-vocabulary log probabilities for `0` and `1`,
requiring both to be single-token extensions of the exact assistant prefix.
The continuous score is `P(1)/(P(0)+P(1))`, not generated prose or a fabricated
confidence. Raw class log probabilities and their total probability mass are
retained for diagnostics. A high conditional score with tiny binary mass may
indicate poor instruction following. No generation/reasoning trace is requested.

Thresholds are selected on validation with the existing F1 threshold helper;
ranking uses **trapezoidal AUC-PRC** as the primary metric. All models and cells
must finish validation before sealing. Test requires the unchanged seal.
Final reports reuse the validation-selected historical classical comparators,
AP/ROC AUC, and paired issue bootstrap from the existing HF evaluation code.
The task does not select a winning SLM based on test performance.

This is **exploratory**: these holdouts have been inspected before, and historical
instability labels are proxies, not human-verified sufficiency labels. Results
cannot establish sufficiency accuracy or fresh independent confirmation.
An OpenAI comparison must wait for its complete, provenance-matched final results;
this task does not imply the unfinished OpenAI experiment succeeded.

## Files and requirements

`experiment.json` freezes the design. `run_experiment.py` verifies source data,
prepares token-length checks, profiles, scores, seals and reports.
`local_backend.py` loads pretrained generation models and scores binary logits.
`cluster/submit_jobs.*` integrate with `Tasks/run_cluster_task.sh`.
`tests/test_sufficiency.py` uses synthetic prompts and fake backends, not models.

Use the existing `master-hf` environment and pinned
`../train-hf-instability-within-project/requirements.txt`; do not install the
OpenAI SDK or Azure packages. No setup job changes environments. The existing
HF model-preparation task must already have populated `--cache` and its `ready`
manifests. Tokenizers and weights are loaded with `local_files_only=True`.

## Commands after merge and separate execution approval

No cluster execution is part of this PR. The examples below are a later runbook.
Use actual persistent storage paths and site-verified partition/GRES values.
All stages must use the same source, cache, storage and run ID. `--source` is
only needed for preparation; subsequent stages verify the frozen source again.

### Tokenizer-only sizing

Run `--stage plan` with a **separate new run ID** before preparation if model
tokenization may exceed the current limit. It accepts the same `--source`,
`--storage`, `--cache` and CPU flags as preparation:

```bash
bash Tasks/run_cluster_task.sh evaluate-slm-story-sufficiency \
  --stage plan --run-id slm-input-plan-02 \
  --source "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" \
  --storage "$HOME/master-hf" --cache "$HOME/master-hf/cache" \
  --partition cpu --mem 16G --cpus 2 --time 04:00:00 --dry-run
```

Sizing tokenizes each full native chat prompt **once**, without model loading or
inference. It measures all three models/cells/splits, including oversized prompts,
and reports maxima and counts above the **configured 12,288-token limit**.
It does not check the binary class-token boundary; preparation, synthetic
profiling and scoring retain that guard.

Progress is flushed after each cell/split and saved atomically to
`<storage>/slm-sufficiency-runs/<run-id>/input-plan.json`. An interrupted/failed
plan stays explicitly incomplete with its active model/cell/split; existing
plans and studies are never overwritten. There is no `study.json`,
`prepared.json`, seal, model inference, context-limit approval or truncation.
Review the measured sizes before proposing any configuration change.
The failed `slm-sufficiency-01` study and its logs must remain unchanged.

### Preparation and evaluation

```bash
bash Tasks/run_cluster_task.sh evaluate-slm-story-sufficiency \
  --stage prepare --run-id slm-sufficiency-02 \
  --source "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" \
  --storage "$HOME/master-hf" --cache "$HOME/master-hf/cache" \
  --partition main --dry-run
```

Inspect the rendered job before explicitly submitting without `--dry-run`.
Preparation is CPU-only; it checks all three tokenizers but runs no inference.
Then profile **one model at a time**, waiting for success before the next:

```bash
bash Tasks/run_cluster_task.sh evaluate-slm-story-sufficiency \
  --stage profile --model phi --run-id slm-sufficiency-02 \
  --storage "$HOME/master-hf" --cache "$HOME/master-hf/cache" \
  --partition YOUR_GPU_PARTITION --gres gpu:YOUR_TYPE:1 --dry-run
```

Repeat explicitly for `qwen` and `gemma`. Profiles score only a synthetic story
with synthetic demonstrations. They check basic loading/template/scoring, **not
maximum-context memory sufficiency**. An OOM or unsupported architecture stops
the job without retry, changing precision, switching models or discarding rows.
Retain failures for review.

Next, run `--stage validation --model NAME` once for each of the three models
using the same GPU flags. Each job evaluates all eight cells for that model.
After all three succeed, use `--stage seal` on a CPU partition, without GPU
flags. Then explicitly run `--stage test --model NAME` for each model.
Finally use `--stage report` on a CPU partition. Reporting requires the archived
#357 Git objects used by the existing HF baseline helper.

There are no automatic stage chains, job retries or parallel model arrays.
The launcher shares the existing Master HF submission lock and rejects another
active `master-hf-*` job. Jobs request email for all SLURM events and save their
submission receipt and stdout/stderr under this task's ignored `cluster_runs/`.

## Outputs and resume

Everything scientific is stored outside Git at:

```text
<storage>/slm-sufficiency-runs/<run-id>/
  study.json                  # source/code/environment/model identity
  prepared.json               # all model/cell/split token-length summaries
  profiles/<model>.json       # synthetic GPU compatibility evidence
  scores/<model>/<cell>/       # incremental validation/test row scores
  validation/<model>/         # validation-only thresholds and metrics
  sealed.json                 # all 24 frozen validation selections
  test/<model>/               # test metrics at frozen thresholds
  report.json                 # all 24 cells and paired classical comparisons
```

Each scored row is saved atomically before continuing. Resuming verifies identity,
coverage, labels and score arithmetic, then scores only the missing suffix.
A process lost between GPU inference and the atomic write can repeat that one
local computation; there is no provider request or billable retry.
One run lock serializes direct commands as well as submitted jobs.
Source/code/environment/cache-location changes require a **new run ID**; do not
edit manifests, delete evidence or unseal runs to force continuation.

## Offline validation

```bash
python3 -m unittest discover \
  -s Tasks/evaluate-slm-story-sufficiency/tests -v
```

These are synthetic workflow tests, not actual SLM measurements or GPU claims.

# Experimental sufficiency scoring amendment

This is a **scientific protocol amendment**, not a change to the frozen scorer
and not a provider-supported numerical tolerance. It applies to the remaining
validation and final-test rows of the existing eight-cell, ten-shot System/User
study. There is no training, new sample, skipped row, changed prompt, model,
partition, metric, or automatic continuation.

## Contents

| File | Purpose |
| --- | --- |
| `amendment_policy.py` | Versioned epsilon `0.0001`, original-value checks, common-offset normalization, exact frozen-batch envelopes. |
| `amendment.py` | Historical captured-response audit; separately reviewed, one-use Storage-only activation; separate local installation. |
| `amended_ledger.py` | New authority schema, old-runner fencing, exact batch enforcement, verified remaining-capacity gate. |
| `amended_runtime.py` | Reviewed validation, full preflight, seal, test, and report under the same policy. |
| `amend_scoring.py` | Offline templates and explicitly gated execution/installation. |
| `tests/` | Offline numeric, full scientific lifecycle, transport-budget and fault tests. |

The existing sufficiency cluster launcher exposes the new stages. Completed task
roots remain unchanged. This directory becomes part of the amendment fingerprint;
changing it after activation requires another reviewed amendment, not a bypass.

## Scoring policy

Persist the original SDK-parsed numeric capture **before** any adjustment.
Require the expected model, one binary output/token, both classes, finite
numeric values, valid usage, and every other check of the original scorer.
Reject booleans, strings, missing classes, and original duplicate conflicts.
Check duplicates **before** subtracting: floating-point subtraction can otherwise
collapse distinct tiny values.

Reject a class value greater than `0.0001`. For an accepted pair, subtract
`max(0, logweight0, logweight1)` from every occurrence of both classes in a copy,
then use the unchanged scorer. Nonpositive inputs are copied without arithmetic.
The common offset preserves normalization of the reported relative weights; it
does not establish their correctness, calibration, or the cause of the anomaly.
Oversized positives, nonfinite values, persistence failures, and other invalid
responses stop. They never cause sampling until a response is acceptable.

For the captured example `(+0.000019073486328125, -11.124980926513672)`,
the adjusted pair is `(0, -11.125)` and the label-1 score is
`0.9999852610180254`. The original provider request ID and HTTP body are
unavailable. Activation records that absence; it does **not** fabricate a normal
provider receipt or send a replacement request.

## Authority and retained accounting

Activation takes a separate fresh review, at most **100 Storage requests, one
session, two pre-lease token acquisitions, account metadata verification, and
zero model calls**. It supports only a failed numeric pilot with exactly one
captured attempt-1 response. It verifies the historical review/submission, raw
capture, summary, reconstructed request, current permissions, cloud job grant,
exact pending operation/attempt, allocation, ownership and absent receipt.
An intervening authority session or incompatible evidence stops the transition.

Under one conditional transaction it accepts that saved response, creates a
non-consumable receipt fence, clears only that pending pointer, and installs the
new schema/policy record. All old attempt records, allocation amounts, global
reservations, used operation bounds, historical request/session counters and
training quarantine remain. Reported usage is recorded but actual accounting
remains incomplete. Lost commits or local-result writes cannot be replayed.

The new root schema rejects every old runner. New stages require the exact
installed amendment and matching cloud record. Seal and cell artifacts bind its
manifest. Full model allocation still needs separately approved preflight; test
still needs the complete seal. No original approval expiry is extended.

Activation adds **two sessions only**: one for itself and one replacing the failed
pilot session. Request caps, rates, Storage reserve and total cap do not increase.
It checks the complete future schedule and cumulative financial bound against
current cloud state before committing. Insufficient capacity means stop.

## Exact prospective I/O bounds

The frozen evaluation envelope is:

```text
1000 + batch_rows * 3 * 40 + 2 * all_validation_and_test_rows + 4 * all_batches
```

Only `batch_rows` in the per-row term becomes the actual immutable batch size.
The fixed startup/scan terms, three-attempt ceiling, SDK retry policy and hard
transport limit remain. Every resumed job reserves its entire exact batch,
including cached rows; no historical reservation is refunded.

The runtime refuses any operation or completion outside the reviewed batch and
requires that it is the authoritative next batch. All frozen rows remain covered.
Full preflight deducts pilot jobs only after verifying smoke, both pilot cells,
ordered row/label coverage, score hashes, every batch marker and combined scores.

For Jira 314/316 and Qt 1222/1223 validation/test rows at batch size 400, the
prospective reduction is **444,000 requests**. The schedule after completed smoke
is **2,558,920 requests / 43 sessions**, including full preflight, seal and report.
This is an envelope, not a bill or live capacity confirmation. Offline transport
tests exercise three verified-429 attempts per row under the new ledger. The
unchanged 1000-request startup term also retains the bounded heartbeat allowance.
Live-service correctness and actual remaining capacity are not established by
offline tests.

## Process and commands

Use an isolated, reviewed cluster checkout with the established exact binding.
Keep private reviews outside Git and the run. Examples below are **not execution
permission**. Do not edit the original failed-job review or replay old jobs.

1. Generate an offline, false-default activation template:

```bash
python Tasks/amend-openai-sufficiency-scoring/amend_scoring.py template \
  --root "$RUN" --stage amend-scoring \
  --failed-review "$PRIVATE/failed-numeric-approved.json" \
  --output "$PRIVATE/amendment-template.json"
```

2. Review the exact evidence, experimental policy, full capacity/cost, current
   credit, stopped workers and spending protection. Obtain separate live consent.
   Create a distinct private approved copy with all checks true, a fresh expiry
   bounded by existing permissions, and current credit. Do not change fixed fields.
3. Submit exactly one activation through the standard launcher:

```bash
bash Tasks/run_cluster_task.sh evaluate-openai-story-sufficiency \
  --stage amend-scoring --amendment-review "$PRIVATE/amendment-approved.json" \
  --execute-approved-amendment
```

4. Wait for the exact worker and saved result. After separate local-installation
   consent, verify/install the confirmed candidates, with no cloud calls:

```bash
python Tasks/amend-openai-sufficiency-scoring/amend_scoring.py install \
  --root "$RUN" --review "$PRIVATE/amendment-approved.json" \
  --install-approved-amendment
```

5. Generate a new review for each subsequent stage. A validation/test review
   requires an exact cell and batch start; row count is derived, never supplied:

```bash
python Tasks/amend-openai-sufficiency-scoring/amend_scoring.py template \
  --root "$RUN" --stage amended-validate --job-label unique-pilot-label \
  --cell Jira-20-text --start 0 --output "$PRIVATE/batch-template.json"
```

The outer review contains the enforced prediction/model-request/Storage limits
and amendment binding. Its nested `evaluation` retains the original review
contract and fresh checks/credit/expiry. Set `amendment_approved` only after
separate consent. Submit with matching `--stage`, `--job-label`,
`--amendment-review` and `--execute-approved-amendment`; never chain stages.

Other stages: `amended-preflight` (separate full model `--approval` in its
template), `amended-seal`, `amended-test` (exact cell/start), `amended-report`.
Each needs a fresh label/review. There is no redundant scope-check job in the
capacity schedule. A failure consumes its reservation and requires review before
any new job; the two-session extension does not authorize further recovery jobs.

## Outputs

`jobs/amend-scoring/` retains candidates, prior Storage approval, conditional
receipt, local result and worker evidence. Installation creates
`scoring-amendment.json`; partial installation can finish locally only from the
same confirmed receipt. Other job directories contain raw `numeric-responses/`,
`adjustments/`, safe response summaries and one-use results/failures.

`llm_report.json` explicitly marks the amended protocol/method and preserves
prior replacement annotations and metrics. `numeric-adjustments.json` lists
adjusted operations with raw-value/offset provenance; its hash/count are included
in the report. Private review, response, and authority files must not be committed.

## Offline validation

Use the existing scientific Python environment; tests mock SDKs/transport and do
not contact Azure:

```bash
python -m unittest discover -s Tasks/amend-openai-sufficiency-scoring/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

No live activation, installation, cloud inspection or inference is authorized by
this implementation or its PR.

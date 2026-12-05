# Token-aware sufficiency execution

This task addresses cached credential expiry during long prompt-only evaluation
jobs. It adds operational windows around the frozen Azure OpenAI sufficiency
experiment, not another model or training workflow.

The failed structured pilot stopped in `PreparedCredential.get_token` before
starting the next row. Its saved captures do **not** establish current cloud
commit status. This helper requires the exact historical failure and verifies
the authoritative state before changing anything. It never adopts raw captures,
replays uncertain requests, clears pending state, or releases reservations.

## Contents

- `window_policy.py`: false-default reviews, historical evidence checks, helper
  fingerprints, full-study capacity worksheet, conditional session-only candidate.
- `token_windows.py`: token deadlines, bounded execution, zero-model renewal,
  separate local installer and CLI.
- `tests/test_token_windows.py`: mocked transport, pause/resume, preserved
  attempts/reservations, fault cases and the eight-cell validation/seal/test/report
  lifecycle. No live credentials or network are used by these tests.

The existing sufficiency cluster launcher dispatches these commands. Original
scientific, scoring, authority, recovery and runner-binding helpers stay unchanged.

## Unchanged science and accounting

All Jira/Qt, K5/K20, text/structured cells, rows, partitions, demonstrations,
System/User prompts, model snapshot, seeds, logical 400-row batch boundaries,
scoring amendment, thresholds and metrics remain unchanged. Short final batches
retain their exact original size. Validation precedes the original full-scope
seal; final tests require that seal. Shared scientific completion functions still
assemble the normal batch/cell outputs.

Only succeeded authoritative operations with the exact request hash are reused.
Prepared operations can continue only within their original three-attempt ceiling.
Only verified HTTP 429 rejections permit another attempt. SDK ambiguity, invalid
scores, missing/conflicting authority, lease loss and unconfirmed writes still
fail closed. They are not reported as successful pauses.

Each window starts at the authoritative next logical batch, reuses its committed
prefix, and starts at most **96 uncached predictions** (at most 288 SDK calls).
It does not mark a partial batch or cell complete. A later separately approved
window can finish an entirely cached batch and interrupted cell assembly without
new predictions. An already completed cell cannot be resampled.

The recorded `new_predictions` counts operations started in this window, not
necessarily completed predictions; `model_requests` counts SDK invocations.
Neither local capture counts nor a scheduler exit code prove cloud completion.

## Token and pause policy

ARM, Storage and model tokens are acquired before acquiring the lease; renewal
needs only ARM and Storage. CLI acquisition timeout remains 60 seconds per token.
There is no token refresh under the lease.

The earliest token, execution-consent, model approval, Storage access or retention
expiry bounds the window. It requires more than 30 minutes of remaining lifetime
before account verification or lease acquisition. Safe expiry timestamps, but
never token strings, are saved in `authentication.json`.

- Start another row/assemble a batch only with more than 15 minutes left.
- Dispatch another attempt only with more than 10 minutes left.
- Confirm a paused/completed job only with more than 5 minutes left.
- Independently cap the window at 40 minutes using a monotonic clock.

A backwards wall-clock jump cannot extend the window. A proactive pause is
confirmed only with current ownership, no pending outcome, no breach, and a
confirmed result commit. The launcher reports a successful **bounded pause**,
not batch/cell completion or permission for another job.

These are conservative operational margins, not a guarantee against arbitrary
network stalls or abrupt credential/lease failures. If confirmation or cleanup
fails, retain the evidence and stop. A short-lived token at startup also stops;
the helper does not refresh, retry, submit another job, or install anything
automatically.

## Full-study capacity

For a logical batch of `r` rows:

```text
maximum windows = ceil(r / 96) + 1
Storage envelope per window = 1000 + 2*r + 124*min(96, r)
```

The extra window is a finite pause allowance, not an unlimited retry allowance.
Transport tests measure the three-attempt path against the 124-request per-row
bound. Cached scans and fixed startup/completion work have separate allowances.
Exhausting a batch's window count requires a new capacity review.

The frozen full matrix has 40 logical batches: Jira validation/test 314/316 rows
per cell and Qt 1222/1223 rows per cell. Without deducting **any** completed pilot
work or saved captures, its envelope is:

| Scope | Requests | Sessions |
| --- | ---: | ---: |
| All prediction windows plus full preflight, seal and report | 2,628,616 | 203 |
| One policy renewal, separately approved | 100 | 1 |

Prediction windows reserve at most 13,704 requests each; the unchanged seal/report
stages reserve 25,760 each. The 203-session envelope includes 200 possible prediction
windows, including one spare per logical batch. It is **not** a promise that 203
jobs are required or sufficient under arbitrary failures. The old 42-job plan
is no longer the execution plan.

During renewal, the candidate session ceiling is exactly:

```text
max(old_session_ceiling, actual_sessions_reserved_after_renewal + 203)
```

The review permits at most 204 added sessions. Request caps, rates, dollar
reserves/caps, protected credit and all expiry/retention dates stay unchanged.
Every prior reservation remains charged against capacity. The entire future
request envelope and projected financial bound must fit the live snapshot and
freshly confirmed credit, otherwise renewal stops. Current cloud capacity is not
inferred from local evidence or this worksheet.

## Separate review and execution steps

The examples below are **templates for future approved operations**, not execution
permission. Use an isolated checkout pinned to the reviewed merge, preserving the
deployed binding and frozen study signature. Do not edit expired historical reviews.
`ROOT`, `PRIVATE`, `PYTHON` and `REPO` denote the existing external run, private
review directory, environment Python and pinned checkout.

1. Generate an offline renewal template from the original failed canonical review:

   ```bash
   "$PYTHON" "$REPO/Tasks/run-openai-sufficiency-token-windows/token_windows.py" template \
     --root "$ROOT" --stage renew-token-windows \
     --failed-review "$PRIVATE/sufficiency-04-canonical-pilot-06-approved.json" \
     --output "$PRIVATE/token-window-renewal-template.json"
   ```

   Review the full worksheet, exact historical evidence, current credit, safety
   checks and fresh bounded expiry. Preserve the false-default template and create
   a separately reviewed approved copy. This review authorizes no inference.

2. Only after explicit consent, submit one Storage-only renewal through the
   standard launcher:

   ```bash
   bash "$REPO/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency \
     --stage renew-token-windows \
     --token-window-review "$PRIVATE/token-window-renewal-approved.json" \
     --execute-approved-token-window
   ```

   It permits at most 100 Storage requests, one session, two pre-lease tokens and
   zero model calls. It requires the exact failed grant, unchanged epoch/allocation,
   absent pending/breach and no previously installed policy. A changed or ambiguous
   snapshot stops instead of silently recovering it.

3. Confirm worker success and matching saved receipts. Obtain separate local-only
   installation consent:

   ```bash
   "$PYTHON" "$REPO/Tasks/run-openai-sufficiency-token-windows/token_windows.py" install \
     --root "$ROOT" --review "$PRIVATE/token-window-renewal-approved.json" \
     --install-approved-token-window
   ```

   The installer verifies hashes, successful submission/worker/start evidence,
   exact candidate transformation and receipt equality. It preserves the old
   approval and installs `token-window-policy.json` and the session-only candidate.
   Identical partial installation is resumable without any cloud access.

4. Generate a separate window template for the exact next logical batch:

   ```bash
   "$PYTHON" "$REPO/Tasks/run-openai-sufficiency-token-windows/token_windows.py" template \
     --root "$ROOT" --stage window-validate --job-label pilot-window-01 \
     --cell Jira-20-structured --start 0 \
     --output "$PRIVATE/pilot-window-01-template.json"
   ```

   Obtain fresh consent for this window only, including its expiry, credit and
   request limits. The nested canonical evaluation template remains false-default
   and immutable; the top-level token-window approval is the new permission.
   Then submit its distinct approved copy:

   ```bash
   bash "$REPO/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency \
     --stage window-validate --job-label pilot-window-01 \
     --token-window-review "$PRIVATE/pilot-window-01-approved.json" \
     --execute-approved-token-window
   ```

   A paused job requires another reviewed template, new label and explicit
   consent. Never delete markers or replay a consumed review. Full-scope preflight,
   seal and report keep their existing separately reviewed canonical paths.
   Sealed final-test windows use `window-test`, not `window-validate`. The updated
   launcher refuses old `canonical-validate`/`canonical-test` jobs once the new
   policy is installed.

## Outputs and verification

Each job has one-use start markers, `authentication.json`, a private cloud-matching
`local-result.json`, and `result.json` with measured Storage usage. Failed CLI
execution records a sanitized `failure.json`; existing backend numeric capture
and failure diagnostics are retained. A missing/conflicting result or failed
cleanup is not a successful pause.

Renewal additionally saves `previous-cloud-approval.json` and
`new-cloud-approval.json`; installation records `installation.json`. None of these
files authorizes automatic next-stage execution, token refresh or another model
sample. Keep private reviews, data, responses and credentials outside Git.

Run offline tests with the existing scientific environment:

```bash
python -m unittest discover -s Tasks/run-openai-sufficiency-token-windows/tests
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests
python -m unittest discover -s Tasks/canonicalize-openai-sufficiency-scoring/tests
python -m unittest discover -s Tasks/finish-openai-sufficiency-validation/tests
```

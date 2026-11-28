# Resolve validation using the single recorded diagnostic

This task implements an explicit replacement policy for the failed
`validation-Jira-20-text-1` response. Accept only its already-recorded attempt-2
diagnostic after exact identity, unchanged scoring and accounting checks.
There is no new model call, repeated sampling, score selection or omitted row.
Implementation/PR approval is not permission to execute the resolution.

## Contents

- `validation_resolution.py`: offline private review, numeric revalidation,
  coherent Storage snapshot, conditional acceptance, capacity forecast and
  final-report annotation.
- `tests/test_validation_resolution.py`: mocked failed evaluation, inspection,
  diagnostic and Storage-only resolution, including races and ambiguous failures.
- Standard sufficiency launcher: distinct `resolve-validation` stage and consent;
  `eval-report` embeds the resolution annotation without modifying metrics.

All completed scientific, evaluation, inspection, diagnostic and smoke recovery
task-root helpers stay unchanged. Only this new task and launcher/tests change.
Do not use the old smoke resolver against validation.

## Exact policy and evidence

Require the successful single-call validation diagnostic, its private review,
submission/script, worker/start markers, authentication status, safe summary,
numeric evidence and matching local/cloud diagnostic. Bind the original failure
and successful inspection through their existing immutable review chain.
The saved numeric binary logprobs must reconstruct the same exact numeric
representations and score through the unchanged scorer. No clipping, tolerance,
fallback or model/prompt change is allowed.

The diagnostic does not recover the original invalid value or prove its cause.
Its acceptance is a documented technical-failure replacement, not evidence that
the original response was valid. No probability threshold or predicted class
is used to decide whether to accept this particular sample.

## Offline template

On the cluster, with the existing checkout updated after this PR merges:

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/resolve-openai-sufficiency-validation/validation_resolution.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --diagnostic-review "$HOME/.local/state/master-openai/sufficiency-04-validation-diagnostic-approved.json" --output "$HOME/.local/state/master-openai/sufficiency-04-validation-resolution-template.json"
```

This makes no cloud calls. Checks default false, credit defaults to zero and
expiry is blank. Review stopped workers, this exact response/policy, possible
original charges, current credit and all retained reservations. Create a distinct
private approved copy outside the run only after separate approval. Its expiry
cannot exceed the diagnostic or any underlying approval.

## Separately approved execution

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency --stage resolve-validation --validation-resolution-review "$HOME/.local/state/master-openai/sufficiency-04-validation-resolution-approved.json" --execute-approved-validation-resolution
```

One invocation permits zero model calls, at most 100 Storage requests in one
session, one account metadata verification, and two pre-lease token acquisitions
with 60-second timeouts. Cached tokens are never refreshed under the lease.
The existing client stops when token lifetime reaches its safety threshold.
Other stage consents cannot authorize this stage; labels and chaining are rejected.

The root must still belong to the captured diagnostic epoch. Compare preserved
inspection entity hashes/ETags, original allocation, original attempt, preceding
committed row, original evaluation grant, renewal and historical quarantine.
Reread every entity before the final transaction. Any conflict stops.

One conditional transaction:

- Accepts the exact diagnostic as the operation result and completes attempt 2.
- Clears this operation's pending pointer.
- Creates an immutable review-bound resolution record and receipt fences.

Create-only fences for attempts 1 and 2 reject late receipts atomically and
cannot be adopted by the ordinary receipt reconciler. The original attempt
remains unresolved, with its full allowance retained. No original response,
diagnostic, preceding result, allocation, quarantine or financial reservation
is changed or released. The saved result carries replacement provenance and
`actual_complete=false`; later evaluation reuses it without another model call.

## Accounting and remaining-scope forecast

Known diagnostic usage must fit its reviewed allowance. Accounting retains that
known amount plus the original unresolved attempt bound, while preserving the
entire operation reservation. Original reported token usage is recorded separately,
not misrepresented as confirmed total billing. Over-allowance evidence stops for
separate review instead of clearing pending.

The output rechecks cumulative full-allocation affordability using the current
allocation and existing historical reservations/Storage reserve, never treating
the full budget as new credit. It reports remaining requests/sessions after the
resolution session reservation and compares them with a conservative forecast:
all frozen validation/test batches, seal/final report, full preflight, pilot report
and three terminal scope checks. No partial-batch savings are assumed.
It also accounts for the unchanged full-preflight gate requiring its entire
original scope envelope to remain available *after* pilot completion and the
preflight session reservation. The reported requirement is the larger of the
command forecast and this gate, not merely the eventual number of requests.

This is a forecast, not a full-scope approval. A false affordability/capacity flag
blocks subsequent planning, not the ability to record this already-paid response.
Further failures, diagnostics or extra sessions require additional headroom.
Pilot quality gates, full model approval, validation selection/sealing and each
bounded evaluation job still require their existing checks and permissions.

## Outputs and report

`jobs/resolve-validation/` contains exclusive markers, authentication status,
`local-resolution.json` after confirmed cloud commit, final `resolution.json`
after cleanup, worker status, and a safe `failure.json` on error. Output includes
accounting, remaining-scope flags and a report-ready replacement annotation.

The standard `eval-report` launcher adds `validation_replacements` and an explicit
limitation to `llm_report.json`; metric values/populations are unchanged. The
annotation helper is fingerprinted when the report job is queued. Direct calls
to the legacy scientific report function do not perform this new annotation;
use the reviewed launcher for deliverable reports.

Lost commit responses or local persistence failures do not justify replay.
Preserve all evidence and request a separately reviewed Storage-only recovery.
Copying the run or changing a path cannot reuse the conditional grant. There is
no automatic next stage, release of reservations or assertion of complete billing.

## Offline validation

```bash
python -m unittest discover -s Tasks/resolve-openai-sufficiency-validation/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

Tests use fake Storage and SDK clients. They verify one recorded response is
reused, unchanged original evidence/money, zero model calls, numeric revalidation,
atomic receipt races, lost commits, stale epochs, authentication, credit/capacity,
consent, replay refusal and report annotation.

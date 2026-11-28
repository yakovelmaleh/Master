# One-shot validation logprob diagnostic

Make at most **one separately approved new diagnostic sample**, using the exact
failed validation request and unchanged System/User messages and scorer.
This is not a pilot restart, recovery of the old numeric value, or permission
to accept a replacement study score. Code/PR approval does not authorize execution.

## Contents

- `validation_diagnostic.py`: offline private review, inspection-bound conditional
  grant, cached authentication, numeric capture and diagnostic-only persistence.
- `tests/test_validation_diagnostic.py`: mocked failed evaluation and successful
  inspection followed by one-call, fault, accounting-preservation and consent tests.

The standard sufficiency launcher exposes a distinct `diagnose-validation` stage.
Existing scientific, evaluation, inspection and completed recovery helpers stay
unchanged. Generic capture utilities are imported read-only; smoke-specific
grant/recovery logic is not applied to validation.

## Required evidence and offline preparation

The only supported target is `validation-Jira-20-text-1`, attempt 1, from the
failed `eval-validate-pilot-01` job. Its preceding row must already be committed.
The exact successful `inspect-validation-failure` job must report the failed
row still pending and unresolved, with no receipt or breach and quarantine
retained. The helper binds its private inspection approval, report, submission,
script, worker/start markers, authentication evidence and all underlying reviews.

Generate a private false-default template without constructing cloud clients:

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/diagnose-openai-sufficiency-validation/validation_diagnostic.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --inspection-review "$HOME/.local/state/master-openai/sufficiency-04-validation-inspection-approved.json" --output "$HOME/.local/state/master-openai/sufficiency-04-validation-diagnostic-template.json"
```

Keep this template and all old evidence. After a separate review, create a
distinct private approved copy outside the run. Checks default false, credit
defaults to zero and expiry is blank. Review stopped workers, possible duplicate
charging, current credit/coverage, existing reservations and remaining Storage
capacity. Expiry cannot exceed the inspection or underlying approvals.
Expired/changed evidence blocks execution; do not edit old reviews to bypass it.

## Separately approved execution

The new review permits exactly this bounded scope:

- At most one new SDK call for attempt 2, with no retry, including HTTP 429.
- At most 100 Storage requests in one session, including bounded cleanup.
- One Storage-account metadata verification, outside the data-plane request cap.
- Three pre-lease CLI token acquisitions, each with a 60-second timeout.

The original operation's entire reservation remains retained. Its original
attempt and new diagnostic each use one third of that already-reserved bound;
reported original token usage must fit its allowance. No new model allocation
is made. Cumulative pilot/total caps and protected current credit still apply.
The diagnostic's small envelope does **not** establish capacity or affordability
for the remaining full study; those require a separate review.

Only after explicit live approval and validation of the distinct approved copy:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" --pull evaluate-openai-story-sufficiency --stage diagnose-validation --validation-diagnostic-review "$HOME/.local/state/master-openai/sufficiency-04-validation-diagnostic-approved.json" --execute-approved-validation-diagnostic
```

Other stage approvals cannot authorize this command. Labels, automatic retries,
reentry and chaining are rejected. Authentication completes before the lease;
cached credentials stop at 120 seconds remaining and never refresh under lease.
The model client disables SDK retries and uses a 60-second timeout.

## Grant and preserved state

Before session bookkeeping, the cloud root and every inspected entity/ETag must
match the exact inspection snapshot. Under the lease, reread the allocation,
old evaluation grant, renewal, historical recovery, both operations, attempts
and receipts. Any change stops the diagnostic.

A confirmed conditional transaction creates a one-use review-bound grant,
retains the original unresolved-attempt evidence, creates dispatched attempt 2
and advances the operation's attempt/epoch. It never reopens a prepared window:
the original pending pointer stays set. The original attempt, preceding row,
allocation, financial reservations and training quarantine remain unchanged.
Only ordinary session/request bookkeeping and these diagnostic records change.

Check captured ownership, attempt identity, token/approval expiry and receipt
absence again before the SDK call. A lost grant response causes zero SDK calls;
late receipts or stale owners block dispatch/publication. This is an as-of
receipt check, not a claim that a receipt cannot arrive after the last read.

## Outputs and interpretation

Private files under `jobs/diagnose-validation/` include:

- Exclusive submission/worker/diagnostic markers and safe authentication status.
- `numeric-response.json`: bounded SDK-parsed binary logprobs, before scoring.
- `response-summary.json`: safe structural summary, when numeric capture succeeds.
- `local-diagnostic.json`: local observation retained before cloud persistence.
- `diagnostic.json`: final evidence after confirmed diagnostic persistence/cleanup.
- `worker-status.json`, and `failure.json` if execution fails.

Numeric capture preserves types, exact numeric representations/float hex,
origins and duplicates. NaN/infinities are encoded as strings in strict JSON.
It excludes prompts, arbitrary token/output/error text and raw identifiers.
Persistence failures or oversized numeric evidence stop before scoring.
The unchanged response object goes to the unchanged scorer: no clipping,
tolerance, probability fallback or token remapping.

The cloud record uses a separate diagnostic key, **never a normal receipt**.
Even a valid response remains diagnostic-only: `study_response_accepted=false`,
`pending_retained=true`, `authorizes_continuation=false`. A successful worker
means the diagnostic was recorded, not that scoring or the pilot succeeded.
The new sample might not reproduce the original failure; it cannot recover
the original numeric value or establish its cause.

Lost writes and uncertain failures retain pending state, reservations and local
evidence. Do not delete markers, change labels or resubmit. There is no automatic
receipt adoption, reservation release, pending reset or further model request.
Any later accounting resolution, study-response acceptance or pilot continuation
requires a separate policy decision, implementation where needed and permission.

## Offline validation

```bash
python -m unittest discover -s Tasks/diagnose-openai-sufficiency-validation/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

Tests use fake SDK/conditional Storage clients, not Azure. They preserve the
original failed job, first row, attempt and financial state; cover numeric
capture before scoring, no retries, lost/conflicting writes, late receipts,
stale ownership, expiry, credit, transport headroom, replay and launcher gates.

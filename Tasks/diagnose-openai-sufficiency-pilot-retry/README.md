# One-sample failed-pilot diagnostic and capacity proposal

## Contents

- `pilot_diagnostic.py`: a private false-default review, one snapshot-bound
  diagnostic request, an offline capacity worksheet and the CLI.
- `tests/test_pilot_diagnostic.py`: fake SDK/Storage tests for retained state,
  numeric capture, one-use grants, faults, review expiry and capacity bounds.
- Existing sufficiency launcher: separate `diagnose-pilot-retry` stage with
  `--pilot-sample-review` and `--execute-approved-pilot-sample`.

All completed helpers, scientific data, requests, scorer and evaluation settings
are imported unchanged. No training, uploads, new deployment, repeated sampling,
study-score replacement, resolution or automatic continuation is added.

## Scope and evidence

Use the confirmed `inspect-pilot-retry` result, not a consumed old row-specific
diagnostic. The review binds its exact inspection review, local job/status/
authentication files, request hashes and authority snapshot. Expired historical
batch consent remains evidence only. Current inspection, model and Storage
permissions must still be valid.

Before any SDK call, the authority root and all inspected entity values/ETags
must match. The existing session reserves 100 Storage requests / one session.
A conditional transaction retains attempt 1 as unresolved, keeps its complete
operation reservation, and grants exactly attempt 2. Pending stays set. The grant
is create-only; a lost commit response or changed snapshot prevents dispatch.
Late attempt-1/2 receipts prevent a new request.

This is **one NEW sample**, possibly charged in addition to the original. It
cannot recover the original numeric value and may not reproduce the error.
At most one SDK invocation, `max_retries=0`, timeout 60 seconds, and no retry even
on HTTP429. ARM/Storage/model tokens are acquired before the lease (three
acquisitions, 60-second timeout each); cached tokens cannot refresh under lease.

Exact binary logprob type/value/float hex is saved before unchanged scoring.
No raw prompts, credentials, arbitrary token text or provider identifiers are
logged. Capture failure stops scoring. Diagnostic success means the observation
was recorded, **not** that the study row or pilot completed.

## Capacity proposal: no automatic expansion

The inspected run has 2,982,840 requests / 41 sessions remaining. The baseline
remaining schedule needs 3,002,920 / 43, before recovery work. Reserving 100
requests / one session each for this diagnostic, a possible separate resolution,
and a possible separate renewal requires an additional **20,380 requests and
5 sessions**:

| Field | Current | Proposed |
| --- | ---: | ---: |
| Maximum requests | 6,650,000 | 6,670,380 |
| Maximum sessions | 123 | 128 |
| Storage reserve | $5.30 | $5.30 |
| Total study cap | $100 | $100 |

At the retained reviewed rates, the proposed Storage worksheet is **$5.293709**,
inside $5.30. The conditional projected complete financial bound is unchanged at
$99.97937125; the grant rechecks this against the actual cloud allocation and
fresh credit. No prices, retention, per-session limits, scientific rows or
historical counters are reduced.

`capacity_proposal` is **a worksheet only**, with
`capacity_execution_approved: false`. This task has no capacity-renewal execution
path and does not install a cloud approval. The proposal assumes one successful
diagnostic and separately reviewed resolution/renewal, not extra failures,
inspections or repeated samples. It is not guaranteed sufficient after another
failure. If the diagnostic is invalid, stop and review the capability finding.

The diagnostic itself fits the existing allowance. Any later increase requires
separate explicit approval and confirmed pending-state resolution before the
existing renewal safeguards can permit it. Do not weaken the pending gate or
overwrite the installed Storage approval based on this worksheet.

## Commands

After merging and installing the code, create the private template **offline**:

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/diagnose-openai-sufficiency-pilot-retry/pilot_diagnostic.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --inspection-review "$HOME/.local/state/master-openai/sufficiency-04-pilot-retry-inspection-approved.json" --output "$HOME/.local/state/master-openai/sufficiency-04-pilot-retry-sample-template.json"
```

Review current credit/safety, possible duplicate charging, exact retained
operation/attempt bounds, 100 Storage requests / one session, three token
acquisitions and one account metadata check. Create a separate private approved
copy only after explicit one-sample consent. Do not extend the inspection's
expiry or edit historical approvals.

Submit exactly once after that approval:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency --stage diagnose-pilot-retry --pilot-sample-review "$HOME/.local/state/master-openai/sufficiency-04-pilot-retry-sample-approved.json" --execute-approved-pilot-sample
```

## Outputs and stopping

`jobs/diagnose-pilot-retry/` contains the one-use markers, authentication record,
`numeric-response.json`, `response-summary.json`, `local-diagnostic.json` and,
only after confirmed persistence/cleanup, `diagnostic.json`.

The authority stores the isolated diagnostic keyed by the exact failed operation
and attempt. It is not a normal receipt and cannot be adopted by ordinary
evaluation. Original attempt 1, pending state, reservations and quarantine remain.
`study_response_accepted`, `authorizes_continuation`, and `capacity_expanded`
remain false whether the new sample is valid or invalid.

Do not delete markers, retry, change labels, clamp scores or omit the row. A
valid sample still needs a separately approved acceptance policy and resolution;
this task implements neither. Then review the actual remaining capacity before
any separately approved numeric validation batch or full-study expansion.

## Offline validation

```bash
python -m unittest discover -s Tasks/diagnose-openai-sufficiency-pilot-retry/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

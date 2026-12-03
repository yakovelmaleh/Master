# Resolve the recorded pilot diagnostic after permission renewal

This isolated task accepts only the single, already-recorded diagnostic from
`diagnose-pilot-retry` after the pending-preserving permission renewal has
completed and its two candidate approvals have been installed.

It makes **zero model calls**. It is not a new sample, retry, selection by score,
permission to resume validation, or a claim that the original invalid numeric
value was recovered.

## Contents

- `pilot_resolution.py`: historical renewal/diagnostic audit, fresh false-default
  review, bounded conditional resolution, and report annotation.
- `tests/test_pilot_resolution.py`: actual mocked diagnostic/renewal/installation/
  resolution lifecycle, failure injection and numeric-evaluation cache reuse.
- Existing sufficiency launcher: distinct `resolve-pilot-retry` stage, one-use
  markers and review hash checks; `eval-report` adds the replacement annotation.

All scientific source and completed recovery/renewal helpers remain unchanged.
The existing numeric verifier and conservative accounting function are reused,
not copied or relaxed.

## Historical evidence versus current permission

Old diagnostic and renewal execution reviews remain immutable evidence even
when their execution deadlines have expired. They are not extended or reused
as live consent. The helper requires:

- Successful renewal submission/worker metadata, confirmed matching local/cloud-
  shaped result, authentication and local installation marker.
- Exact previous approval bytes, installed candidate bytes and receipt hashes.
- The unchanged renewal-bound diagnostic, numeric evidence and inspection files,
  frozen helper hashes and prepared-study provenance.
- The same installed pilot scope, model/rates, authority, reservations and limits.
- Valid current model/Storage/retention dates and a new resolution review whose
  own expiry cannot exceed any of them.

The live authority must contain the exact renewal receipt and old approval
values. The root epoch must still match that renewal before the resolution
session starts. Any intervening session or conflicting evidence stops execution;
do not edit a review or use a new label to bypass the failure.

## Exact acceptance policy and accounting

The only accepted sample is recorded attempt 2 for the captured failed request.
The unchanged scorer rechecks its stored binary numeric evidence offline.
No provider is contacted and no row, token or score is changed.

Original attempt 1 stays `UNRESOLVED`; its record, unresolved note and full
operation reservation stay unchanged. Reported diagnostic usage is accounted
at the unchanged rates alongside the conservative unresolved-attempt bound.
Actual accounting remains incomplete. No financial reservation is released.

For the current run, the worksheet is:

- Known diagnostic usage: $0.0005636.
- Original unresolved allowance: $0.000731.
- Combined accounted bound: $0.0012946.
- Full retained operation reservation: $0.002193.

The helper derives these values from the exact saved evidence; the documentation
is not authority. It also verifies current credit, cumulative pilot/full bounds,
and capacity for the entire remaining study after this one resolution session.
No new allocation, larger money cap or scope expansion is performed.

## Bounded transaction

One explicitly approved execution permits at most 100 Storage requests / one
session, two pre-lease token acquisitions with 60-second timeouts, and one account
metadata verification. Authentication is cached under the lease; the transport
has a hard request limit.

Validate the exact allocation, renewal receipts, pending operation, attempts,
diagnostic grant/result, original unresolved note and absence of normal receipts.
After reserving the session, recheck local review/evidence, ownership and all
entity values/ETags. One conditional transaction:

1. Accepts only the recorded response as the operation's cached result.
2. Marks attempt 2 succeeded and clears only that exact pending pointer.
3. Saves immutable resolution/accounting/report provenance.
4. Creates non-consumable receipt fences for attempts 1 and 2, so late receipts
   conflict atomically and cannot be adopted by the old reconciler.

Original records, all money counters, allocations, quarantine and previous
resolution history stay intact. A lost transaction response or failed local
result write is uncertain, never replayable. Successful completion authorizes
neither another sample nor a resumed batch.

## Operator process and commands

Use an isolated, pinned checkout of the reviewed merge, without pulling unrelated
changes into shared worker code. A fresh worktree contains the repository's
unconfigured `control_store.json`: deploy the existing cluster binding only
after verifying its bytes reproduce the frozen source hash and match the
historical authority. Do not modify source/provenance checks to bypass mismatch.

The examples assume the reviewed checkout is
`$HOME/Master-openai-pilot-resolution`. No live execution is authorized by this
README or by creating the template.

### Offline template

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master-openai-pilot-resolution/Tasks/resolve-openai-sufficiency-pilot-retry/pilot_resolution.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --renewal-review "$HOME/.local/state/master-openai/sufficiency-04-permission-renewal-approved.json" --output "$HOME/.local/state/master-openai/sufficiency-04-pilot-resolution-template.json"
```

Expected summary: `cloud_access: false`, `checks_default_false: true`.
Review the exact captured identity/accounting/capacity, current credit and safety
conditions. After explicit acceptance-policy and one-job consent, create a
separate private approved copy, preserving all historical files and the template.

### One separately approved Storage-only resolution

```bash
bash "$HOME/Master-openai-pilot-resolution/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency --stage resolve-pilot-retry --pilot-resolution-review "$HOME/.local/state/master-openai/sufficiency-04-pilot-resolution-approved.json" --execute-approved-pilot-resolution
```

Do not use `--pull`, a job label, or another stage's consent flag. Inspect the exact
submitted job and `jobs/resolve-pilot-retry/`: worker status, authentication,
`local-resolution.json`, confirmed `resolution.json`, or failure evidence.
Only a confirmed successful worker/result permits planning subsequent work.

## Reporting and continuation

The accepted cached result carries unresolved-attempt and resolution-review
provenance, which the existing numeric evaluator retains when writing the
complete batch. Offline tests exercise reuse of the accepted row and processing
of every remaining row; they do not authorize live continuation.

`eval-report` adds `pilot_retry_replacements` and its explicit limitation while
preserving earlier `validation_replacements`, metrics and row coverage. It pins
the annotation helper in the queued job and rejects incomplete resolution
evidence. Full validation, sealing, testing and reporting keep their existing
separate gates.

## Offline tests

```bash
python -m unittest discover -s Tasks/resolve-openai-sufficiency-pilot-retry/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

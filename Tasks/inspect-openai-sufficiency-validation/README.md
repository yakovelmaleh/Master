# Bounded validation-failure inspection

Inspect the exact failed `pilot-01` validation job using **Storage only**. This
does not run a model, repair a score, adopt a receipt or permit another sample.
Code/PR approval is not live inspection approval.

## Contents

- `inspect_validation.py`: offline private review, exact local evidence checks,
  cached pre-lease authentication and coherent bounded Storage snapshot.
- `tests/test_inspection.py`: real mocked two-row evaluation failure followed by
  inspection, including state preservation, races, lost writes and consent gates.

The standard sufficiency launcher adds `inspect-validation-failure`. No
scientific task-root or completed evaluation/diagnostic/recovery helper files
are modified. Existing failure evidence and review fingerprints stay intact.
The old smoke inspector is not used against validation.

## Exact supported failure

The helper requires the saved `eval-validate-pilot-01` job and its original private
evaluation review. It verifies the submitted job/worker IDs, script hash, review
hashes, start markers, failed statuses and `invalid_logprob` scoring diagnostic
after two SDK calls. A completed job result is incompatible.

Only these two saved response summaries are accepted, both attempt 1:

- `validation-Jira-20-text-0`: valid binary-class logprob summary.
- `validation-Jira-20-text-1`: invalid class logprob summary.

Both must describe a single binary token, the expected model and valid token
usage. Their request hashes must match the actual first two frozen validation
prompts. The prompts and labels are never sent anywhere by this inspector.
No tokenizer download, API call or new preparation is required.

## Offline review template

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/inspect-openai-sufficiency-validation/inspect_validation.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --evaluation-review "$HOME/.local/state/master-openai/sufficiency-04-pilot-01-approved.json" --output "$HOME/.local/state/master-openai/sufficiency-04-validation-inspection-template.json"
```

The template constructs no cloud clients. It binds all local evidence hashes,
the original evaluation review, current authority/Storage approval and helper
implementations. Checks default false, credit defaults to zero and expiry is
blank. Preserve the template; use a distinct approved copy after review.

Review stopped workers, the exact failed operation, current credit and coverage,
retained uncertainty/reservations and the Storage-only scope. The new expiry
cannot exceed the existing evaluation, model, Storage or retention approvals.
If existing approvals have expired or changed, stop for a separately reviewed
process; do not edit the old evaluation approval or failure evidence to bypass
the checks.

## Separately approved execution

One invocation permits:

- At most **100 Storage requests in one session**, enforced by a hard budget.
- One Storage-account metadata verification, separate from that data-plane cap.
- Two pre-lease CLI token acquisitions, each with a 60-second timeout.
- **Zero model calls**, no model allocation and no automatic next stage.

Use the existing approved account/authority. Authentication reuses the existing
bounded cache-only helper: initially more than 300 seconds of token validity,
no refresh during the lease, and stop at 120 seconds remaining.

Only after obtaining separate live consent and creating/validating the private
approved copy:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" --pull evaluate-openai-story-sufficiency --stage inspect-validation-failure --validation-inspection-review "$HOME/.local/state/master-openai/sufficiency-04-validation-inspection-approved.json" --execute-approved-validation-inspection
```

The old inspection/evaluation consent flags do not authorize this stage. Job
labels, automatic retries and stage chaining are not supported.

## Snapshot and preserved state

Under the existing lease/ETag coordination, verify:

- Pending points to the exact failed row, still dispatched with no accepted result.
- The original failed evaluation grant, both operation/attempt identities and their
  captured owner epoch match the reviewed job.
- The first row has matching committed operation, attempt and receipt evidence.
- Any failed-row receipt matches the request identity; its presence is reported,
  **not** validated as an acceptable score or adopted.
- The pilot allocation, installed renewal and historical recovery/quarantine
  evidence remain consistent.

Every inspected entity, including receipts that can arrive without changing
the root, is reread with its ETag. Root revision and lease ownership must remain
consistent; changed local evidence or expired approval also stops publication.
This is an as-of snapshot, not proof that a receipt cannot arrive afterward.

Only normal session bookkeeping changes: the root ownership epoch and reservation
of one session/all 100 requests. No financial reservation is reduced or reset.
No operation, attempt, receipt, grant, scientific artifact, pending pointer,
training quarantine or historical recovery record is changed.

Outputs in `jobs/inspect-validation-failure/` include exclusive start/worker
markers, safe authentication/failure diagnostics, `inspection.json` and worker
status. The snapshot contains numeric counters, status flags and entity hashes,
not prompts, raw receipts, scores, resource IDs or private approval contents.
`allocation_used_usd` is the ledger's accumulated operation-bound allocation,
not a complete provider bill. `actual_complete` and `authorizes_continuation`
remain false.

Do not delete markers or repeat the command after an ambiguous failure. A lost
session-commit response can still consume the full request/session reservation.
Local markers prevent accidental reentry; copying the run or changing paths
does not grant another inspection.

This cannot recover the invalid numeric logprob from the old response summaries.
Any receipt resolution, new instrumented diagnostic sample or continuation needs
its own separate policy review and execution permission.

## Offline validation

```bash
python -m unittest discover -s Tasks/inspect-openai-sufficiency-validation/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

Tests use fake SDK/conditional Storage clients; no Azure requests are made.

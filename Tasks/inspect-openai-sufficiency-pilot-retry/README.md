# Failed pilot inspection and numeric capture

This task adds two **separately approved** stages. It does not repair scores,
retry the failed row, accept replacement samples, resolve pending operations,
extend budgets or finish the study automatically.

## Contents

- `pilot_failure.py`: offline historical-evidence validation, fresh inspection
  reviews, a bounded Storage-only inspector, and the shared CLI.
- `numeric_evaluation.py`: an opt-in single validation batch using the frozen
  evaluator with exact binary logprob capture before scoring.
- `tests/test_pilot_failure.py`: mocked authority, failure, capture and execution
  regressions. No Azure access.
- The existing sufficiency launcher exposes both stages with distinct consent.

Completed helpers and scientific source remain unchanged. The inspector is not
the consumed `inspect-validation-failure` job. Numeric evaluation is not the old
`eval-validate` path; use the explicit new stage when separately authorized.

## Why the pilot stopped

The frozen scorer rejects positive or nonfinite class log probabilities. The
ordinary evaluation logger saves flags but not numeric values. Its summaries
cannot distinguish a tiny positive number from NaN or infinity. A new response
cannot recover the historical numeric value or guarantee reproduction.

Existing special one-shot diagnostics captured numbers, but ordinary evaluation
did not use that adapter. This task wires capture into an actual opt-in validation
execution path. It leaves scoring, prompts, model, data, retries and metrics intact.

## 1. Inspect the failed pilot, without model requests

After merging and installing the code, generate the private review offline:

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/inspect-openai-sufficiency-pilot-retry/pilot_failure.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --stage inspect-pilot-retry --historical-review "$HOME/.local/state/master-openai/sufficiency-04-pilot-02-approved.json" --output "$HOME/.local/state/master-openai/sufficiency-04-pilot-retry-inspection-template.json"
```

The old batch review may be expired: it is **evidence, not current permission**.
Its exact bytes, fixed parameters, saved review hash, source/helper hashes,
submission, worker, response identities and cloud job grant are verified.
The installed model and Storage approvals must still be valid and unchanged.
Never edit or extend the historical review to make inspection work.

Create a separate approved copy only after reviewing fresh credit, workers,
the exact failed operation and these limits:

- Zero model requests, no reconciliation or pending/reservation changes.
- At most 100 Storage requests / one session, one account metadata check.
- Two pre-lease token acquisitions, 60-second timeout each; cached tokens under
  the lease. Expiry cannot exceed current model/Storage/retention approvals.

Then submit **once**, not as part of the template command:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency --stage inspect-pilot-retry --pilot-diagnostics-review "$HOME/.local/state/master-openai/sufficiency-04-pilot-retry-inspection-approved.json" --execute-approved-pilot-diagnostics
```

Under the lease, the inspector checks the exact failed dispatched attempt and its
immediate predecessor's committed result, current allocation, old job grant,
installed renewal and retained quarantine/recovery. It rereads entities/ETags and
the root to reject races. Only standard session/request bookkeeping changes.
A receipt is reported, not consumed. Pending and every reservation stay intact.

`jobs/inspect-pilot-retry/result.json` contains identity hashes, receipt presence,
remaining request/session capacity, conservative schedule shortfall and retained
financial bounds. The baseline schedule excludes completed smoke, not unverified
pilot work, and **does not include additional recovery jobs**. It is not approval
or a promise that the rest fits. Any capacity expansion needs a separate review.
This fixed stage has a one-use marker; failures or uncertain output require
investigation, not marker removal or another invocation.

## 2. Numeric capture on future approved validation batches

**This cannot run while the current failed operation is pending.** Inspection
does not authorize this stage. Resolution or a new diagnostic sample still
requires separately designed/reviewed action. There is no failed-row replay here.

When authority is safe and a new batch is explicitly approved:

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/inspect-openai-sufficiency-pilot-retry/pilot_failure.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --stage numeric-validate --job-label numeric-01 --output "$HOME/.local/state/master-openai/sufficiency-04-numeric-01-template.json"
```

The review wraps the original false-default evaluation review and adds exact
helper hashes plus `numeric_capture_approved: false`. Approval must explicitly
cover both the existing batch checks and numeric capture. Standard 400-row /
1,200-attempt limits remain (only verified HTTP429 retries, max three attempts),
with the unchanged per-batch Storage envelope. No extra Storage reads are added
for numeric capture: request identity is captured from `begin`, and the attempt
number only after the confirmed original `dispatch` transaction.

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency --stage numeric-validate --job-label numeric-01 --pilot-diagnostics-review "$HOME/.local/state/master-openai/sufficiency-04-numeric-01-approved.json" --execute-approved-pilot-diagnostics
```

The execution path calls the unchanged evaluator and scorer, using the existing
pre-lease auth pattern and one-use cloud grant. The numeric policy hash is in that
grant. Before the response reaches scoring, binary logprob values are saved with
type, category, exact float representation/hex, origin and captured attempt.
NaN/infinities use strings in strict JSON. No raw prompts, nonbinary token text,
provider IDs or credentials are recorded. Capture failure stops before scoring;
an invalid score still stops the batch, preserves pending and never auto-retries.
Valid scores and paired metrics are unchanged. Existing saved results are reused.

Outputs in `jobs/numeric-validate-<label>/`:

- `numeric-responses/<operation>-<attempt>.json`: exact bounded numeric evidence.
- `responses/`: original sanitized summaries, still emitted by the frozen adapter.
- `local-result.json`, `result.json`: confirmed completion and policy binding.
- Existing one-use and worker markers, plus failure/diagnostic evidence.

Old and new stages share the same authoritative evaluation label namespace;
changing the local directory or stage cannot replay a consumed label. Neither
stage chains another job. This task supplies no automatic model allocation,
full expansion, final testing, deployment, training or upload path.

## Offline checks

```bash
python -m unittest discover -s Tasks/inspect-openai-sufficiency-pilot-retry/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

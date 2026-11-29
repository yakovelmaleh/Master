# Verified remaining-work capacity for sufficiency completion

This task addresses the control-plane capacity check, not model/data/scoring
settings. It preserves the existing request cap, Storage reserve, total cap,
historical reservations and all already-consumed request/session counters.
Implementation approval is not permission to execute either stage.

## Contents

- `completion.py`: false-default private stage reviews, session-only renewal,
  checkpoint-aware full preflight and one-use CLI.
- `tests/test_completion.py`: actual mocked resolution/pilot/preflight flow,
  counter preservation, cache verification, lost writes and capacity failures.
- Existing sufficiency launcher: distinct `renew-sessions` and
  `remaining-preflight` stages, each with separate review/consent.

Completed scientific/evaluation/recovery/resolution helpers are imported
read-only. The new ledger subclass changes only the full-preflight *future*
capacity check. It does not refund historical usage or shrink model allocations.

## Why this fits

The reviewed run has 3,056,800 requests and 41 sessions left after resolution.
All remaining 400-row evaluation batches, full preflight, sealing and final report
need 3,002,920 requests across 43 sessions. No extra terminal scope-check calls
are necessary: inspect each saved batch/cell completion and then advance through
the separately approved stages. Do not omit validation, test, seal or final report.

A 100-request/one-session renewal adding exactly three allowed sessions leaves
3,056,700 requests and 43 sessions. The 6,650,000 cumulative request cap, $5.30
Storage reserve, $100 total cap and protected credit remain unchanged. This
does not create extra inference allowance or guarantee success if more jobs fail.
These counts describe the reviewed snapshot; cloud state is revalidated.

The old full-preflight gate checks its whole original envelope even after smoke
and pilot have completed. This task subtracts those future jobs **only after**
verifying matching completed artifacts and exact frozen pilot batch coverage.
It never subtracts their historical reservations/counters. All other validation
cells, all test cells, seal and final report remain in the required envelope.

## 1. Session-only renewal

Generate a private template offline after this PR is merged and installed:

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/complete-openai-sufficiency/completion.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --stage renew-sessions --output "$HOME/.local/state/master-openai/sufficiency-04-session-renewal-template.json"
```

Review current credit, stopped OpenAI workers, unchanged pricing/privacy/retention,
the three-session extension and exact retained request/money limits. Expiry cannot
exceed existing approvals. Keep the template and create a distinct approved copy
outside the run only after explicit approval.

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency --stage renew-sessions --completion-review "$HOME/.local/state/master-openai/sufficiency-04-session-renewal-approved.json" --execute-approved-completion
```

This allows zero predictions, at most 100 Storage requests/one session, one
account metadata check and two pre-lease token acquisitions with the existing
60-second timeout/cache-only credential behavior. It verifies the exact confirmed
validation resolution in cloud Storage, its owner epoch, remaining counters and
absence of new pending/breached/deployment state before changing anything.

The conditional transaction changes only `max_sessions` (+3), ordinary session/
request bookkeeping, the renewal receipt and an immutable policy record. No request limit, rate, reserve,
retention, operation, allocation or quarantine is reduced or reset.

Outputs under `jobs/renew-sessions/` include `new-cloud-approval.json`,
`local-result.json`, `result.json`, safe status/failure diagnostics and markers.
After confirmed cloud success, separately verify the candidate's hash against
the receipt, preserve the old private `cloud-approval.json`, then install the
exact candidate there. The worker **does not install it automatically**.
Do not install anything after an ambiguous failure.

## 2. Finish the pilot

Use the existing reviewed `eval-validate` jobs, one batch per stage/label, with
separate approval. Reuse the resolved row and preserve all rows and normal retry
rules. Do not rerun smoke or prepare data again. Review both completed pilot cells.

## 3. Remaining-work full preflight

Create the existing separate full-scope **model approval** only after reviewing
the pilot, current credit and complete financial bound. This task does not grant
that approval. Then generate a separate preflight job review:

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/complete-openai-sufficiency/completion.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --stage remaining-preflight --model-approval /absolute/private/full-model-approved.json --output "$HOME/.local/state/master-openai/sufficiency-04-remaining-preflight-template.json"
```

After review and explicit consent:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency --stage remaining-preflight --completion-review "$HOME/.local/state/master-openai/sufficiency-04-remaining-preflight-approved.json" --execute-approved-completion
```

This uses the unchanged preflight request envelope (currently 1,000 Storage
requests/one session), three pre-lease token acquisitions, existing read-only
account/deployment/model metadata checks and **zero predictions**. SDK retries
remain disabled and the model token cannot refresh under the lease.

Before deducting future smoke/pilot jobs, verify:

- Cloud smoke artifact equals the local completed record and current study.
- Both pilot cell artifacts equal local records with the frozen model,
  deployment and demonstration identities.
- Every pilot batch has a cloud marker and matching private checksum.
- Batch starts, sizes, row IDs and labels match the complete frozen partition;
  concatenated batches equal the completed cell score cache.

Missing or altered evidence stops before metadata requests and allocation.
The remaining envelope must fit current counters *after* this session's own
reservation. Normal authorization still checks all original monetary limits.
The one-use grant binds the new policy review; `result.json` records exact
deductions and their artifact hashes. No validation/test predictions run here.

## 4. Complete the original study

Continue via separately approved existing `eval-validate` batches for the other
cells, then `eval-seal`, all `eval-test` batches and `eval-report`. Do not submit
redundant scope-check/report jobs or rerun full preflight. The standard report
launcher retains the recorded-response replacement annotation.

No stage chains automatically. Lost commits, local persistence failures,
insufficient capacity or unexpected model errors require review, not replay.
Keep original reviews and markers. Do not pull or alter frozen helpers mid-run.

## Offline validation

```bash
python -m unittest discover -s Tasks/complete-openai-sufficiency/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

Tests use fake SDK/Storage clients and never call Azure or submit cluster jobs.

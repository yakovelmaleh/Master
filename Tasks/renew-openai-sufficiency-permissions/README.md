# Pending-preserving permission renewal

The experiment's private model/Storage permissions and retention expired while
the recorded diagnostic was still pending. Do not edit their old expiry fields,
rerun the diagnostic, delete evidence, or use ordinary renewal to bypass pending.
There is no Azure Portal expiry switch to change.

## Contents

- `renew_permissions.py`: historical evidence validation, fresh false-default
  renewal review, one bounded Storage-only transaction, separate local installer.
- `tests/test_renew_permissions.py`: expired-permission lifecycle, preserved
  state, faults, credit/retention gates and restartable local installation.
- Existing sufficiency launcher: `renew-expired-permissions`, with its own review
  and execution flag. No other stage or installation is chained.

No scientific source or completed helper is modified. This task does not accept
the diagnostic as a study result or implement its pending-state resolution.

## What the new permission covers

The proposed deadline is December 10, 2026 at 22:00 UTC (midnight at the start
of December 11 in Israel). All live fields/checks remain false/empty until the
operator supplies fresh explicit approval.

The confirmed diagnostic and its earlier private reviews are historical
evidence only. Their original hashes, request/attempt identity, frozen sources,
numeric evidence and unchanged scorer are checked without treating expired
permission as current authority. Model/Storage validators apply to the new,
narrowly derived candidates before any network access.

One separately approved job permits:

- Zero model requests; one account metadata check.
- Two pre-lease token acquisitions with 60-second timeouts.
- At most 100 Storage requests / one session.
- Extension of the same **pilot** model permission and Storage/retention deadline.
- The previously proposed maximums: 6,670,380 requests / 128 sessions, an increase
  of 20,380 requests / 5 sessions. No per-session limit, rate or money cap changes.

The request-cost worksheet remains $5.293709 inside the unchanged $5.30 Storage
reserve; total cap remains $100. **Extended retention needs fresh verification
that the existing capacity/transfer monetary allowances still cover it.** The
worksheet alone does not prove retained data size or offer-specific coverage.
If those allowances are insufficient, stop for a new plan rather than marking
the check true or silently increasing money bounds.

The immutable review binds new expiry, exact limits, current credit and all
evidence. Candidate model approval changes only expiry/current credit; its
scope, model, rates and request identity stay unchanged. Storage changes only
the reviewed expiry/retention, cumulative request/session bounds, current-credit
field and previous-plan hash.

## Authority safeguards

Acquire the lease only after authentication/account verification. Validate the
current root, retained quarantine, exact pending operation, attempts, grant,
diagnostic, unresolved note, previous renewal, and absence of late receipts.
The root epoch must still match the successful diagnostic. Recheck all relevant
entity values/ETags and original local evidence before a bounded transaction.

An expired `Ledger.session()` is **not** used to authorize access or extend
retention. A fresh permission review authorizes this single direct transaction,
under the existing lease and ETag contract. Renew the lease once before commit;
stop if the lease-held pre-commit work took 40 seconds or longer.

Atomically update only root permission/session bookkeeping, the same allocation's
approval/authorization metadata, and create immutable renewal receipts. Keep all
model reservations/usage, original attempts, diagnostic, pending pointer,
quarantine and historical recovery untouched. No new allocation is created.
The complete study plus one possible separate resolution must still fit.

A lost commit/cleanup/local-write result stops. Never repeat the cloud command
or infer success from candidate files. The original approvals are preserved
byte-for-byte locally and as values in the cloud renewal record.

## Operator commands

### 1. Install the reviewed code, then generate an offline template

Use an approved checkout containing the merged PR. Do not blindly pull unrelated
changes into a shared checkout or alter another session's work. The commands
below assume that checkout is `$HOME/Master`; substitute its actual path if an
isolated checkout was chosen. No cloud command is needed to make the template:

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/renew-openai-sufficiency-permissions/renew_permissions.py" template --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --diagnostic-review "$HOME/.local/state/master-openai/sufficiency-04-pilot-retry-sample-approved.json" --deadline 2026-12-10T22:00:00Z --output "$HOME/.local/state/master-openai/sufficiency-04-permission-renewal-template.json"
```

Expected summary: `cloud_access: false`, `checks_default_false: true`. Keep that
template and all old approvals. Review fresh credit/protection, extended
retention cost coverage, exact pending evidence, new cumulative limits and
deadline. Create a **separate private approved copy** only after explicit
permission, using its own execution expiry no later than the requested deadline.

### 2. Submit the approved Storage-only job once

Only after the previous review and explicit live consent:

```bash
bash "$HOME/Master/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency --stage renew-expired-permissions --permission-renewal-review "$HOME/.local/state/master-openai/sufficiency-04-permission-renewal-approved.json" --execute-approved-permission-renewal
```

Read the exact submitted job's scheduler result and saved worker/result files.
`jobs/renew-expired-permissions/` contains old approval backups, new candidates,
authentication, `local-result.json`, and confirmed `result.json`.
Neither model requests nor local approval installation happen automatically.

### 3. Install confirmed candidates separately, without cloud calls

Only after successful worker status and reviewed matching receipt/candidate
hashes, obtain separate local-install consent:

```bash
"$HOME/.conda/envs/master-openai/bin/python" "$HOME/Master/Tasks/renew-openai-sufficiency-permissions/renew_permissions.py" install --root "$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04" --review "$HOME/.local/state/master-openai/sufficiency-04-permission-renewal-approved.json" --install-approved-renewal
```

The installer checks both original byte hashes and confirmed candidate hashes.
Each file is replaced atomically; the two files are not one filesystem
transaction. If interrupted between them, ordinary authority checks fail closed.
Rerunning **only this local installer** may complete the exact recorded candidates;
it refuses any different current file. It never repeats cloud renewal. Old
backups remain in the job directory and `installation.json` records completion.

## What remains blocked

Pending is still set. The recorded diagnostic has **not** been accepted into the
study. Old historical validators cannot simply be rerun against overwritten
current paths; the old approval bytes are preserved for a separately reviewed
resolution implementation that understands renewed permission provenance.

Next requires explicit recorded-response acceptance policy, a conditional
Storage-only resolution, then separate numeric validation consent. No new
diagnostic sample, full expansion, testing or replay is authorized by renewal.

## Offline checks

```bash
python -m unittest discover -s Tasks/renew-openai-sufficiency-permissions/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

# Finish cached OpenAI sufficiency validation

This task repairs fresh-process runner binding and finishes **one already-scored
canonical-v2 pilot validation cell**, without resampling or changing science.
It does not authorize deployment, cloud access, local installation, or another
model job. Every live operation still needs a fresh, separately reviewed grant.

## Why a separate task

The shared frozen `prompt_inference.batch_scores` lazily imports `score_request`
from the top-level module `run_experiment`. In the canonical CLI process that name
can resolve to the sufficiency runner instead of the original training-task
runner. The failure occurs after saving all batch scores and their cloud batch
artifact, while assembling the cell's validation result. Shared test fixtures
had already imported the correct module, hiding the clean-process collision.

Merely retrying the canonical job is not sufficient: its cached-completion
branch returns a different result shape from the frozen canonical wrapper's
required batch contract. Do not retry the failed job or change its label.

All deployed canonical/v1 helpers and original scientific Python remain
unchanged. This task contains:

| File | Purpose |
| --- | --- |
| `runner_binding.py` | Load the exact fingerprinted original runner under its required module name; reject an incompatible existing import. |
| `bound_scoring.py` | Validate canonical consent and queued binding hash, save a create-only binding marker, then invoke the unchanged canonical CLI. |
| `cached_completion.py` | Offline evidence review, conditional zero-model completion, and separate receipt-verified local installation. |
| `tests/` | Clean-process import regression and fake-transport completion, races, failures, installation, and continuation tests. |

The sufficiency cluster launcher routes future canonical scientific jobs through
`bound_scoring.py`. It pins `runner_binding_sha256` separately from the unchanged
canonical review, verifies it before dispatch, and requires the exact startup
marker before reporting success. Canonical policy activation is not rerouted.

## Completion invariants

The offline template verifies the historical failed review, exact worker/script
markers and saved ImportError, installed v2 policy, frozen row/label order, full
single-batch score coverage, canonical serialized bytes, and all new numeric
captures/adjustments/summaries. Captures must be one contiguous final suffix,
attempt one, and one epoch. Historical expiry is evidence, not fresh permission.

Live completion is bounded to **100 Storage requests, one session, two
pre-lease token acquisitions, and zero model calls**, with the existing bounded
authentication/account-verification path. No OpenAI client is constructed;
the completion ledger explicitly forbids model begin/dispatch.

Before and under the existing lease/ETag fence, it requires the exact historical
cloud grant/epoch, full batch hash and coverage, pilot allocation, retained v2/v1
authority and quarantine, no pending operation/breach/deployment, and no existing
cell/seal/completion receipt. An intervening epoch blocks this path.

The candidate adds **one cumulative Storage session only**. Requests, prices,
money reserves, access/retention deadlines, scientific scope and historical
reservations do not change. The full remaining schedule is checked against
actual counters and current reviewed credit; only this completed cell's future
prediction batch is deducted. Other completed work is not assumed away.

The conditional transaction creates the validation artifact and a create-only
`sufficiency-cached-completion:<run>` receipt while installing the session-only
cloud plan. It retains the old job grant, batch marker, attempts, allocations,
scores, uncertainty, and all monetary reservations. Thresholds and metrics use
the same shared functions as the frozen completer. No test-set scoring occurs.

## Reviewed workflow

Use an isolated checkout pinned to a verified merged commit. Preserve the exact
existing deployment binding using the full frozen-signature/authority check;
never bypass provenance guards or edit deployed source to match a hash.
The following variables are illustrative; review paths stay outside the run:

```bash
PYTHON="$HOME/.conda/envs/master-openai/bin/python"
REPO="/absolute/path/to/pinned-checkout"
RUN="$HOME/master-openai/openai-sufficiency-runs/openai-sufficiency-04"
FAILED="$HOME/.local/state/master-openai/sufficiency-04-canonical-pilot-05-approved.json"
TEMPLATE="$HOME/.local/state/master-openai/sufficiency-04-cached-completion-template.json"
REVIEW="$HOME/.local/state/master-openai/sufficiency-04-cached-completion-approved.json"
```

Generate a **false-default offline** template; this makes no cloud calls:

```bash
"$PYTHON" "$REPO/Tasks/finish-openai-sufficiency-validation/cached_completion.py" template \
  --root "$RUN" --failed-review "$FAILED" --output "$TEMPLATE"
```

Review the exact evidence and session-only proposal. Obtain fresh credit/safety
confirmation, a bounded expiry, and explicit consent for **one** completion.
Preserve the template and historical review; create a distinct private approved
copy and validate it with `cached_completion.validate_review` before submission.
Do not treat any old pilot permission or PR approval as this grant.

Only after that consent, submit once through the standard launcher (no `--pull`
on the pinned checkout, no job label, and no stage chaining):

```bash
bash "$REPO/Tasks/run_cluster_task.sh" evaluate-openai-story-sufficiency \
  --stage finish-cached-validation \
  --cached-completion-review "$REVIEW" --execute-approved-cached-completion
```

After confirming successful scheduler, worker and matching local receipt evidence,
obtain **separate local-only installation consent**, then:

```bash
"$PYTHON" "$REPO/Tasks/finish-openai-sufficiency-validation/cached_completion.py" install \
  --root "$RUN" --review "$REVIEW" --install-approved-completion
```

Installation validates the review, helper, failed-job evidence, policy, candidates,
original batch, successful worker, and confirmed receipt. It installs the cell
scores/validation result and Storage candidate, preserving the old approval.
Identical partial installation can resume using the same receipt without cloud
access; conflicting local outputs or markers stop. Later canonical batches,
full allocation, seal, testing and reporting still require separate approval.

## Outputs and failures

`jobs/finish-cached-validation/` retains submission/worker/start evidence,
`previous-cloud-approval.json`, `new-cloud-approval.json`, `cell-scores.json`,
`cell-validation.json`, confirmed `local-result.json` and `result.json`, and
the separate local `installation.json`. Failures preserve `failure.json` and all
partial evidence. No canonical cell outputs or local Storage approval are changed
by the live completion command itself.

Lost commit responses or missing local confirmation are **not** retry permission.
Keep every marker and reservation; do not install unconfirmed candidates, delete
evidence, change labels, or rerun to obtain a new response. Current authority or
capacity mismatches require a separately scoped review. This tool deliberately
does not reconstruct a missing batch cache or recover arbitrary failed jobs.

## Offline validation

Use the existing scientific Python environment; no cloud credentials or SDK
requests are needed:

```bash
python -m unittest discover -s Tasks/finish-openai-sufficiency-validation/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
python -m unittest discover -s Tasks/canonicalize-openai-sufficiency-scoring/tests -q
```

The import tests run in independent network-blocked Python processes without
shared fixture imports. The completion fixture runs the real canonical evaluator
until the real import failure, then checks exact reuse against the frozen
completer, zero model calls, all old authority rows/reservations, transport bounds,
stale/racing/lost-response cases, and separately reviewed subsequent stages.

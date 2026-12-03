# Canonical top-logprob sufficiency scoring

This isolated, experimental v2 amendment follows
`amend-openai-sufficiency-scoring`. It does not modify that deployed helper,
the original scorer, prompts, snapshot, partitions, metrics, or earlier tasks.
It adds no training, upload, new diagnostic sample, or automatic continuation.
Code/PR approval is **not** live execution permission.

## Policy and contents

- `canonical_policy.py`: both binary weights must come from the same
  `top_logprobs` list. Conflicting same-label top-list entries always stop.
  The generated label must match the output and have a matching top-list entry.
  Every original binary value must be finite numeric (not bool/string) and
  at most `0.0001`. The absolute generated/matching-top discrepancy must be
  at most `0.0001`; larger differences stop without retries or averaging.
  A copy replaces the generated weight with the canonical top weight, then
  applies the frozen v1 common-offset normalization and original scorer.
  Original SDK-parsed numeric evidence is saved first and never overwritten.
  Annotations distinguish generated-value replacement from positive offset.
- `canonical_activation.py`: audits the failed **v1 amended validation** job,
  bounded contiguous captures, reconstructed frozen requests, earlier adjustment
  and summary files, and the unique final duplicate-conflict response.
  Earlier captured scores must remain identical under v2. Expired historical
  job consent is evidence only; current installed permissions and a new review
  must be valid. The separately approved Storage-only activation verifies the
  exact cloud grant, epoch, pending operation, attempt, allocation, absent
  receipt and absent seal before accepting only the saved response.
- `canonical_runtime.py`: v2 authority and separately reviewed preflight,
  validation, seal, test, and report. Prior cached results keep their original
  provenance; all new validation and test responses use the same v2 policy.
- `canonical_scoring.py`: offline false-default templates, explicit one-use
  execution, and separate receipt-verified local-only installation.
- `tests/`: numerical boundaries, mocked atomic transport/authority failures,
  conservative capacity, bounded retries, and the eight-cell lifecycle.

For the observed generated `0` value `-0.06194877624511719`, top `0` value
`-0.06195068359375`, and top `1` value `-2.81195068359375`, the discrepancy is
`1.9073486328125e-06` and the canonical score is `0.06008665017400762`.
This is a normalized binary weight, not calibrated event probability.
Neither tolerance is provider-supported, and this policy does **not** prove
a provider rounding defect.

## Authority, accounting, and failure handling

Activation reserves at most **100 Storage requests / one session / two
pre-lease token acquisitions / zero model calls**, plus account metadata
verification as in the existing authenticated helper. Each token acquisition
is bounded to 60 seconds; no token refresh happens under the lease.

The candidate adds **two sessions only**: activation and replacement of the
failed batch. Request and monetary caps, rates, retention, prior allocations,
attempts and every historical reservation stay unchanged. Current credit and
the complete remaining schedule must fit before the conditional acceptance.
The exact-batch request formula and three-attempt verified-429-only ceiling
are reused, not reduced to measured actual usage. No capacity is refunded.
The fixed startup allowance includes the additional predecessor check; mocked
maximum-retry transport tests also cover the unchanged per-row allowance.

The new root schema `azure-table-control-sufficiency-canonical-v2` fences both
original and v1 runners. The v1 root pointer and `sufficiency-amendment:<run>`
row remain unchanged. The new record embeds the predecessor and binds a new
manifest. Every root check verifies the current record, predecessor pointer,
and training/recovery history; the retained immutable predecessor row is also
verified once under each command lease. A lease/epoch change fences the worker.

Acceptance atomically clears only the reviewed pending pointer, records the
exact saved score and reported usage, and creates a non-consumable receipt
fence. The original attempt and reservation are preserved; `actual_complete`
stays false. No provider request ID or normal provider receipt is fabricated.
Late receipts, changed ownership, insufficient capacity, lost commit responses,
or missing local confirmation stop; they do not authorize replay.

Installation preserves both old Storage and old policy values in the activation
directory, checks the exact successful worker/submission/review/receipt chain,
and installs only the confirmed candidates. Partial local installation can be
finished from that same receipt without cloud access. It cannot recover an
unconfirmed cloud activation or authorize another inference job.

## Commands and review sequence

Run from the separately pinned, merged checkout with the existing environment.
Keep reviews outside the run, private and separate from historical approvals.
The placeholders below are operator-reviewed paths, not preapproved values.

Create an **offline** activation template:

```bash
python Tasks/canonicalize-openai-sufficiency-scoring/canonical_scoring.py template \
  --root /private/run \
  --stage canonicalize-scoring \
  --failed-review /private/amended-pilot-approved.json \
  --output /private/canonical-activation-template.json
```

Review the exact evidence, proposed session change, unchanged bounds, current
credit, stopped workers, safety checks, and fresh expiry. Only after separate
explicit consent, validate a distinct approved copy and submit **once**:

```bash
bash Tasks/run_cluster_task.sh evaluate-openai-story-sufficiency \
  --stage canonicalize-scoring --storage /private/storage --run-id RUN_ID \
  --canonical-review /private/canonical-activation-approved.json \
  --execute-approved-canonical
```

Do not use `--pull` with a pinned checkout. Do not remove markers or change
labels to replay a failed job. Confirm the saved successful result before
separately approving local installation:

```bash
python Tasks/canonicalize-openai-sufficiency-scoring/canonical_scoring.py install \
  --root /private/run --review /private/canonical-activation-approved.json \
  --install-approved-canonical
```

Generate a new offline review for one exact remaining batch:

```bash
python Tasks/canonicalize-openai-sufficiency-scoring/canonical_scoring.py template \
  --root /private/run --stage canonical-validate --job-label UNIQUE_LABEL \
  --cell Jira-20-text --start 0 --output /private/canonical-batch-template.json
```

The template obtains the row count from frozen preparation, not the operator.
Approve both its outer policy flag and its nested fresh evaluation checks.
Submit only that reviewed job with `--stage canonical-validate`,
`--job-label UNIQUE_LABEL`, `--canonical-review APPROVED_PATH`, and
`--execute-approved-canonical`. The launcher pins helper and review hashes and
never chains stages.

Other stage names are `canonical-preflight`, `canonical-seal`,
`canonical-test`, and `canonical-report`, each requiring a unique label and
separate review. Preflight alone takes `--approval /private/full-model-review.json`
and requires completed pilot evidence; final test requires a v2-bound seal.
Test templates require the exact `--cell` and `--start`, like validation.

## Outputs and offline checks

`jobs/canonicalize-scoring/` holds candidates, both preserved predecessors,
`local-result.json`, `result.json`, and the local installation marker.
Each scientific job has its own `jobs/canonical-STAGE-LABEL/` directory with
original `numeric-responses/`, distinct `adjustments/`, normal `responses/`,
one-use markers, and success/failure evidence. A scoring rejection additionally
writes `canonical-policy-failure.json` to distinguish a local policy failure
from the inherited generic SDK-phase diagnostic.

The existing scientific report retains both earlier diagnostic replacement
annotations and v1/v2 policy lineage. It links `numeric-adjustments.json` by
count/hash and explicitly states the experimental tolerances and historical
cached-result provenance. Coverage and metrics stay unchanged.

```bash
python -m unittest discover -s Tasks/canonicalize-openai-sufficiency-scoring/tests -q
python -m unittest discover -s Tasks/amend-openai-sufficiency-scoring/tests -q
python -m unittest discover -s Tasks/evaluate-openai-story-sufficiency/tests -q
```

These are offline mocked checks, not evidence of live service behavior.
No cluster deployment, activation, installation, or further model request is
authorized by creating this task or its PR.

# Bounded GitHub HTTP 500 retries

## Contents

This task documents the shared GitHub metadata retry fix in
`Code_Smells_Detection/runtime/evidence.py`. Regression tests live in the existing
`Tasks/prepare-code-smell-dataset/tests/test_preparation.py` suite; no duplicate
runner or new dependency is introduced.

## Behavior

A GitHub HTTP 500 response now retries the identical GET request after sleeps of
2, 4, 8 and 16 seconds. The existing five-attempt limit is shared across HTTP and
transport failures, not reset on each error type. Each request retains its
60-second timeout. Existing rate-limit, other server-error and transport retry
behavior is unchanged.

Retry logs show only the status, attempt and delay, never credentials or response
bodies. On the fifth failure, propagate `HTTPError` without another sleep.
Do not turn server errors into excluded stories, negative labels or cached
missing-evidence decisions.

## Validation

From the repository root with the existing project environment:

```bash
python -m unittest discover -s Tasks/prepare-code-smell-dataset/tests -p test_preparation.py -q
python -m unittest discover -s Tasks/process-code-smell-stories/tests -q
```

Tests mock requests and sleeps; they make no GitHub requests or native detector
invocations. They cover recovery on the fifth attempt, persistent HTTP 500,
unchanged request arguments and a shared limit with mixed transport failures.

## Cluster process and outputs

Publish and merge the fix before updating the cluster checkout. Follow the
existing `process-code-smell-stories` workflow: confirm no overlapping worker,
preserve the failed job logs and use the same frozen run/source/profiles and
isolated worker configuration. Resume from validated story/revision checkpoints;
do not initialize a new run, delete checkpoints or skip the failed story.

Use `~/scripts/bgu-cluster run 'COMMAND'` from the Mac for cluster operations.
If authentication is required, run `Connect-BGU-Cluster-Master connect` in the
user's terminal; do not share credentials in chat.

Outputs retain the existing layout: scheduler logs in the submission's
`cluster_runs/.../logs/`, and status/progress/checkpoints under the frozen run.
A persistent comparison failure still stops processing and requires investigation.
This PR itself submits no cluster job and does not alter existing run evidence.

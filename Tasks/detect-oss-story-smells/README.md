# OSS detectors for completed stories

This is a **new, separately versioned label experiment**, not a modification of
`code-smells-012` or a claim to detect every possible code smell.

| Contract | Definition |
| --- | --- |
| Cohort | The completed-story metadata analysis's 860 distinct supported-merged-PR stories: Apache 78, IntelDAOS 39, MongoDB 78, RedHat 665 |
| Completion | Latest recorded Jira status Closed, Resolved or Done |
| Partitions | Original frozen parent assignments, never resplit |
| Evidence | All associated delivered supported changes, not only the PR qualifying a row |
| Labels | Native findings in associated changed files, not necessarily smells introduced by the story |
| Missingness | Whole-story labels blank unless every applicable changed file is covered |
| Training | Not run here; the unchanged 100-complete-story source minimum is necessary, not sufficient |

Apache, IntelDAOS and MongoDB already have fewer than 100 selected stories each;
only RedHat can potentially meet that minimum in this particular subset.

## Contents and catalogs

- `cohort.py`: verifies the frozen analysis, imports its exact selected rows and
  cached full metadata decisions. Unsupported/unresolved delivery references
  retain whole-story exclusion semantics; missing code never becomes negative.
- `run_task.py`: sequential acquisition, validated Java result reuse, portable
  revision/story checkpoints and namespaced CSV export.
- `catalog.json`: the approved eight Pylint rules and four C# maintainability
  metrics, with fixed thresholds. These are **not equivalent DPy/Designite
  Python/C# catalog columns**.
- `python_runner.py`, `python_probe.py`: isolated Pylint configuration, explicit
  per-file traversal coverage, parser/suppression/unresolved-ancestry gates.
- `csharp/`: authored Roslyn harness using the SDK's bundled MIT
  NetAnalyzers. It never runs repository MSBuild targets, plugins or generators.
- `tools.py`, `toolchain.json`, `requirements.txt`: isolated installation and
  native qualification; the exact resolved Python wheels, dependency versions,
  installed tool files, official SDK checksum and task source hash are recorded
  in the external installation manifest before qualification.
- `fixtures.py`, `test_task.py`: authored native fixtures and offline tests.
- `cluster/`: bounded CPU-only, resumable SLURM execution with task-owned logs.

Java retains the existing qualified Community profile and original portable
report validator. Python uses Pylint 4.1.5 (GPL-2.0), enabling only the selected
rules plus coverage/error instrumentation. No project configuration or plugins
are loaded; inline suppressions are incomplete rather than clean.

C# pins .NET SDK 10.0.404, including its compiler and analyzer assemblies. It uses
the full snapshot and controlled `net10.0` reference assemblies, with all API
visibility scopes. This is **not a reconstruction of the historical project
build**. Missing references, duplicate incompatible projects, unsupported syntax,
conditional compilation, generated code or suppression make relevant coverage
incomplete. Historical Xamarin/Framework projects may therefore remain pending.
Do not invent references or remove compilation errors to obtain negative labels.

Static analyzers are proxies, not proof of defect absence. Dependencies inferred
from source, dynamic Python behavior and framework differences limit interpretation.
Workers receive no GitHub token; child analyzers have a minimal environment and
private temporary HOME. These controls are not an OS sandbox: use approved workers
for untrusted-source static analysis, never execute subject code/build scripts.

## Cluster commands

Run each stage only after the previous stage succeeds. Use the pinned parent
checkout, not a concurrently updated shared checkout. No Jira recollection or PR
metadata scan is performed. Public source archives need no GitHub credential.

```bash
bash Tasks/run_cluster_task.sh detect-oss-story-smells \
  --stage setup --tools "$HOME/master-code-smells/tools/oss-860-v1"

bash Tasks/run_cluster_task.sh detect-oss-story-smells \
  --stage qualify --tools "$HOME/master-code-smells/tools/oss-860-v1" --scratch /tmp

bash Tasks/run_cluster_task.sh detect-oss-story-smells \
  --stage initialize --parent-repo "$HOME/Master-code-smells-012-pinned" \
  --study "$HOME/master-code-smells/runs/code-smells-012" \
  --analysis "$HOME/master-code-smells/analyses/done-code-20261129-v2" \
  --output "$HOME/master-code-smells/analyses/oss-860-v2"

bash Tasks/run_cluster_task.sh detect-oss-story-smells \
  --stage process --parent-repo "$HOME/Master-code-smells-012-pinned" \
  --study "$HOME/master-code-smells/runs/code-smells-012" \
  --analysis "$HOME/master-code-smells/analyses/done-code-20261129-v2" \
  --output "$HOME/master-code-smells/analyses/oss-860-v2" \
  --tools "$HOME/master-code-smells/tools/oss-860-v1" \
  --storage "$HOME/master-code-smells" \
  --java-profile "$HOME/master-code-smells/profiles/java-community-linux.json" \
  --scratch /tmp --limit 5
```

Inspect the bounded smoke outputs before removing `--limit 5`. Optional `--source`
restricts processing without changing cohort membership or splits. Submission
returns a job ID and log directory; use `sacct` and the fresh status file to
distinguish success from a disappeared job. No monitoring schedule is installed.

Setup uses a new isolated venv and publisher-checksummed SDK. Existing qualified
tool installations are immutable; changed native adapters/tools require a new
installation and qualification. Any task-code change requires a new derivative
run. Python dependencies are resolved once into retained wheels
and checksummed installation metadata; reproduce that exact installation rather
than resolving dependencies afresh for an existing run.

Qualification requires positives for every selected rule, a clean control,
syntax failures, unresolved context and suppression/generated-code controls.
Production refuses either unqualified new detector.

## Outputs and recovery

Outputs live outside Git and outside the parent run:
`cohort.json`, `run.json`, `catalog.json`, `stories/*.json`,
`revisions/*/{result.json,native.json,snapshot.json,stdout.log,stderr.log}`,
validated Java portable reports, `story_labels.csv`, `progress.json`, `status.json`.

One source snapshot exists at a time in worker scratch. Native reports and source
hash inventories are persisted before temporary source cleanup. Resume validates
portable reports and reconstructs saved story labels; changed evidence/results
fail instead of silently overwriting a checkpoint. A killed worker may leave its
one uniquely named scratch directory, never a growing persistent source cache.

`complete` means full applicable coverage; `excluded` means disqualifying code
evidence; `pending` means unprocessed or incomplete native/source coverage. All
label columns are blank for the latter two statuses. A language absent from a
complete story is N/A, not zero. `any_supported_smell` combines only the qualified,
explicitly namespaced catalogs. A successful process stage does not imply every
story is complete or any source is training-ready.

This derivative CSV is deliberately **not** installed into the old study's model
pipeline. Training requires a separately reviewed catalog/data adapter, retention
report and the original source/target eligibility checks.

Offline checks:

```bash
python3 -m unittest discover -s Tasks/detect-oss-story-smells -p 'test_*.py'
```

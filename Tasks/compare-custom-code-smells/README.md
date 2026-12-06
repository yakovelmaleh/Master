# Custom before/after smells on complete changed files

This is a **separate experimental protocol**, `custom-changed-file-smell-delta-v1`.
It uses our `syntax-smells-v1` detector, not Designite, Pylint or NetAnalyzers.
No native detector, project build, subject import or repository script is run.
No full repository source snapshot is downloaded.

## Scope and inputs

The first cohort is the same frozen **860 stories** and original partitions,
using the sealed PR proofs in `analyses/pr-delta-860-v3`. The cohort and native
results are read-only. The four rules retain their existing definitions:

| Rule | Finding |
|---|---|
| SYN001 | More than 5 declared parameters |
| SYN002 | Control nesting greater than 3 |
| SYN003 | More than 50 token-occupied function-body lines |
| SYN004 | Numeric literal other than -1, 0 or 1, excluding defined syntactic constant initializers |

See the sibling [syntax detector README](../syntax-smell-detectors/README.md)
for exact definitions, scope, exceptions and unsupported constructs.
These rules are not equivalent to the native tools' broader catalogs.

The engine supports Java, Python, C#, C and C++; the frozen preparation's file
inventory remains Java/Python/C#. This run does **not** add C/C++ files/stories
that were outside that inventory. A broader cohort requires a separate protocol.
Large Class, Switch Statements and semantic analysis remain out of scope.

## Files and process

- `protocol.py`: validates sealed preparation, frozen selection and exact parser
  versions; fingerprints our detector, comparison implementation and shared code.
- `fetching.py`: authenticated GitHub tree lookup and bounded public raw-file
  download, regular-file checks, blob verification and resumable audit bundles.
- `comparison.py`: direct syntax-location attribution and conservative individual
  finding correspondence, including multiple magic numbers within a function.
- `run_custom.py`: separate fetch/process stages, locking, immutable checkpoints,
  whole-story completeness and CSV/progress exports.
- `test_custom.py`: five-language transitions, finding identity, absence versus
  missing input, malformed syntax, retrieval integrity and checkpoint controls.
- `requirements.txt`: reuses the prototype's exact parser pins.

### Retrieval

For each verified PR, fetch only its complete changed files at the proven before
and after revisions. GitHub tree metadata establishes each requested path's mode
and blob identity. Truncated recursive inventories fall back to exact directory
traversal, not a guess that an omitted path is absent. Reject symlinks/submodules
and other nonregular entries. Verify every downloaded file's Git blob hash,
including agreement with the original after/deleted-file PR inventory.

The raw-file request never carries the GitHub token; API requests use the token
only at `api.github.com`. Redirects fail visibly. File size is bounded at 8 MiB.
Missing files/trees become explicit incomplete evidence. Authentication, rate
limits, transport failures and integrity errors stop visibly; they do not become
clean results. An unchanged fetch can resume from verified saved bundles.

**This first iteration does not repair the 47 pending historical PR proofs.**
It reuses the proven comparison semantics rather than silently substituting a
different base. Alternative evidence recovery can be added and qualified later.

### Finding matching

The custom detector supplies exact function locations, avoiding native class/
method-name ambiguity for overloads. Existing conservative function correspondence
uses qualified signatures, unique normalized syntax, file renames and unchanged
anchors. This is static lineage, not a semantic-equivalence or causal claim.

SYN001-003 produce one finding per affected function. SYN004 tracks individual
literal occurrences: unchanged bodies use token positions; changed bodies use
unique enclosing statement structure and token offsets, normalizing numeric
values. Thus replacing `return 2` with `return 3` can preserve the same magic-number
finding, while replacing it with `return 0` resolves it. Duplicate anchors and
unresolved replacements remain unknown; equal counts never establish persistence.

Added/deleted files have verified absent sides, unlike missing required files.
Any missing input, incomplete rule/file, ambiguous finding lineage or unsupported
language transition makes the whole PR/story incomplete. Raw file reports retain
their explicit coverage and supported findings, but all aggregate story labels
are blank if any required PR is incomplete. Missing data is never a negative.

## Commands

Run on an allocated CPU worker with the existing isolated custom-detector
environment, or install `requirements.txt` in a new Python 3.10+ environment.
Keep this task, `syntax-smell-detectors`, `compare-pr-code-smells`, and
`detect-oss-story-smells` together in an immutable reviewed controller.

```sh
python -m unittest discover -s Tasks/compare-custom-code-smells -p test_custom.py
python Tasks/compare-custom-code-smells/run_custom.py --stage fetch \
  --prepared /storage/analyses/pr-delta-860-v3 \
  --output /storage/experiments/custom-pr-smells-v1/real-pr-smoke \
  --pair a28b221eae37b6c441bba180a7def1c0b98cf9554731a6830b775e5dba1e7936
python Tasks/compare-custom-code-smells/run_custom.py --stage process \
  --prepared /storage/analyses/pr-delta-860-v3 \
  --output /storage/experiments/custom-pr-smells-v1/real-pr-smoke \
  --pair a28b221eae37b6c441bba180a7def1c0b98cf9554731a6830b775e5dba1e7936
```

Supply `GITHUB_TOKEN` or `GH_TOKEN` securely in the fetch environment, never
arguments, scripts, reports or token files. Process removes both variables before
loading code for analysis. Inputs are parsed as data, never executed.

After qualification and review, use a **different output directory** and omit
`--pair` from both commands to process the full cohort. The selector is part of
the run identity; a smoke output cannot be silently expanded into a full run.
Resume only with identical implementation, parser versions, proofs and selection.
Changes require new output. Do not edit active deployments or old manifests.

## Outputs and interpretation

- `run.json`, `cohort.json`: versioned engine and exact frozen input identity.
- `tree-cache/`: checksummed GitHub metadata, not repository source snapshots.
- `fetched/<pair>/`: verified complete changed files and retrieval provenance.
- `fetch_complete.json`: seal binding every fetched record.
- `comparisons/<pair>/`: file coverage/findings, function indexes and individual
  introduced/resolved/persisting findings, or explicit incomplete reasons.
- `stories/<id>/`: whole-story aggregation with original source and partition.
- `story_labels.csv`: separate transition/rule columns; `1` means at least one
  finding, `0` means complete coverage established none, blank means unknown.
- `progress.json`, `status.json`: accounted-for stories and operational state.

Process success means the selected work was accounted for, **not** that every
story was labelable. The 100-complete-story source minimum remains unchanged.
No model training, old-label replacement, native-run restart or automatic
promotion of these experimental results is performed.

## Initial qualification

The 15 focused tests passed on macOS and on a Linux CPU worker.
Allocated job `25179043` completed successfully in 2m24s, including retrieval,
comparison and identical-label checkpoint reuse for two real PRs:

| PR | Custom result |
|---|---|
| [IoTDB #6737](https://github.com/apache/iotdb/pull/6737) | All three changed Java files on both sides covered; 0 introduced, 0 resolved, 3 persisting findings |
| [Hadoop #790](https://github.com/apache/hadoop/pull/790) | Both versions of the changed interface covered; no findings under these four function-body rules |

The Hadoop interface contains **zero eligible function bodies** on both sides.
Its zero is therefore specific to this narrow protocol, not evidence that
Designite's design/semantic smells were absent or its memory failures solved.
IoTDB exercised 53 before / 54 after eligible bodies and preserved two parameter
findings and one nesting finding. Neither example forecasts whole-cohort coverage.
Audit outputs and qualification hashes are preserved in the cluster experiment
`experiments/custom-pr-smells-v1`; the original native run is untouched.

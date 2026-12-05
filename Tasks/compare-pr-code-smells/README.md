# Before/after code-smell comparison for verified merged PRs

This replaces **after-only presence** as the research target with individual
finding changes: **introduced**, **resolved**, and **persisting**. Equal before
and after counts do not establish persistence. Missing analysis is never clean.

The user selected **verified merged GitHub PRs only**. Standalone direct commits,
unmerged PRs and closure-only recovered PRs are outside this experiment's scope.
Retain the exact 860-story selection and its original frozen partitions.
Compare every supported verified merged PR linked to each selected story.
The approved Java, Python and C# catalogs and the 100-complete-story source
minimum remain unchanged. Do not train models or overwrite earlier study labels.

## Protocol

1. Import the checksummed completed-story analysis without recollecting Jira.
2. Resolve the merge commit's first parent and its merge base with the pinned PR
   head. Require the complete comparison file inventory, statuses, rename paths
   and blob SHAs to agree with the saved PR inventory. Do not substitute current
   main or assume cached `base.sha` is the comparison base.
3. Analyze the before and after revisions with identical qualified detectors.
   Keep repository context, but attribute comparisons to PR-changed files and
   entities. Extract one full snapshot at a time.
4. Match individual findings using file/entity/location lineage. Handle additions,
   deletions, renames and line shifts explicitly. Ambiguous correspondence and
   incomplete coverage on either applicable side remain unknown.
5. Preserve per-PR before/after reports, comparison proof, finding transitions and
   story aggregation. A story can have both introduced and resolved findings.
   Aggregation across PRs is not a claim about a single final integrated snapshot.

The new extractor never creates filesystem symlinks or executes repository code.
It materializes bounded, repository-internal aliases, rejects escapes, cycles,
special files and conflicting paths, and records missing link targets/submodule
context. A missing target is not fabricated source; affected detector coverage
must still be established. Changed links are not treated as regular source blobs.

## Files

- `shared.py`: unchanged qualified detector adapters and versioned primitives.
- `pairs.py`: exact PR-only cohort and verified comparison-base preparation.
- `snapshots.py`: bounded, audited source extraction.
- `entities.py`, `matching.py`: static syntax indexes and individual finding lineage.
- `analysis.py`, `parser_tools.py`: isolated native analysis and pinned parser setup.
- `python_comparison_runner.py`: the same Pylint rules/plugin with rule-aware
  suppression checks; old after-only adapter files are not modified.
- `bundles.py`, `workflow.py`: atomic checkpoints, resume validation and exports.
- `qualification.py`: authored native before/after controls.
- `run_comparison.py`, `cluster/`: explicit stages and allocated CPU-job submission.
- `test_comparison.py`: offline extraction, comparison, integrity and missingness tests.
- `requirements-parsers.txt`: pinned syntax parsers for structural attribution.

## Execution

Use an immutable checkout/deployment containing **both** this task and
`Tasks/detect-oss-story-smells` from the same reviewed commit. Do not update that
deployment while jobs are running. The original `code-smells-012` runtime must
remain pinned in a separate parent checkout.

Jobs use Python 3.11 and Linux x86-64 workers. Parser wheels have exact hashes;
the existing qualified detector installation is reused without modification.
The comparison-only Pylint preflight records explicit suppressions of unrelated
rules (for example R0903, which is not selected) without rejecting that file.
Selected-rule, fatal/coverage-rule, broad, unknown and skip-file suppressions
remain incomplete. No source comments are removed or rewritten. Native
qualification exercises all eight selected rules with the unrelated directive
present and separately proves the selected/broad suppression gates.
No subject project builds, Python imports, hooks or scripts are executed.

```bash
TASK="$HOME/master-code-smells/analysis-tools/pr-smell-comparison/Tasks/compare-pr-code-smells"
STORAGE="$HOME/master-code-smells"
PARSERS="$STORAGE/tools/pr-delta-parsers-v1"
TOOLS="$STORAGE/tools/oss-860-v1"
PARENT="$HOME/Master-code-smells-012-pinned"
STUDY="$STORAGE/runs/code-smells-012"
METADATA="$STORAGE/analyses/done-code-20261129-v2"
OUTPUT="$STORAGE/analyses/pr-delta-860-v1"
JAVA="$STORAGE/profiles/java-community-linux.json"

bash "$TASK/cluster/submit_jobs.sh" --stage setup --parser-tools "$PARSERS"

# Only after setup completes successfully:
bash "$TASK/cluster/submit_jobs.sh" --stage qualify \
  --parser-tools "$PARSERS" --tools "$TOOLS" --parent-repo "$PARENT" \
  --storage "$STORAGE" --java-profile "$JAVA"

# Only after native qualification succeeds; needs authenticated GitHub access:
bash "$TASK/cluster/submit_jobs.sh" --stage prepare \
  --parent-repo "$PARENT" --study "$STUDY" --analysis "$METADATA" --output "$OUTPUT"

# Only after preparation succeeds; start with the reported DAOS example:
bash "$TASK/cluster/submit_jobs.sh" --stage process \
  --parent-repo "$PARENT" --study "$STUDY" --analysis "$METADATA" --output "$OUTPUT" \
  --parser-tools "$PARSERS" --tools "$TOOLS" --storage "$STORAGE" --java-profile "$JAVA" \
  --story IntelDAOS:DAOS-1540
```

Inspect the bounded result before omitting `--story` to process the entire cohort.
`--source` and `--limit` bound newly processed stories without changing the
cohort. A resume verifies and preserves all existing checkpoints, including
incomplete outcomes; it does not reanalyze them or silently change tools.
Fixing a pinned implementation/tool/proof requires a new output directory.
Reuse the same parser installation only when its manifest still validates.

Provide `GITHUB_TOKEN` or `GH_TOKEN` securely in the preparation submission
environment, never command arguments, scripts, reports or token files. Other
stages remove these variables; analyzer/parser subprocesses additionally use
minimal environments. Source archives are public downloads without API headers.

Submission returns a job ID and task-owned log directory. Use `sacct` to check
terminal state and exit code; disappearance from `squeue` is not success.
`OSS_PYTHON` and `OSS_MAIL_USER` override the existing interpreter/mail defaults.
Native source scratch defaults to worker-local `/tmp`, never persistent home
storage. Source is released only after the side checkpoint is durably saved;
the two full snapshots are never retained together.

## Outputs and interpretation

The output directory contains:

- `cohort.json`, `prepared.json`: exact 860 stories, inherited partitions,
  omitted-reference audit and sealed per-PR comparison proofs.
- `pairs/<id>/proof.json`: pinned comparison base/head and matching file inventory.
- `pairs/<id>/{before,after}/`: checksummed native reports/logs, source/link audit,
  changed blob identities, entity indexes and normalized findings.
- `pairs/<id>/comparison/record.json`: each introduced/resolved/persisting finding
  with its before/after entity and native evidence.
- `stories/<id>/record.json`: whole-story aggregation and pair provenance.
- `story_labels.csv`: separate `introduced::`, `resolved::`, `persisting::` targets.
- `pr_comparisons.csv`: per-PR status and transition counts, not subtracted totals.
- `progress.json`: complete/pending/unprocessed counts and the unchanged source minimum.
- `status.json`, `errors/`: process state and durable unexpected-failure diagnostics.

**1** means at least one finding with that transition; **0** means complete
applicable coverage established none; **blank** means incomplete or inapplicable.
Every target is blank when any required PR/side is incomplete. A successful
process exit means its selected work was accounted for, not that every story was
labelable. No model training or old-label replacement is performed.

Identity is conservative static correspondence, not a proof of semantic
equivalence or causation. Stable declarations/signatures, unique normalized
structure, corresponding parents and unchanged source anchors support matches.
Ambiguous replacements, Java overload attribution and nonunique C# diagnostic
locations remain unknown. Findings use the native detector's granularity:
Java entity-level predicates are not counts of every underlying literal.
File changes between different/unsupported language scopes remain incomplete;
they do not manufacture absence on the unanalysed side.

Explicit GitHub missing-commit responses (HTTP 422 naming a requested SHA) and
empty-repository responses (HTTP 409) become pending proofs, not clean labels
or whole-job failures. Other validation/conflict responses still fail visibly.
API-truncated/mismatching diffs, unsupported historical syntax, unresolved
ancestry/references, suppressions, missing submodules and native coverage gaps
can still prevent a complete comparison. The safe-link change does not promise
that DAOS-1540 or all 860 stories will become labelable.

The original after-only run and its cancelled-job checkpoints remain untouched.

## Updating the Java adapter without changing the frozen parent

The completed-story metadata and study are bound to the original parent runtime.
Passing a newer checkout as `--parent-repo` fails those integrity checks, even
when the cohort files themselves have not changed. Keep that argument pinned.

For a reviewed Java repair, pass
`--java-adapter /path/to/new/controller/Code_Smells_Detection/runtime/detectors.py`
to both `qualify` and `process`, alongside the newly installed and qualified
`--java-profile`. Preparation still uses the original parent and evidence parser.
The explicit adapter is loaded separately, using the frozen parent's shared
helpers; it does not replace the parent's canonical detector module or evidence
collector. Qualification must therefore exercise this exact combined environment.
Omitting the option preserves the original adapter selection.

Comparison qualifications and run manifests record `java_adapter_sha256` in
addition to the parent runtime, controller, binary/profile and tool fingerprints.
Changing adapter bytes invalidates qualification and existing output reuse.
Always use a fresh output directory after such a change; never modify the frozen
study, its metadata binding, or an active controller to make hashes agree.

The repaired Java binary's known incomplete-analysis diagnostics are recognized
only for its exact qualified artifact name and SHA256. They remain incomplete
with no findings/coverage; unknown errors, licensing failures and unreviewed
binaries still fail visibly. The syntax-only prototype is not selected by this
option and remains outside primary labels.

## Acceptance evidence

The focused offline suite covers 34 cases; the 13 existing after-only
regressions also pass. Allocated native qualification exercises all eight
Python and four C# rules, Java finding introduction, equal-count replacement,
renames, line shifts and suppression controls.

A bounded run on [DAOS PR849](https://github.com/daos-stack/daos/pull/849)
verified both pinned snapshots and complete coverage of its changed Python file:
**0 introduced, 0 resolved, 1 persisting** (`R0914`, `run_agent`). It also
reproduced the result from preserved checkpoints. This is one real PR, not a
claim that all 860 stories are complete or that every PR is labelable.

Adapter rollout qualification job `25149422` passed with the original
`code-smells-012` parent and the explicit repaired adapter. It passed 34 runtime
regressions, strict repaired-tool qualification and all native comparison
controls, then verified the unchanged 860-story selection and frozen partitions.
The approved source counts remain Apache 78, IntelDAOS 39, MongoDB 78 and
RedHat 665. This validates the rollout combination, not full-cohort label counts.

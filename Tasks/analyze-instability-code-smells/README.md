# Story instability versus custom code smells

New, separate experiment on **Jira-completed stories with complete smell
analysis**, including both positive and negative targets. The original 860-row
custom-smell output remains read-only. At most 658 rows enter before additional
completion, time and input-validity checks; the 202 unknown rows are not negatives.

## Files and process

- `dataset.py`: hash-verified input joins, completion histories, eligibility,
  new finish-time partitions and shared-PR/revision purge.
- `association.py`: 60 K/target contingency analyses, source-stratified tables,
  effect sizes, Fisher/BH exploratory tests and group-bootstrap uncertainty.
- `stacking.py`: forward out-of-fold K probabilities with outcome-availability
  checks; unavailable history is an explicit blocked arm, not a default score.
- `modeling.py`: matched RF, genuine XGBoost, MLP and logistic regression,
  train-only preprocessing, validation selection and sealed test execution.
- `common.py`, `experiment.json`, `requirements.txt`: immutable identities,
  compact preregistered grids and runtime dependencies.
- `run_task.py`: locked separate stages; `test_experiment.py`: focused offline
  and synthetic end-to-end checks.

## Scientific contract

Finish is the last saved transition into Closed/Resolved/Done. When snapshot
status was collected, it must agree; the original frozen records omit this
field, so the final saved history is the completion proxy, not a live Jira check.
Reopened unfinished stories, ambiguous
times and finishes before sprint entry are excluded with recorded reasons.
Filter this population **before** globally sorting by finish time and choosing
the nearest nonempty 60/20/20 boundaries between timestamp groups. Original
partitions are retained separately. This is pooled temporal evaluation,
**not** an unseen-project experiment. Later feature masks never re-split rows.

Shared PR URLs or identical repository/commit revisions create connected
groups. Rows from earlier partitions sharing a group with later partitions are
purged from model fitting/selection, not moved or replaced. Group bootstrap
does not account for every possible project, temporal or source dependence.

Targets are introduced (primary), resolved and persisting (secondary) times
four syntax rules plus any-smell: 15 binary tasks. Rules/categories overlap.
Each negative means checked absence under the narrow function-body syntax
protocol, not generally clean code or successful implementation.

Existing K5/10/15/20 labels mean **absolute changed-word thresholds**, with a
post-sprint text change, from sprint-entry to the saved export. Reconstruct them
only with the frozen parent's preprocessing and hashed raw records/field maps.
Do not silently redefine the endpoint as finish time.

Three feature arms are specified:

1. Existing sprint-entry text statistics and metadata.
2. The same plus four observed K indicators: **retrospective future-information
   experiment only**.
3. The same plus four predicted K probabilities, compared against a baseline
   on exactly the same rows. The RF first stage uses a fixed configuration and
   forward group-purged out-of-fold scores; no in-sample, validation-label or
   test-label fitting.

The predicted arm is enabled only with actual historical label availability
and sufficient class support. Export-time outcomes cannot be backdated to
completion. Finish ordering alone does not establish sprint-entry forecasting.
When historical labels are unavailable, export the blocker instead of training
a misleading prospective model. The observed-K and matched baseline comparison
is still explicitly retrospective.

Feature columns follow the frozen `unstable_model.data` contract. Identifiers,
finish times, code, target reports and later story text are not predictors.
No new embeddings or code-derived features are added. Transformation is fitted
on train only. Numeric missing values use train medians; missing targets/K do
not become zero. Unseen categories follow the existing all-zero encoding.

Four actual estimators: `RandomForestClassifier`, `XGBClassifier`,
`MLPClassifier`, `LogisticRegression`. Historical code's `XGboost` name meant
sklearn GradientBoosting; that old implementation is untouched. Matched
unweighted and train-balanced variants are reported. Balanced MLP uses the
legacy deterministic weighted bootstrap; other models use sample weights.

Select parameters by validation trapezoidal AUC-PRC and thresholds by
validation F1, then seal before testing. Empty or single-class fitting/
validation cells are reported insufficient; undefined test metrics stay null.
Primary and secondary targets are predeclared, never selected by observed
correlations. Association summaries pool eligible partitions and are
exploratory, not permission to tune on test labels. All model intervals are
paired group-bootstrap intervals, unadjusted across model comparisons.

## Execution and outputs

Use an isolated environment, allocated CPU workers and a fresh output outside
Git. Do not install into other active experiment environments. Preserve exact
runtime versions in the result manifest. Run tests before qualification:

```bash
python -m pip install -r Tasks/analyze-instability-code-smells/requirements.txt
python -m unittest discover -s Tasks/analyze-instability-code-smells -p 'test_*.py'
```

```bash
python Tasks/analyze-instability-code-smells/run_task.py --stage prepare \
  --study /home/yakovelm/master-code-smells/runs/code-smells-012 \
  --labels-root /home/yakovelm/master-code-smells/analyses/custom-pr-smells-860-v1 \
  --proofs-root /home/yakovelm/master-code-smells/analyses/pr-delta-860-v3 \
  --parent-repo /home/yakovelm/Master-code-smells-012-pinned \
  --output /outside/git/new-experiment
```

Then run `--stage associate`, `train`, `seal`, `test`, `report` separately,
with the same `--output`. Do not execute full training before inspecting the
retention/timing audit and association report. No automatic job retries.

Outputs include `dataset.csv` (private sprint-entry text/features),
`retention.csv`, `audit.json`, `evidence_groups.json`, immutable
`prepared.json`/`protocol.json`, association CSV/Excel, predicted-K audit,
expected model matrix, model bundles, validation/test probabilities, sealed
hashes, model metrics CSV/Excel and subgroup support. Unknown, unsupported and
purged rows remain auditable. Never publish raw stories, model artifacts or
row-level predictions in a PR. Tests verify software behavior, not real
scientific adequacy or detector accuracy.

## Initial input audit and association qualification

The frozen input audit retained **603** completed stories, including negatives:
202 unknown-smell stories were excluded, along with55 whose saved completion
preceded their recorded sprint entry. Eligible sources are Apache42,
IntelDAOS27, MongoDB55 and RedHat479. The new finish-time split is362/120/121;
one shared-evidence validation row is purged, leaving362/119/121 for matched
model evaluation before any further target-specific support checks.

The observed K timestamps start2026-10-13, later than even the latest eligible
sprint entry (2026-09-07). No existing K outcome is available for a historical
sprint-entry prediction. **The prospective predicted-K arm is blocked**;
do not report its absence as a model failure or silently backdate outcomes.

All60 exploratory pooled associations were computed on603stories with no
missing K labels. For introduced any-smell, phi at K5/10/15/20 is respectively
0.0259/0.0487/0.0421/0.0159; all corresponding group-bootstrap95% intervals
include zero. No comparison meets BH q<0.05 across the declared tests.
This does not prove independence or rule out source-specific relationships.
The observational input/exclusion caveats above apply.

These are association/eligibility results, **not completed model results**.
No actual smell-training or held-out prediction scores are claimed by this
qualification note. The observed-K ablation remains a retrospective experiment.

## Standalone report recovery

The report stage initializes the pinned parent modules independently; its
regression test invokes the CLI in a fresh process without `PYTHONPATH`.
For an already sealed run produced before this fix, retain the original
controller and provide its recorded parent's `Tasks/jira-url-to-instability-model`
directory through `PYTHONPATH` when invoking only `--stage report`. Preserve the
failed-stage record and log, and verify seal/test hashes before and after recovery.
Do not replace the original controller, rewrite manifests, retrain models or
regenerate held-out predictions to repair a report.

"""Historical out-of-fold K features; future export labels are never backdated."""

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier

from common import K_COLUMNS, read, write


def forward_scores(frame, transformer_factory, config):
    result = pd.DataFrame(np.nan, index=frame.index, columns=["predicted_" + k for k in K_COLUMNS])
    audit = []
    candidates = frame[(frame.partition == "train") & ~frame.purged_shared_evidence].copy()
    candidates = candidates[candidates[list(K_COLUMNS)].notna().all(axis=1)]
    times = pd.to_datetime(frame.time_add_to_sprint, utc=True, format="mixed")
    observed = pd.to_datetime(frame.k_observed_at, utc=True, format="mixed")
    finished = pd.to_datetime(frame.finish_at, utc=True, format="mixed")
    train_times = sorted(frame.loc[frame.partition == "train", "finish_at"].unique())
    groups = [part.tolist() for part in np.array_split(train_times, config["forward_blocks"]) if len(part)]
    blocks = [frame[(frame.partition == "train") & frame.finish_at.isin(group)] for group in groups]
    blocks += [frame[frame.partition == name] for name in ("validation", "test")]
    for block in blocks:
        if block.empty:
            continue
        cutoff, finish_cutoff = times.loc[block.index].min(), finished.loc[block.index].min()
        training = candidates[(observed.loc[candidates.index] < cutoff)
                              & (finished.loc[candidates.index] < finish_cutoff)
                              & ~candidates.evidence_group.isin(block.evidence_group)]
        identity = {"predicted_rows": block.row_id.tolist(), "training_rows": training.row_id.tolist(),
                    "prediction_cutoff": cutoff.isoformat(), "finish_cutoff": finish_cutoff.isoformat()}
        if len(training) < 30 or any(training[k].nunique() != 2 for k in K_COLUMNS):
            audit.append({**identity, "status": "unavailable", "reason": "insufficient_preexisting_K_outcomes"})
            continue
        assert not set(training.row_id) & set(block.row_id)
        assert (observed.loc[training.index] < cutoff).all()
        transformer = transformer_factory()
        x = transformer.fit_transform(training)
        query = transformer.transform(block)
        for k in K_COLUMNS:
            model = RandomForestClassifier(**config["first_stage"], random_state=config["seed"], n_jobs=1)
            model.fit(x, training[k].astype(int))
            result.loc[block.index, "predicted_" + k] = model.predict_proba(query)[:, 1]
        audit.append({**identity, "status": "complete"})
    return result, audit


def generate(output, frame, transformer_factory):
    config = read(output / "protocol.json")
    scores, audit = forward_scores(frame, transformer_factory, config)
    complete = scores.notna().all(axis=1)
    # Even honest K features cannot make future smell training outcomes historical.
    evaluation = frame[frame.partition.isin(["validation", "test"])]
    cutoff = pd.to_datetime(evaluation.time_add_to_sprint, utc=True, format="mixed").min()
    smell_available = pd.to_datetime(frame.smell_observed_at, utc=True, format="mixed") < cutoff
    allowed = complete & (~frame.partition.eq("train") | smell_available)
    test_cutoff = pd.to_datetime(frame.loc[frame.partition.eq("test"), "time_add_to_sprint"],
                                utc=True, format="mixed").min()
    validation_available = pd.to_datetime(frame.smell_observed_at, utc=True, format="mixed") < test_cutoff
    allowed &= ~frame.partition.eq("validation") | validation_available
    counts = {part: int((allowed & frame.partition.eq(part) & ~frame.purged_shared_evidence).sum())
              for part in ("train", "validation", "test")}
    enabled = all(counts[part] > 0 for part in counts)
    report = {"enabled": enabled, "counts": counts, "folds": audit,
              "reason": None if enabled else "No supported prospective train/validation/test matrix under observation-time constraints.",
              "interpretation": "Observed export-time labels cannot be backdated to story completion."}
    scores.insert(0, "row_id", frame.row_id)
    scores["eligible_predicted_arm"] = allowed
    scores.to_csv(output / "predicted_k.csv", index=False)
    write(output / "predicted_k_audit.json", report)
    return report

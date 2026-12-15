"""Matched feature ablations with validation selection and sealed evaluation."""

import importlib
from importlib.metadata import version
import itertools
import os
import warnings

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.neural_network import MLPClassifier
from sklearn.utils.class_weight import compute_sample_weight
from xgboost import XGBClassifier

from common import K_COLUMNS, PARTITIONS, TARGETS, digest, immutable, read, sha, verify, write
from dataset import parent_modules
from stacking import generate

FAMILIES = {"RF": RandomForestClassifier, "XGB": XGBClassifier,
            "NN": MLPClassifier, "LR": LogisticRegression}


def runtime():
    return {name: version(name) for name in ("numpy", "pandas", "scipy", "scikit-learn", "joblib", "xgboost")}


def load_frame(output):
    manifest = verify(output)
    from pathlib import Path
    _, feature_data = parent_modules(Path(manifest["parent_repo"]))
    frame = pd.read_csv(output / "dataset.csv", keep_default_na=False)
    converted = feature_data.prepare_feature_frame(frame)
    for column in converted.columns:
        if column not in ("created", "time_add_to_sprint"):
            frame[column] = converted[column]
    for k in K_COLUMNS:
        frame[k] = pd.to_numeric(frame[k], errors="coerce")
    frame["purged_shared_evidence"] = frame.purged_shared_evidence.astype(str).str.lower().eq("true")
    return frame


class Transformer:
    def __init__(self, extras=()):
        self.extras = tuple(extras)
        self.base = importlib.import_module("unstable_model.features").FeatureTransformer()

    def fit_transform(self, frame):
        self.base.fit(frame)
        if self.extras:
            values = frame[list(self.extras)].astype(float)
            if not np.isfinite(values.to_numpy()).all():
                raise ValueError("Augmented features must be actual finite observations/predictions.")
            self.means = values.mean()
            self.scales = values.std(ddof=0).replace(0, 1)
        return self.transform(frame)

    def transform(self, frame):
        base = self.base.transform(frame)
        if not self.extras:
            return base
        values = (frame[list(self.extras)].astype(float) - self.means) / self.scales
        if not np.isfinite(values.to_numpy()).all():
            raise ValueError("Nonfinite augmented feature.")
        return np.column_stack([base, values.clip(-20, 20).to_numpy()])


def build_model(family, options, seed):
    options = dict(options)
    if any(key in options for key in ("random_state", "class_weight", "early_stopping", "n_jobs")):
        raise ValueError("Seed, parallelism and balancing are protocol controlled.")
    if family in ("RF", "XGB"):
        options["n_jobs"] = 1
    if family == "XGB":
        options.update(objective="binary:logistic", eval_metric="logloss", tree_method="hist")
    if family == "NN":
        options["hidden_layer_sizes"] = tuple(options["hidden_layer_sizes"])
        options["early_stopping"] = False
    return FAMILIES[family](**options, random_state=seed)


def fit(model, family, variant, x, y, seed):
    if variant == "baseline":
        model.fit(x, y)
    elif variant == "balanced":
        weights = compute_sample_weight("balanced", y)
        if family == "NN":
            # Compatible with the pinned sklearn where MLP has no sample_weight.
            rng = np.random.default_rng(seed)
            sample = rng.choice(len(y), size=len(y), replace=True, p=weights / weights.sum())
            model.fit(x[sample], y[sample])
        else:
            model.fit(x, y, sample_weight=weights)
    else:
        raise ValueError("Unknown training variant.")


def metrics(y, probabilities, threshold):
    result = importlib.import_module("unstable_model.evaluation").calculate_metrics(y, probabilities, threshold)
    tn, fp = result["confusion_matrix"][0]
    fn, tp = result["confusion_matrix"][1]
    if not tp + fp:
        result["precision"] = None
    if not tp + fn:
        result["recall"] = None
    if not (tp + fn) or not (tn + fp):
        result["balanced_accuracy"] = None
    if not (2 * tp + fp + fn):
        result["f1"] = None
    result["random_AP_reference"] = float(np.mean(y))
    return result


def predictions(frame, target, values):
    return [{"row_id": row.row_id, "source": row.source, "project_key": row.project_key,
             "evidence_group": row.evidence_group, "target": int(row[target]), "probability": float(probability)}
            for (_, row), probability in zip(frame.iterrows(), values)]


def matrix(output, frame, config):
    stack_report = generate(output, frame, Transformer)
    scores = pd.read_csv(output / "predicted_k.csv")
    if scores.row_id.tolist() != frame.row_id.tolist():
        raise ValueError("Stacking row alignment changed.")
    for column in scores:
        if column != "row_id":
            frame[column] = scores[column].to_numpy()
    common = ~frame.purged_shared_evidence & frame[list(K_COLUMNS)].notna().all(axis=1)
    cohorts = [("retrospective", common, {"story_only": (), "observed_K": K_COLUMNS})]
    if stack_report["enabled"]:
        prospective = ~frame.purged_shared_evidence & frame.eligible_predicted_arm
        cohorts.append(("prospective", prospective, {
            "story_only": (), "predicted_K": tuple("predicted_" + k for k in K_COLUMNS)}))
    cells = []
    for cohort_name, mask, arms in cohorts:
        partitions = {part: frame[mask & frame.partition.eq(part)] for part in PARTITIONS}
        for target, family, variant, arm in itertools.product(TARGETS, FAMILIES, config["variants"], arms):
            ids = {part: partitions[part].row_id.tolist() for part in PARTITIONS}
            support = {part: {"rows": len(partitions[part]), "positive": int(partitions[part][target].sum())}
                       for part in PARTITIONS}
            reason = None
            if any(not ids[part] for part in PARTITIONS):
                reason = "empty_partition"
            elif any(partitions[part][target].nunique() != 2 for part in ("train", "validation")):
                reason = "single_class_train_or_validation"
            key = digest([cohort_name, target, family, variant, arm])
            cells.append({"key": key, "cohort": cohort_name, "target": target, "family": family,
                          "variant": variant, "arm": arm, "extras": list(arms[arm]),
                          "rows": ids, "support": support, "reason": reason})
    return {"cells": cells, "predicted_K": stack_report,
            "retrospective_note": "Observed K uses future edits; baseline also evaluated on finish-ordered, not proven prospective data."}


def train(output):
    if (output / "seal.json").exists():
        raise ValueError("Training forbidden after model seal.")
    config = read(output / "protocol.json")
    if set(config["models"]) != set(FAMILIES) or config["variants"] != ["baseline", "balanced"]:
        raise ValueError("Unexpected model/variant contract.")
    immutable(output / "runtime.json", runtime())
    frame = load_frame(output)
    if (output / "matrix.json").exists():
        specification = read(output / "matrix.json")
        for name, checksum in read(output / "matrix_inputs.json").items():
            if sha(output / name) != checksum:
                raise ValueError("Feature matrix input changed.")
        scores = pd.read_csv(output / "predicted_k.csv")
        if scores.row_id.tolist() != frame.row_id.tolist():
            raise ValueError("Predicted K identities changed.")
        for column in scores:
            if column != "row_id":
                frame[column] = scores[column].to_numpy()
    else:
        specification = matrix(output, frame, config)
        immutable(output / "matrix.json", specification)
        immutable(output / "matrix_inputs.json",
                  {name: sha(output / name) for name in ("matrix.json", "predicted_k.csv", "predicted_k_audit.json")})
    indexed = frame.set_index("row_id", drop=False)
    threshold_function = importlib.import_module("unstable_model.evaluation").select_threshold
    for cell in specification["cells"]:
        folder = output / "models" / cell["key"]
        report_path = folder / "selection.json"
        identity = digest(cell)
        if report_path.exists():
            report = read(report_path)
            if report["cell_sha256"] != identity:
                raise ValueError("Saved model belongs to a different cell.")
            if not cell["reason"] and sha(folder / "model.joblib") != report["model_sha256"]:
                raise ValueError("Saved model changed.")
            continue
        folder.mkdir(parents=True, exist_ok=True)
        if cell["reason"]:
            write(report_path, {"cell_sha256": identity, "status": "insufficient_data", "reason": cell["reason"]})
            continue
        training = indexed.loc[cell["rows"]["train"]]
        validation = indexed.loc[cell["rows"]["validation"]]
        transformer = Transformer(cell["extras"])
        x, xv = transformer.fit_transform(training), transformer.transform(validation)
        y, yv = training[cell["target"]].to_numpy(int), validation[cell["target"]].to_numpy(int)
        best, candidates = None, []
        for options in config["models"][cell["family"]]:
            model = build_model(cell["family"], options, config["seed"])
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                fit(model, cell["family"], cell["variant"], x, y, config["seed"])
            probabilities = model.predict_proba(xv)[:, 1]
            threshold = threshold_function(yv, probabilities)
            score = metrics(yv, probabilities, threshold)
            candidates.append({"parameters": options, "validation": score,
                               "warnings": sorted({str(w.message) for w in caught})})
            if best is None or score["auc_prc"] > best[0]:
                best = (score["auc_prc"], model, probabilities, threshold, options)
        _, selected, values, threshold, options = best
        temporary = folder / "model.tmp"
        joblib.dump({"model": selected, "transformer": transformer, "threshold": threshold}, temporary)
        os.replace(temporary, folder / "model.joblib")
        write(report_path, {"cell_sha256": identity, "status": "complete",
                            "model_sha256": sha(folder / "model.joblib"), "selected_parameters": options,
                            "threshold": threshold, "candidates": candidates,
                            "validation_predictions": predictions(validation, cell["target"], values)})
        print(cell["target"], cell["family"], cell["variant"], cell["arm"], "selected", flush=True)
    return {"cells": len(specification["cells"]), "predicted_K_enabled": specification["predicted_K"]["enabled"]}


def seal(output):
    if runtime() != read(output / "runtime.json"):
        raise ValueError("Model environment changed.")
    hashes = {name: sha(output / name) for name in
              ("prepared.json", "protocol.json", "runtime.json", "matrix.json", "matrix_inputs.json",
               "predicted_k.csv", "predicted_k_audit.json")}
    specification = read(output / "matrix.json")
    for cell in specification["cells"]:
        prefix = "models/" + cell["key"] + "/"
        selection = read(output / prefix / "selection.json")
        if selection["cell_sha256"] != digest(cell):
            raise ValueError("Model cell identity mismatch.")
        hashes[prefix + "selection.json"] = sha(output / prefix / "selection.json")
        if not cell["reason"]:
            if selection["status"] != "complete" or sha(output / prefix / "model.joblib") != selection["model_sha256"]:
                raise ValueError("Missing or altered selected model.")
            hashes[prefix + "model.joblib"] = selection["model_sha256"]
        elif selection["status"] != "insufficient_data":
            raise ValueError("Unexpected skipped model state.")
    immutable(output / "seal.json", {"artifacts": hashes})
    return {"sealed_cells": len(specification["cells"])}


def verify_seal(output):
    verify(output)
    if runtime() != read(output / "runtime.json"):
        raise ValueError("Evaluation environment differs from training.")
    for name, checksum in read(output / "seal.json")["artifacts"].items():
        if sha(output / name) != checksum:
            raise ValueError("Sealed model/config changed: " + name)


def test(output):
    verify_seal(output)
    frame = load_frame(output)
    scores = pd.read_csv(output / "predicted_k.csv")
    if scores.row_id.tolist() != frame.row_id.tolist():
        raise ValueError("Stacking alignment changed.")
    for column in scores:
        if column != "row_id":
            frame[column] = scores[column].to_numpy()
    indexed = frame.set_index("row_id", drop=False)
    for cell in read(output / "matrix.json")["cells"]:
        result = output / "test" / (cell["key"] + ".json")
        if result.exists():
            saved = read(result)
            if saved["seal_sha256"] != sha(output / "seal.json") or saved["cell_sha256"] != digest(cell):
                raise ValueError("Test checkpoint belongs to a different seal.")
            continue
        record = {"cell_sha256": digest(cell), "seal_sha256": sha(output / "seal.json")}
        if cell["reason"]:
            write(result, {**record, "status": "insufficient_data", "reason": cell["reason"]})
            continue
        model = joblib.load(output / "models" / cell["key"] / "model.joblib")
        subset = indexed.loc[cell["rows"]["test"]]
        values = model["model"].predict_proba(model["transformer"].transform(subset))[:, 1]
        score = metrics(subset[cell["target"]].to_numpy(int), values, model["threshold"])
        write(result, {**record, "status": "complete", "metrics": score,
                       "predictions": predictions(subset, cell["target"], values)})
    immutable(output / "test_complete.json", {
        "seal_sha256": sha(output / "seal.json"),
        "records": {cell["key"]: sha(output / "test" / (cell["key"] + ".json"))
                    for cell in read(output / "matrix.json")["cells"]},
    })
    return {"test_complete": True}


def paired_interval(baseline, augmented, samples, seed):
    if [r["row_id"] for r in baseline] != [r["row_id"] for r in augmented]:
        raise ValueError("Cannot compare unmatched test populations.")
    if [r["target"] for r in baseline] != [r["target"] for r in augmented]:
        raise ValueError("Matched test targets differ.")
    group_ids = sorted({r["evidence_group"] for r in baseline})
    groups = [np.array([i for i, row in enumerate(baseline) if row["evidence_group"] == group])
              for group in group_ids]
    rng = np.random.default_rng(seed)
    y = np.array([r["target"] for r in baseline])
    a = np.array([r["probability"] for r in baseline])
    b = np.array([r["probability"] for r in augmented])
    probability_metrics = importlib.import_module("unstable_model.evaluation").probability_metrics
    gains = []
    for _ in range(samples):
        index = np.concatenate([groups[i] for i in rng.integers(len(groups), size=len(groups))])
        if len(set(y[index])) == 2:
            gains.append(probability_metrics(y[index], b[index])["auc_prc"]
                         - probability_metrics(y[index], a[index])["auc_prc"])
    return {"auc_prc_gain_ci95": np.quantile(gains, [.025, .975]).tolist()
            if len(groups) > 1 and len(gains) >= .9 * samples else None,
            "valid_draws": len(gains), "groups": len(groups)}


def report(output):
    verify_seal(output)
    from pathlib import Path
    parent_modules(Path(read(output / "prepared.json")["parent_repo"]))
    config = read(output / "protocol.json")
    cells = read(output / "matrix.json")["cells"]
    completion = read(output / "test_complete.json")
    if completion["seal_sha256"] != sha(output / "seal.json") or set(completion["records"]) != {c["key"] for c in cells}:
        raise ValueError("Test completion inventory differs from the sealed model matrix.")
    results, rows, subgroup_rows = {}, [], []
    test_hashes = {}
    for cell in cells:
        path = output / "test" / (cell["key"] + ".json")
        result = read(path)
        if sha(path) != completion["records"][cell["key"]]:
            raise ValueError("Completed test results changed.")
        if result["seal_sha256"] != sha(output / "seal.json") or result["cell_sha256"] != digest(cell):
            raise ValueError("Test result identity changed.")
        test_hashes[str(path.relative_to(output))] = sha(path)
        results[cell["key"]] = result
        descriptor = {k: cell[k] for k in ("key", "cohort", "target", "family", "variant", "arm")}
        rows.append({**descriptor, "status": result["status"], **result.get("metrics", {}),
                     "reason": result.get("reason", "")})
        if result["status"] == "complete":
            data = pd.DataFrame(result["predictions"])
            if data.row_id.tolist() != cell["rows"]["test"]:
                raise ValueError("Test row identity/order changed.")
            for group_column in ("source", "project_key"):
                for group, group_data in data.groupby(group_column):
                    subgroup_rows.append({**descriptor, "grouping": group_column, "group": group,
                                          "rows": len(group_data), "positive": int(group_data.target.sum())})
    gains = []
    lookup = {(c["cohort"], c["target"], c["family"], c["variant"], c["arm"]): c for c in cells}
    for cell in cells:
        if cell["arm"] == "story_only":
            continue
        baseline = lookup[(cell["cohort"], cell["target"], cell["family"], cell["variant"], "story_only")]
        a, b = results[baseline["key"]], results[cell["key"]]
        if a["status"] != "complete" or b["status"] != "complete":
            continue
        gain = None if a["metrics"]["auc_prc"] is None else b["metrics"]["auc_prc"] - a["metrics"]["auc_prc"]
        gains.append({k: cell[k] for k in ("cohort", "target", "family", "variant", "arm")} |
                     {"auc_prc_gain": gain, **paired_interval(a["predictions"], b["predictions"],
                                                            config["bootstrap_samples"], config["seed"])})
    payload = {"cells": rows, "paired_gains": gains, "test_artifacts": test_hashes,
               "predicted_K": read(output / "predicted_k_audit.json"),
               "limitations": "Exploratory pooled temporal evaluation, not unseen-project generalization. "
               "Observed K is retrospective; test intervals are unadjusted across model comparisons. "
               "Inference conditional on complete custom syntax labels; no causal or detector-accuracy claims."}
    write(output / "model_report.json", payload)
    pd.DataFrame(rows).to_csv(output / "model_metrics.csv", index=False)
    pd.DataFrame(subgroup_rows).to_csv(output / "test_support.csv", index=False)
    with pd.ExcelWriter(output / "model_report.xlsx", engine="xlsxwriter",
                        engine_kwargs={"options": {"strings_to_formulas": False, "strings_to_urls": False}}) as writer:
        pd.DataFrame(rows).to_excel(writer, sheet_name="Metrics", index=False)
        pd.DataFrame(gains).to_excel(writer, sheet_name="Paired gains", index=False)
        pd.DataFrame(subgroup_rows).to_excel(writer, sheet_name="Support", index=False)
        pd.DataFrame({"Limitations": [payload["limitations"], payload["predicted_K"].get("reason")]}).to_excel(
            writer, sheet_name="Notes", index=False)
    return {"model_cells": len(rows), "paired_comparisons": len(gains)}

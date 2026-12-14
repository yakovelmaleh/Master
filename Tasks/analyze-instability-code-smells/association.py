"""Exploratory binary association, with explicit support and dependence."""

import numpy as np
import pandas as pd
from scipy.stats import fisher_exact

from common import K_COLUMNS, TARGETS, read, write


def contingency(x, y):
    return np.bincount(np.asarray(x, dtype=int) * 2 + np.asarray(y, dtype=int), minlength=4)


def statistics(counts):
    a, b, c, d = (int(n) for n in counts)  # stable/no, stable/yes, unstable/no, unstable/yes
    denominator = np.sqrt(float((a + b) * (c + d) * (a + c) * (b + d)))
    defined = denominator > 0
    phi = (a * d - b * c) / denominator if defined else None
    risk = d / (c + d) - b / (a + b) if (a + b) and (c + d) else None
    odds = a * d / (b * c) if b * c else None
    p = float(fisher_exact([[a, b], [c, d]]).pvalue) if defined else None
    return {"stable_no_smell": a, "stable_smell": b, "unstable_no_smell": c,
            "unstable_smell": d, "n": a + b + c + d, "phi": phi,
            "risk_difference": risk, "odds_ratio": odds,
            "odds_ratio_note": "" if b * c else "undefined_or_infinite_zero_cell",
            "fisher_p": p, "smell_prevalence": (b + d) / (a + b + c + d) if a + b + c + d else None}


def bh(values):
    indexed = sorted((value, i) for i, value in enumerate(values) if value is not None)
    result = [None] * len(values)
    bound = 1.0
    for rank in range(len(indexed), 0, -1):
        value, i = indexed[rank - 1]
        bound = min(bound, value * len(indexed) / rank)
        result[i] = bound
    return result


def cluster_intervals(frame, k, target, samples, seed):
    groups = sorted(frame.evidence_group.unique())
    if len(groups) < 2:
        return {"phi_ci95": None, "risk_difference_ci95": None, "bootstrap_groups": len(groups)}
    cells = np.stack([contingency(g[k], g[target]) for _, g in frame.groupby("evidence_group", sort=True)])
    rng = np.random.default_rng(seed)
    values = {"phi": [], "risk_difference": []}
    for _ in range(samples):
        a, b, c, d = cells[rng.integers(len(groups), size=len(groups))].sum(axis=0).astype(float)
        denominator = np.sqrt((a + b) * (c + d) * (a + c) * (b + d))
        if denominator:
            values["phi"].append((a * d - b * c) / denominator)
        if (a + b) and (c + d):
            values["risk_difference"].append(d / (c + d) - b / (a + b))
    result = {"bootstrap_groups": len(groups)}
    for name, draws in values.items():
        result[name + "_ci95"] = np.quantile(draws, [.025, .975]).tolist() if len(draws) >= .9 * samples else None
        result[name + "_valid_bootstrap_draws"] = len(draws)
    return result


def analyze(output):
    config = read(output / "protocol.json")
    frame = pd.read_csv(output / "dataset.csv", keep_default_na=False)
    records, strata = [], []
    for k in K_COLUMNS:
        valid = frame[frame[k].astype(str).isin(["0", "1", "0.0", "1.0"])].copy()
        valid[k] = valid[k].astype(float).astype(int)
        for target in TARGETS:
            row = {"k": k, "target": target, "role": "primary" if target.startswith("introduced::") else "secondary",
                   "missing_k_excluded": len(frame) - len(valid), **statistics(contingency(valid[k], valid[target]))}
            row.update(cluster_intervals(valid, k, target, config["bootstrap_samples"], config["seed"]))
            records.append(row)
            for source, subset in valid.groupby("source", sort=True):
                strata.append({"source": source, "k": k, "target": target,
                               **statistics(contingency(subset[k], subset[target]))})
    for row, adjusted in zip(records, bh([r["fisher_p"] for r in records])):
        row["fisher_bh_q"] = adjusted
    note = ("Exploratory, not causal. Fisher/BH assume independent rows; shared-evidence group bootstrap "
            "addresses observed grouping only, not all project/time dependence. 60 predefined pooled "
            "comparisons; undefined tests omitted from BH and reported. All eligible partitions summarized; "
            "do not tune models from these associations. Completion/analyzability selection limits scope.")
    write(output / "associations.json", {"comparisons": records, "source_strata": strata, "interpretation": note})
    flat = [{k: str(v) if isinstance(v, list) else v for k, v in row.items()} for row in records]
    pd.DataFrame(flat).to_csv(output / "associations.csv", index=False)
    pd.DataFrame(strata).to_csv(output / "associations_by_source.csv", index=False)
    with pd.ExcelWriter(output / "associations.xlsx", engine="xlsxwriter",
                        engine_kwargs={"options": {"strings_to_formulas": False, "strings_to_urls": False}}) as writer:
        pd.DataFrame(flat).to_excel(writer, sheet_name="Associations", index=False)
        pd.DataFrame(strata).to_excel(writer, sheet_name="By source", index=False)
        pd.read_csv(output / "retention.csv").to_excel(writer, sheet_name="Retention", index=False)
        pd.DataFrame({"Interpretation": [note]}).to_excel(writer, sheet_name="Notes", index=False)
        for sheet in writer.sheets.values():
            sheet.freeze_panes(1, 0)
            sheet.set_column(0, 3, 32)
    return {"rows": len(frame), "comparisons": len(records)}

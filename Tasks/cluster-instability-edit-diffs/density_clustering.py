"""Density groups with no requested cluster count; noise is an explicit outcome."""

import html

import numpy as np
from sklearn.cluster import HDBSCAN


def fit_density(vectors, configuration):
    if not configuration["min_cluster_size"] <= len(vectors) <= configuration["maximum_rows_per_fit"]:
        raise ValueError("Population outside the declared density-fitting bounds.")
    if not np.isfinite(vectors).all() or len(np.unique(vectors, axis=0)) < 2:
        raise ValueError("Density fitting requires at least two distinct finite vectors.")
    model = HDBSCAN(
        min_cluster_size=configuration["min_cluster_size"],
        min_samples=configuration["min_samples"],
        metric=configuration["metric"], algorithm="brute", n_jobs=4,
        cluster_selection_method=configuration["cluster_selection_method"],
        allow_single_cluster=configuration["allow_single_cluster"],
    )
    labels = model.fit_predict(vectors)
    strengths = model.probabilities_
    if ((labels < -1).any() or not np.isfinite(strengths).all()
            or ((strengths < 0) | (strengths > 1)).any()):
        raise ValueError("Invalid density labels or membership strengths.")
    return labels, strengths


def render_density_report(cells, representatives, configuration, representative_html):
    esc = lambda value: html.escape(str(value), quote=True)
    parts = [
        '<!doctype html><html lang="en"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>Edit-diff clustering without a fixed count</title>',
        '<style>body{font:16px system-ui;max-width:1200px;margin:2em auto;padding:0 1em}'
        'table{border-collapse:collapse;width:100%;margin:1em 0}th,td{border:1px solid #ccc;padding:.5em}'
        'pre{white-space:pre-wrap;overflow-wrap:anywhere}.note{background:#fff3cd;padding:1em}'
        '.bar{display:inline-block;width:180px;background:#e5eaf0}.fill{display:block;height:15px;background:#147dad}</style>',
        '<h1>Density-based groups of edits: no fixed cluster count</h1>',
        '<p class="note">HDBSCAN fits the diff embeddings separately for every project and K-positive subset. '
        'K=5/10/15/20 still selects the recorded unstable population. The number of groups is not specified. '
        'Noise is a valid result, not an error or a cluster. No fallback forces stories into groups.</p>',
        f'<p>Fixed settings: cosine distance; minimum cluster size {configuration["min_cluster_size"]}; '
        f'min_samples {configuration["min_samples"]}; excess-of-mass selection; a single group is allowed. '
        'These parameters influence the result: this is not parameter-free or proof of a unique natural grouping. '
        'We do not maximize the number of groups or choose settings using the instability labels.</p>',
        '<p>Inputs are ADDED/REMOVED spans between stored sprint-entry and latest frozen export, not unchanged '
        'story text. The same vectors are reused from the fixed-count experiment. Missing CSV fields are '
        'flagged; empty diffs are not embedded. The encoder truncates at 512 tokens. All original splits '
        'are pooled; this describes observed edits, not predictive performance, verified histories or causes.</p>',
        '<p>Membership strength is density membership, not a calibrated instability probability. '
        'Representatives are ranked by membership strength, then row ID. IDs are local to project and K. '
        'Plots use the fitted subset as denominator; selected/blocked/empty counts are shown separately.</p>',
    ]
    for cell in cells:
        parts.append(f'<h2>{esc(cell["project"])} | K={cell["K"]}</h2>'
                     f'<p>Selected: {cell["selected_rows"]}; fitted: {cell["fitted_rows"]}; '
                     f'groups found: {cell["clusters_found"]}; grouped stories: {cell["clustered_rows"]}; '
                     f'noise: {cell["noise_rows"]}; empty diffs: {cell["empty_diff_rows"]}; '
                     f'blocked rows: {cell["blocked_rows"]}.</p>')
        if cell["status"] != "succeeded":
            parts.append(f'<p>{esc(cell["status"])}: {esc(cell["reason"])}</p>')
            continue
        parts.append(f'<p>Truncated diff inputs: {cell["truncated_rows"]}.</p>'
                     '<table><tr><th>Group</th><th>Stories</th><th>Share of fitted subset</th></tr>')
        groups = [(c["cluster"], c["rows"]) for c in cell["clusters"]]
        groups.append(("Noise (unassigned)", cell["noise_rows"]))
        for label, rows in groups:
            fraction = rows / cell["fitted_rows"]
            parts.append(f'<tr><td>{esc(label)}</td><td>{rows}</td><td>'
                         f'<span class="bar"><span class="fill" style="width:{fraction * 100:.6f}%">'
                         f'</span></span> {fraction:.1%}</td></tr>')
        parts.append('</table><details><summary>High-membership representative diffs</summary>')
        for rep in representatives:
            if (rep["project"], rep["K"]) == (cell["project"], cell["K"]):
                parts.extend(representative_html(rep))
        parts.append('</details>')
    return "\n".join(parts + ["</html>"])

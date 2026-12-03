"""Matched local SLM sufficiency evaluation, isolated from the OpenAI study."""

import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import sys

TASK = Path(__file__).resolve().parent
HF = TASK.parent / "train-hf-instability-within-project"
sys.path.insert(0, str(HF))
sys.path.insert(0, str(TASK.parent / "evaluate-openai-story-sufficiency"))

import sufficiency
from common import digest, exclusive_lock, external_path, file_hash, model_registry, read_json, slug, write_json
from local_backend import LocalBackend, binary_score
from protocol import CELLS, cell_key
from prepare_data import partition

CONFIG = TASK / "experiment.json"
REFERENCE = HF / "reference_contract.json"
PACKAGES = (
    "torch", "transformers", "tokenizers", "accelerate", "bitsandbytes",
    "huggingface-hub", "safetensors", "numpy", "pandas",
)


def configuration(path):
    value = read_json(path)
    if value != read_json(CONFIG):
        raise ValueError("This experiment uses the reviewed configuration; changes require a new protocol.")
    return value


def verify_rows(rows, project, level, split, reference):
    expected = reference["projects"][project]["partitions"][split]
    identities = [row["row_id"] for row in rows]
    if (len(rows) != expected["rows"] or len(set(identities)) != len(rows)
            or any(type(r["label"]) is not int or r["label"] not in (0, 1) for r in rows)):
        raise ValueError("Source row population or labels differ from the historical contract.")
    ids_hash = hashlib.sha256("\n".join(identities).encode()).hexdigest()
    labels_hash = hashlib.sha256(
        "\n".join(f"{r['row_id']}\t{r['label']}" for r in rows).encode(),
    ).hexdigest()
    if (ids_hash != expected["row_ids_sha256"]
            or labels_hash != expected["labels_sha256"][str(level)]):
        raise ValueError("Source row order or labels differ from the historical contract.")


def source_evidence(source):
    source = external_path(source)
    study = read_json(source / "study.json")
    if (study.get("experiment_schema") != sufficiency.EXPERIMENT
            or study.get("prompt") != sufficiency.SYSTEM
            or study.get("question") != sufficiency.QUESTION
            or study.get("method") != sufficiency.METHOD
            or study.get("implementation_sha256") != sufficiency.implementation_hash()
            or study.get("demonstration_policy") != sufficiency.EXAMPLE_POLICY
            or study.get("cells") != [list(c) for c in CELLS]):
        raise ValueError("Source must be the matching prepared OpenAI sufficiency experiment.")
    manifest = read_json(source / "prepared.json")
    if (manifest.get("experiment_schema") != sufficiency.EXPERIMENT
            or set(manifest["entries"]) != {cell_key(*cell) for cell in CELLS}):
        raise ValueError("Source cell coverage differs.")
    demos = sufficiency.demonstrations(source)
    reference = read_json(REFERENCE)
    matched = {}
    demonstration_ids = {}
    for project, level, variant in CELLS:
        key = cell_key(project, level, variant)
        example = demos[key]
        expected = sufficiency.system_message(project, example["examples"])
        header = expected.partition("\nTRAINING_EXAMPLES_JSON:\n")[0] + "\nTRAINING_EXAMPLES_JSON:\n"
        # Saved JSON sorts nested feature keys; keep the original prompt bytes.
        if (not example["system"].startswith(header)
                or json.loads(example["system"][len(header):]) != example["examples"]):
            raise ValueError("Source demonstration prompt differs.")
        heldout = set()
        parts = {}
        for split in ("train", "validation", "test"):
            records, rows = partition(source, key, split)
            verify_rows(rows, project, level, split, reference)
            ids = {r["row_id"] for r in rows}
            if heldout & ids:
                raise ValueError("Source partitions overlap.")
            heldout.update(ids)
            parts[split] = records, rows
            match_key = project, variant, split
            inputs = [record["messages"][1]["content"] for record in records]
            comparison = ([r["row_id"] for r in rows], digest(inputs))
            if match_key in matched and matched[match_key] != comparison:
                raise ValueError("Target stories differ across K.")
            matched[match_key] = comparison
            for record in records:
                pair = record["messages"]
                if ([m["role"] for m in pair] != ["system", "user"]
                        or pair[0]["content"] != example["system"]):
                    raise ValueError("Source does not use the exact System/User prompt.")
                payload = json.loads(pair[1]["content"])
                fields = {"project", "question", "original_text"}
                if variant == "structured":
                    fields.add("train_fitted_structured_features")
                if (set(payload) != fields or payload["project"] != project
                        or payload["question"] != sufficiency.QUESTION
                        or not isinstance(payload["original_text"], str)):
                    raise ValueError("Unexpected target metadata or sufficiency question.")
        selected = sufficiency.select_examples(
            project, level, parts["train"][1],
            {r["row_id"] for s in ("validation", "test") for r in parts[s][1]},
            read_json(CONFIG)["seed"],
        )
        if [(r["row_id"], r["label"]) for r in example["rows"]] != [
            (r["row_id"], r["label"]) for r in selected
        ]:
            raise ValueError("Demonstrations differ from the fixed training-only selection.")
        identities = [r["row_id"] for r in selected]
        if ((project, level) in demonstration_ids
                and demonstration_ids[project, level] != identities):
            raise ValueError("Demonstration identities differ across variants.")
        demonstration_ids[project, level] = identities
        train = {r["row_id"]: json.loads(record["messages"][1]["content"])
                 for record, r in zip(*parts["train"])}
        for chosen, demo in zip(selected, example["examples"]):
            payload = train[chosen["row_id"]]
            if (demo["prediction"] != str(chosen["label"])
                    or not payload["original_text"].startswith(demo["original_text"])
                    or demo.get("train_fitted_structured_features")
                    != payload.get("train_fitted_structured_features")):
                raise ValueError("Demonstration does not match its training story.")
    files = [source / "study.json", source / "prepared.json", source / "demonstrations.json"]
    for key in manifest["entries"]:
        files.append(source / "prepared" / manifest["entries"][key]["project"] / "transformer.json")
        for split in ("train", "validation", "test"):
            files.extend(source / "prepared" / key / name
                         for name in (f"{split}.jsonl", f"{split}_rows.json"))
    return {"root": str(source), "files": {
        str(p.relative_to(source)): file_hash(p) for p in files
    }}


def implementation():
    files = [*TASK.glob("*.py"), CONFIG, REFERENCE, HF / "model_adapters.py", HF / "common.py",
             HF / "evaluate.py", HF / "data_contract.py", HF / "freeze_reference.py",
             HF / "requirements.txt", TASK.parent / "research-hf-instability-models/models.json",
             TASK.parent / "evaluate-openai-story-sufficiency/sufficiency.py",
             TASK.parent / "train-openai-instability-within-project/prepare_data.py",
             TASK.parent / "train-openai-instability-within-project/protocol.py",
             TASK.parent / "jira-url-to-instability-model/unstable_model/evaluation.py",
             TASK / "cluster/submit_jobs.py"]
    return digest({str(p.relative_to(TASK.parent)): file_hash(p) for p in files})


def signature(source, config, cache):
    registry = model_registry()
    return {
        "schema": config["schema"], "config": config, "source": source_evidence(source),
        "cache": str(external_path(cache)),
        "models": {name: registry[name] for name in config["models"]},
        "implementation_sha256": implementation(),
        "versions": {name: importlib.metadata.version(name) for name in PACKAGES},
        "scoring": "P(1)/(P(0)+P(1)) from full-vocabulary next-token log probabilities",
        "interpretation": "exploratory instability prediction; K labels are not human sufficiency judgments",
    }


def plan(root, source, cache, config, backend_factory=LocalBackend):
    path = root / "input-plan.json"
    if path.exists() or (root / "study.json").exists():
        raise ValueError("Keep existing plans and studies; use a separate new run ID for sizing.")
    current = signature(source, config, cache)
    limit = config["max_input_tokens"]
    result = {
        "schema": "slm-sufficiency-input-plan-v1", "complete": False,
        "study_sha256": digest(current), "input_limit": limit,
        "model_inference": False, "models": {}, "active": None,
    }
    write_json(path, result)
    for name in config["models"]:
        summary = {"max_input_tokens": 0, "rows": 0, "over_limit_rows": 0, "cells": {}}
        result["models"][name] = summary
        result["active"] = {"model": name}
        write_json(path, result)
        backend = backend_factory(name, cache, config)
        for cell in CELLS:
            key = cell_key(*cell)
            summary["cells"][key] = {}
            for split in ("train", "validation", "test"):
                result["active"] = {"model": name, "cell": key, "split": split}
                write_json(path, result)
                records, _ = partition(source, key, split)
                counts = [backend.count(record["messages"]) for record in records]
                entry = {"rows": len(counts), "max_input_tokens": max(counts),
                         "over_limit_rows": sum(count > limit for count in counts)}
                summary["cells"][key][split] = entry
                summary["rows"] += entry["rows"]
                summary["over_limit_rows"] += entry["over_limit_rows"]
                summary["max_input_tokens"] = max(summary["max_input_tokens"], max(counts))
                write_json(path, result)
                print(json.dumps({"model": name, "cell": key, "split": split, **entry}), flush=True)
        del backend
    result.update(complete=True, active=None)
    write_json(path, result)
    return {
        "complete": True, "input_limit": limit, "report": str(path),
        "models": {name: {k: v for k, v in summary.items() if k != "cells"}
                   for name, summary in result["models"].items()},
        "next": "Review measured context requirements; this plan changes no limits or study.",
    }


def prepare(root, source, cache, config, backend_factory=LocalBackend):
    current = signature(source, config, cache)
    if (root / "study.json").exists() and read_json(root / "study.json") != current:
        raise ValueError("Study changed; keep previous evidence and use a new run ID.")
    if (root / "prepared.json").exists():
        return read_json(root / "prepared.json")
    write_json(root / "study.json", current)
    lengths = {}
    for name in config["models"]:
        backend = backend_factory(name, cache, config)
        lengths[name] = {}
        for cell in CELLS:
            key = cell_key(*cell)
            lengths[name][key] = {}
            for split in ("train", "validation", "test"):
                records, _ = partition(source, key, split)
                try:
                    counts = [backend.measure(record["messages"]) for record in records]
                except ValueError as error:
                    raise ValueError(f"{name}/{key}/{split}: {error}") from error
                lengths[name][key][split] = {"rows": len(counts), "max_input_tokens": max(counts)}
        del backend
    value = {"study_sha256": digest(current), "lengths": lengths}
    write_json(root / "prepared.json", value)
    return value


def checked_study(root, config, cache):
    saved = read_json(root / "study.json")
    if saved != signature(saved["source"]["root"], config, cache):
        raise ValueError("Study source, code, environment or models changed; use a new run ID.")
    if read_json(root / "prepared.json")["study_sha256"] != digest(saved):
        raise ValueError("Matching completed preparation is required.")
    return saved


def profile(root, name, cache, config, backend_factory=LocalBackend):
    if (root / "sealed.json").exists():
        raise ValueError("Profiling cannot change after sealing.")
    backend = backend_factory(name, cache, config, load_model=True)
    examples = [{"original_text": f"Synthetic training story {i}", "prediction": str(i % 2)}
                for i in range(10)]
    pair = [
        {"role": "system", "content": sufficiency.system_message("Jira", examples)},
        {"role": "user", "content": json.dumps({
            "project": "Jira", "question": sufficiency.QUESTION,
            "original_text": "Add an export button that downloads the visible table as a CSV file.",
        })},
    ]
    result = backend.score(pair)
    validate_score(result)
    value = {"study_sha256": digest(read_json(root / "study.json")), "synthetic_only": True,
             "result": result}
    write_json(root / "profiles" / f"{name}.json", value)
    return value


def validate_score(result):
    expected = binary_score(result["class_logprobs"])
    if (any(result.get(k) != v for k, v in expected.items())
            or type(result.get("input_tokens")) is not int or result["input_tokens"] < 1):
        raise ValueError("Invalid saved binary score.")


def score_cell(root, study, name, cell, split, backend):
    key = cell_key(*cell)
    records, rows = partition(Path(study["source"]["root"]), key, split)
    path = root / "scores" / name / key / f"{split}.json"
    saved = read_json(path) if path.exists() else {"study_sha256": digest(study), "rows": []}
    if saved["study_sha256"] != digest(study) or len(saved["rows"]) > len(rows):
        raise ValueError("Saved score provenance or coverage differs.")
    for actual, expected in zip(saved["rows"], rows):
        if (actual["row_id"], actual["label"]) != (expected["row_id"], expected["label"]):
            raise ValueError("Saved score row order or labels differ.")
        validate_score(actual)
    for record, row in zip(records[len(saved["rows"]):], rows[len(saved["rows"]):]):
        result = backend.score(record["messages"])
        validate_score(result)
        saved["rows"].append({"row_id": row["row_id"], "label": row["label"], **result})
        write_json(path, saved)
    return saved["rows"]


def evaluate(root, study, name, cache, split, backend_factory=LocalBackend):
    from unstable_model.evaluation import calculate_metrics, select_threshold

    config = study["config"]
    if split == "validation" and (root / "sealed.json").exists():
        raise ValueError("Validation is frozen after sealing.")
    if split == "test":
        seal = checked_seal(root, study)
    evidence = read_json(root / "profiles" / f"{name}.json")
    if evidence["study_sha256"] != digest(study) or evidence.get("synthetic_only") is not True:
        raise ValueError("Matching synthetic GPU profile is required before evaluation.")
    backend = backend_factory(name, cache, config, load_model=True)
    for cell in CELLS:
        key = cell_key(*cell)
        scores = score_cell(root, study, name, cell, split, backend)
        labels, values = [r["label"] for r in scores], [r["score"] for r in scores]
        if len(set(labels)) != 2:
            raise ValueError("Both classes are required for an evaluation cell.")
        threshold = (select_threshold(labels, values) if split == "validation"
                     else seal["selections"][f"{name}/{key}"]["threshold"])
        value = {"project": cell[0], "level": cell[1], "variant": cell[2], "model": name,
                 "study_sha256": digest(study), "threshold": threshold,
                 "scores_sha256": file_hash(root / "scores" / name / key / f"{split}.json"),
                 "metrics": calculate_metrics(labels, values, threshold)}
        write_json(root / split / name / f"{key}.json", value)
    return {"model": name, "split": split, "cells_complete": len(CELLS)}


def selections(root, study):
    values = {}
    for name in study["config"]["models"]:
        for cell in CELLS:
            key = cell_key(*cell)
            value = read_json(root / "validation" / name / f"{key}.json")
            scores = root / "scores" / name / key / "validation.json"
            if (value["study_sha256"] != digest(study)
                    or value["scores_sha256"] != file_hash(scores)):
                raise ValueError("Validation selection or scores changed.")
            values[f"{name}/{key}"] = value
    return values


def seal(root, study):
    value = {"study_sha256": digest(study), "selections": selections(root, study)}
    path = root / "sealed.json"
    if path.exists() and read_json(path) != value:
        raise ValueError("Existing seal differs; never overwrite it.")
    write_json(path, value)
    return value


def checked_seal(root, study):
    value = read_json(root / "sealed.json")
    if value != {"study_sha256": digest(study), "selections": selections(root, study)}:
        raise ValueError("Sealed validation selections changed.")
    return value


def report(root, study):
    import numpy as np
    import pandas as pd
    from data_contract import baseline_predictions
    from evaluate import final_metrics

    sealed = checked_seal(root, study)
    cells = []
    for name in study["config"]["models"]:
        for cell in CELLS:
            key = cell_key(*cell)
            entry = read_json(root / "test" / name / f"{key}.json")
            path = root / "scores" / name / key / "test.json"
            selection = sealed["selections"][f"{name}/{key}"]
            if (entry["study_sha256"] != digest(study)
                    or entry["scores_sha256"] != file_hash(path)
                    or entry["threshold"] != selection["threshold"]
                    or (entry["project"], entry["level"], entry["variant"], entry["model"])
                    != (*cell, name)):
                raise ValueError("Final score evidence changed.")
            scores = read_json(path)["rows"]
            _, rows = partition(Path(study["source"]["root"]), key, "test")
            if [(r["row_id"], r["label"]) for r in scores] != [
                (r["row_id"], r["label"]) for r in rows
            ]:
                raise ValueError("Final scores differ from the frozen test population.")
            for result in scores:
                validate_score(result)
            labels = np.asarray([r["label"] for r in scores])
            frame = pd.DataFrame({"row_id": [r["row_id"] for r in scores],
                                  f"is_change_text_num_words_{cell[1]}": labels})
            baseline, reference = baseline_predictions(cell[0], cell[1], frame)
            cells.append({**entry, **final_metrics(
                labels, np.asarray([r["score"] for r in scores]), baseline, entry["threshold"],
                study["config"]["bootstrap_samples"], study["config"]["seed"],
            ), "baseline_reference": reference})
    value = {"schema": "slm-story-sufficiency-report-v1", "complete": True,
             "study_sha256": digest(study), "interpretation": study["interpretation"],
             "primary_metric": "trapezoidal AUC-PRC", "cells": cells}
    write_json(root / "report.json", value)
    return {"complete": True, "cells": len(cells), "report": str(root / "report.json")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("plan", "prepare", "profile", "validation", "seal", "test", "report"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--storage", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--model", choices=("phi", "qwen", "gemma"))
    args = parser.parse_args()
    config = configuration(CONFIG)
    root = external_path(args.storage) / "slm-sufficiency-runs" / slug(args.run_id)
    if args.stage in ("profile", "validation", "test") and not args.model:
        parser.error("--model is required for GPU stages.")
    with exclusive_lock(root / ".run.lock"):
        if args.stage in ("plan", "prepare"):
            if not args.source:
                parser.error("--source is required for sizing or preparation.")
            action = plan if args.stage == "plan" else prepare
            result = action(root, args.source, args.cache, config)
        else:
            study = checked_study(root, config, args.cache)
            if args.stage == "profile":
                result = profile(root, args.model, args.cache, config)
            elif args.stage in ("validation", "test"):
                result = evaluate(root, study, args.model, args.cache, args.stage)
            elif args.stage == "seal":
                result = seal(root, study)
            else:
                result = report(root, study)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

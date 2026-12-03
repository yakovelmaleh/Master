"""Conservative per-finding lineage, never subtraction of smell counts."""

from collections import Counter, defaultdict
from difflib import SequenceMatcher

from shared import Incomplete, digest


def bind(finding, index, language):
    entities = index["entities"]
    line = finding.get("line")
    if language == "python":
        kind = ("type" if finding["rule"] in ("R0902", "R0904") else
                "control" if finding["rule"] == "R0916" else "function")
        candidates = [e for e in entities if e["kind"] == kind and
                      e["start"] == line and
                      (kind == "control" or e["qualified"] == finding.get("object"))]
    elif language == "java":
        parts = finding["entity"].split("|")
        owner = parts[0].replace("$", ".")
        method = parts[1] if len(parts) > 1 else ""
        if not method:
            candidates = [e for e in entities if e["kind"] == "type" and
                          (e["qualified"] == owner or e["qualified"].endswith("." + owner))]
        else:
            name = method.split("(", 1)[0].strip()
            candidates = [e for e in entities if e["kind"] == "function" and e["name"] == name and
                          (e["qualified"].rsplit(".", 1)[0] == owner or
                           e["qualified"].rsplit(".", 1)[0].endswith("." + owner))]
    else:
        kinds = {"type"} if finding["rule"] == "CA1501" else (
            {"function"} if finding["rule"] == "CA1502" else {"type", "function", "property", "field"})
        candidates = [e for e in entities if e["kind"] in kinds and e["name_line"] == line]
    if len(candidates) != 1:
        raise Incomplete("ambiguous_native_finding_entity")
    return {**finding, "entity_id": candidates[0]["id"]}


def unique_matches(before, after, key, mapping, used):
    left, right = defaultdict(list), defaultdict(list)
    for identity, entity in before.items():
        if identity not in mapping:
            value = key(entity)
            if value is not None:
                left[value].append(identity)
    for identity, entity in after.items():
        if identity not in used:
            value = key(entity)
            if value is not None:
                right[value].append(identity)
    for value in left.keys() & right.keys():
        if len(left[value]) == len(right[value]) == 1:
            old, new = left[value][0], right[value][0]
            mapping[old] = new
            used.add(new)


def entity_matches(before_indexes, after_indexes, file_pairs):
    before = {(path, e["id"]): {**e, "path": path, "language": index["language"]}
              for path, index in before_indexes.items() for e in index["entities"]}
    after = {(path, e["id"]): {**e, "path": path, "language": index["language"]}
             for path, index in after_indexes.items() for e in index["entities"]}
    mapping, used, uncertain = {}, set(), set()
    renames = {f["before"]: f["after"] for f in file_pairs if f["before"] and f["after"]
               and f["before_language"] == f["after_language"]}
    for old_path, new_path in renames.items():
        old = {k: v for k, v in before.items() if k[0] == old_path}
        new = {k: v for k, v in after.items() if k[0] == new_path}
        unique_matches(old, new, lambda e: (e["kind"], e["qualified"], e["signature"])
                       if e["kind"] != "control" else None, mapping, used)
        unique_matches(old, new, lambda e: (e["kind"], e["qualified"])
                       if e["kind"] != "control" else None, mapping, used)
    unique_matches(before, after, lambda e: (e["language"], e["kind"], e["shape"]), mapping, used)
    while True:
        count = len(mapping)
        old = {k: {**e, "matched_parent": mapping.get((e["path"], e["parent"])) if e["parent"]
                   else (renames.get(e["path"]), None)} for k, e in before.items()}
        new = {k: {**e, "matched_parent": (e["path"], e["parent"])} for k, e in after.items()}
        unique_matches(old, new, lambda e: (e["language"], e["kind"], e["matched_parent"], e["shape"])
                       if e["matched_parent"] and e["matched_parent"][0] else None, mapping, used)
        if len(mapping) == count:
            break
    for old_path, new_path in renames.items():
        if old_path not in before_indexes or new_path not in after_indexes:
            continue
        old_lines, new_lines = before_indexes[old_path]["lines"], after_indexes[new_path]["lines"]
        matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
        for block in matcher.get_matching_blocks():
            for old_id, entity in before.items():
                if (old_id in mapping or old_id[0] != old_path or
                        not block.a < entity["start"] <= entity["end"] <= block.a + block.size):
                    continue
                start = entity["start"] - block.a + block.b
                end = entity["end"] - block.a + block.b
                possible = [k for k, e in after.items() if k not in used and k[0] == new_path and
                            e["start"] == start and e["end"] == end and
                            (e["kind"], e["shape"]) == (entity["kind"], entity["shape"])]
                if len(possible) == 1:
                    mapping[old_id] = possible[0]
                    used.add(possible[0])
        candidates = defaultdict(set)
        old_counts, new_counts = Counter(old_lines), Counter(new_lines)
        for block in matcher.get_matching_blocks():
            for offset in range(block.size):
                anchor = old_lines[block.a + offset]
                if anchor is None or old_counts[anchor] != 1 or new_counts[anchor] != 1:
                    continue
                old_line, new_line = block.a + offset + 1, block.b + offset + 1
                for old_id, entity in before.items():
                    if old_id in mapping or old_id[0] != old_path or not entity["start"] <= old_line <= entity["end"]:
                        continue
                    for new_id, other in after.items():
                        if (new_id not in used and new_id[0] == new_path and entity["kind"] == other["kind"]
                                and other["start"] <= new_line <= other["end"]):
                            candidates[old_id].add(new_id)
        reverse = defaultdict(set)
        for old_id, possibilities in candidates.items():
            for new_id in possibilities:
                reverse[new_id].add(old_id)
        for old_id, possibilities in candidates.items():
            if len(possibilities) == 1:
                new_id = next(iter(possibilities))
                if len(reverse[new_id]) == 1:
                    mapping[old_id] = new_id
                    used.add(new_id)
        for tag, i, j, a, b in matcher.get_opcodes():
            if tag != "replace":
                continue
            old = [k for k, e in before.items() if k not in mapping and k[0] == old_path and
                   e["start"] <= j and e["end"] > i]
            new = [k for k, e in after.items() if k not in used and k[0] == new_path and
                   e["start"] <= b and e["end"] > a]
            for old_id in old:
                for new_id in new:
                    if before[old_id]["kind"] == after[new_id]["kind"]:
                        uncertain.add(("before", old_id))
                        uncertain.add(("after", new_id))
    return mapping, uncertain


def transitions(before, after, before_indexes, after_indexes, file_pairs):
    for side, indexes in (("before", before_indexes), ("after", after_indexes)):
        expected = {f[side]: f[side + "_language"] for f in file_pairs if f[side + "_language"]}
        if set(indexes) != set(expected) or any(
                indexes[path].get("language") != language for path, language in expected.items()):
            raise Incomplete("incomplete_entity_index")
    if any(i["status"] != "complete" for i in [*before_indexes.values(), *after_indexes.values()]):
        raise Incomplete("incomplete_entity_index")
    bound_before = [bind(f, before_indexes[f["path"]], f["language"]) for f in before]
    bound_after = [bind(f, after_indexes[f["path"]], f["language"]) for f in after]
    mapping, uncertain = entity_matches(before_indexes, after_indexes, file_pairs)
    old, new = {}, {}
    for records, destination in ((bound_before, old), (bound_after, new)):
        for f in records:
            key = (f["path"], f["entity_id"], f["target"])
            if key in destination:
                raise Incomplete("multiple_native_findings_for_one_indexed_entity")
            destination[key] = f
    result, matched = [], set()
    for (path, entity, target), finding in old.items():
        counterpart = mapping.get((path, entity))
        key = (*counterpart, target) if counterpart else None
        if key in new:
            matched.add(key)
            result.append({"state": "persisting", "target": target, "before": finding, "after": new[key]})
        else:
            if ("before", (path, entity)) in uncertain:
                raise Incomplete("ambiguous_finding_lineage")
            result.append({"state": "resolved", "target": target, "before": finding, "after": None})
    for key, finding in new.items():
        if key not in matched:
            if ("after", key[:2]) in uncertain:
                raise Incomplete("ambiguous_finding_lineage")
            result.append({"state": "introduced", "target": finding["target"], "before": None, "after": finding})
    return sorted(result, key=digest)

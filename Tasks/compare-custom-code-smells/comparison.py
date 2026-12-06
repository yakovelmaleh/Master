"""Conservative function and literal-occurrence lineage for our own findings."""

import importlib
from pathlib import Path

from tree_sitter import Language, Parser

from protocol import Incomplete, detector, digest, entities, matching


def tokens(node, omitted=None, numbers=False):
    if node.type in detector.COMMENTS:
        return []
    if omitted is not None and node == omitted:
        return ["__name__"]
    if numbers and node.type in detector.NUMBERS:
        return ["__number__"]
    if not node.children:
        return [detector.text(node)]
    return [token for child in node.children for token in tokens(child, omitted, numbers)]


def index(content, language, findings):
    grammar = importlib.import_module("tree_sitter_" + detector.GRAMMARS[language])
    tree = Parser(Language(grammar.language())).parse(content)
    nodes = list(detector.walk(tree.root_node))
    functions, by_location = [], {}
    for node in nodes:
        if node.type not in detector.FUNCTIONS:
            continue
        parts = detector.function_parts(node, language)
        if parts is None:
            continue
        name, parameters, body = parts
        scope, parent = [], None
        ancestor = node.parent
        while ancestor is not None:
            if ancestor.type in detector.FUNCTIONS:
                outer = detector.function_parts(ancestor, language)
                if outer:
                    scope.append(outer[0])
                    if parent is None:
                        parent = f"function:{ancestor.start_point.row + 1}:{ancestor.start_point.column + 1}"
            elif ancestor.type in detector.SCOPE_BARRIERS or ancestor.type in (
                    "namespace_definition", "namespace_declaration"):
                named = ancestor.child_by_field_name("name")
                if named is not None:
                    scope.append(detector.text(named))
            ancestor = ancestor.parent
        line, column = node.start_point.row + 1, node.start_point.column + 1
        identity = f"function:{line}:{column}"
        name_node = node.child_by_field_name("name")
        if name_node is None and language in ("c", "cpp"):
            name_node = parameters.parent.child_by_field_name("declarator")
        item = {"id": identity, "kind": "function", "name": name,
                "qualified": ".".join([*reversed(scope), name]),
                "signature": digest(tokens(parameters)), "parent": parent,
                "start": line, "end": node.end_point.row + 1,
                "shape": digest(tokens(node, name_node)),
                "body_shape": digest(tokens(body))}
        functions.append(item)
        by_location[(line, column)] = (item, body)
    bound = []
    for finding in findings:
        location = (finding["entity"]["line"], finding["entity"]["column"])
        if location not in by_location:
            raise Incomplete("custom_finding_entity_missing")
        item, body = by_location[location]
        value = {**finding, "entity_id": item["id"], "target": finding["rule"]}
        if finding["rule"] == "SYN004":
            candidates = [n for n in detector.walk(body, barriers=True)
                          if n.type in detector.NUMBERS | {
                              "unary_expression", "prefix_unary_expression", "unary_operator"}
                          and (n.start_point.row + 1, n.start_point.column + 1) ==
                          (finding["line"], finding["column"]) and detector.text(n) == finding["value"]]
            if len(candidates) != 1:
                raise Incomplete("ambiguous_literal_location")
            literal = candidates[0]
            statement = literal
            while statement.parent is not None and statement.parent != body:
                if statement.type.endswith(("statement", "declaration")):
                    break
                statement = statement.parent
            value["anchor"] = digest(tokens(statement, numbers=True))
            value["anchor_offset"] = len([n for n in detector.walk(statement)
                                          if not n.children and n.type not in detector.COMMENTS
                                          and n.end_byte <= literal.start_byte])
            value["body_offset"] = len([n for n in detector.walk(body)
                                        if not n.children and n.type not in detector.COMMENTS
                                        and n.end_byte <= literal.start_byte])
        bound.append(value)
    return {"status": "complete", "language": language, "entities": functions,
            "lines": entities.line_hashes(content.decode("utf-8"))}, bound


def literal_pairs(old, new, same_body):
    key = (lambda f: f["body_offset"]) if same_body else (
        lambda f: (f["anchor"], f["anchor_offset"]))
    left, right = {}, {}
    for records, groups in ((old, left), (new, right)):
        for finding in records:
            groups.setdefault(key(finding), []).append(finding)
    result, remaining_old, remaining_new = [], [], []
    for anchor in left.keys() | right.keys():
        before, after = left.get(anchor, []), right.get(anchor, [])
        if before and after:
            if len(before) != 1 or len(after) != 1:
                raise Incomplete("ambiguous_magic_number_lineage")
            result.append(("persisting", before[0], after[0]))
        else:
            remaining_old.extend(before)
            remaining_new.extend(after)
    if remaining_old and remaining_new:
        raise Incomplete("ambiguous_magic_number_replacement")
    return result + [("resolved", f, None) for f in remaining_old] + [
        ("introduced", None, f) for f in remaining_new]


def transitions(before, after, indexes, files):
    mapping, uncertain = matching.entity_matches(indexes["before"], indexes["after"], files)
    groups = {}
    for side, findings in (("before", before), ("after", after)):
        groups[side] = {}
        for finding in findings:
            key = (finding["path"], finding["entity_id"], finding["rule"])
            groups[side].setdefault(key, []).append(finding)
    entity_data = {side: {(path, e["id"]): e for path, ix in indexes[side].items()
                         for e in ix["entities"]} for side in ("before", "after")}
    changes, consumed = [], set()
    for key, old in groups["before"].items():
        counterpart = mapping.get(key[:2])
        other = (*counterpart, key[2]) if counterpart else None
        new = groups["after"].get(other, [])
        if not counterpart and ("before", key[:2]) in uncertain:
            raise Incomplete("ambiguous_function_lineage")
        if new:
            consumed.add(other)
        if key[2] == "SYN004":
            same = bool(counterpart and entity_data["before"][key[:2]]["body_shape"] ==
                        entity_data["after"][counterpart]["body_shape"])
            changes.extend(literal_pairs(old, new, same))
        else:
            if len(old) != 1 or len(new) > 1:
                raise ValueError("Duplicate function-level finding.")
            changes.append(("persisting" if new else "resolved", old[0], new[0] if new else None))
    for key, new in groups["after"].items():
        if key in consumed:
            continue
        if ("after", key[:2]) in uncertain:
            raise Incomplete("ambiguous_function_lineage")
        changes.extend(("introduced", None, f) for f in new)
    return sorted(({"state": state, "target": (old or new)["rule"], "before": old, "after": new}
                   for state, old, new in changes), key=digest)


def compare(proof, source):
    reports, indexes, findings, reasons = {}, {}, {}, []
    for side in ("before", "after"):
        required = {f[side]: f[side + "_language"] for f in proof["files"] if f[side + "_language"]}
        files = {}
        for name, language in required.items():
            report = detector.scan(source / side, [name], language)
            files.update(report["files"])
        reports[side] = files
        indexes[side], findings[side] = {}, []
        for name, report in files.items():
            if report["status"] != "complete":
                reasons.extend(side + ":" + name + ":" + rule + ":" + reason
                               for rule, coverage in report["coverage"].items()
                               for reason in coverage["reasons"])
            else:
                try:
                    item, bound = index((source / side / name).read_bytes(),
                                        report["language"], report["findings"])
                    indexes[side][name] = item
                    findings[side].extend(bound)
                except (Incomplete, ValueError, RecursionError) as error:
                    reasons.append(side + ":" + name + ":index:" + str(error))
    for change in proof["files"]:
        if change["before"] and change["after"] and change["before_language"] != change["after_language"]:
            reasons.append("language_transition_out_of_scope")
    changes = []
    if not reasons:
        try:
            changes = transitions(findings["before"], findings["after"], indexes, proof["files"])
        except Incomplete as error:
            reasons.append(str(error))
    return {"status": "pending" if reasons else "complete", "reasons": sorted(set(reasons)),
            "transitions": changes, "reports": reports, "indexes": indexes}

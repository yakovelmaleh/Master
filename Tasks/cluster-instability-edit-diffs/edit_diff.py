"""Field-aware directional diffs; never substitute labels or unchanged story text."""

from difflib import SequenceMatcher
import re

from diff_contracts import FIELDS, MAX_FIELD_TOKENS

TOKEN = re.compile(r"\w+|[^\w\s]", flags=re.UNICODE)


def field_diff(before, after):
    left, right = list(TOKEN.finditer(before)), list(TOKEN.finditer(after))
    if max(len(left), len(right)) > MAX_FIELD_TOKENS:
        raise ValueError("Field exceeds the diff token bound; no silent truncation.")
    operations = []
    for tag, i, j, a, b in SequenceMatcher(
            None, [m.group() for m in left], [m.group() for m in right],
            autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        operations.append({
            "operation": tag,
            "before_token_span": [i, j], "after_token_span": [a, b],
            "removed": before[left[i].start():left[j - 1].end()] if j > i else "",
            "added": after[right[a].start():right[b - 1].end()] if b > a else "",
            "removed_tokens": j - i, "added_tokens": b - a,
        })
    return operations


def story_diff(fields):
    lines, details = [], {}
    added = removed = 0
    for name in FIELDS:
        before, after = fields[name]["before"], fields[name]["after"]
        operations = field_diff(before, after)
        details[name] = {**fields[name], "operations": operations}
        for operation in operations:
            lines.append(f"FIELD: {name}")
            if operation["removed"]:
                lines.append("REMOVED: " + operation["removed"])
            if operation["added"]:
                lines.append("ADDED: " + operation["added"])
            added += operation["added_tokens"]
            removed += operation["removed_tokens"]
    return {
        "fields": details, "model_text": "\n".join(lines),
        "diff_status": "available" if lines else "no_observable_token_diff",
        "added_tokens": added, "removed_tokens": removed,
    }

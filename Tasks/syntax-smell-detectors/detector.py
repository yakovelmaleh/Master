"""Versioned, syntax-only experimental smells. Never executes subject code."""

import argparse
from decimal import Decimal, InvalidOperation
import hashlib
import importlib
from importlib.metadata import version
import json
from pathlib import Path
import re
import stat
import sys

from tree_sitter import Language, Parser


VERSION = "syntax-smells-v1"
RULES = {
    "SYN001": {"name": "excessive-parameters", "threshold": 5},
    "SYN002": {"name": "excessive-nesting", "threshold": 3},
    "SYN003": {"name": "long-function", "threshold": 50},
    "SYN004": {"name": "magic-number", "allowed_values": [-1, 0, 1]},
}
GRAMMARS = {"java": "java", "python": "python", "csharp": "c_sharp", "c": "c", "cpp": "cpp"}
EXTENSIONS = {".java": "java", ".py": "python", ".cs": "csharp", ".c": "c", ".C": "cpp",
              ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp"}
FUNCTIONS = {"function_definition", "method_declaration", "constructor_declaration",
             "local_function_statement", "destructor_declaration", "operator_declaration",
             "conversion_operator_declaration"}
SCOPE_BARRIERS = FUNCTIONS | {
    "class_declaration", "class_definition", "interface_declaration", "struct_specifier",
    "class_specifier", "lambda", "lambda_expression", "anonymous_method_expression",
    "anonymous_class_body", "class_body",
    "decorated_definition", "enum_declaration", "enum_specifier", "record_declaration",
    "struct_declaration",
}
CONTROLS = {"if_statement", "for_statement", "enhanced_for_statement", "foreach_statement",
            "for_each_statement", "while_statement", "do_statement", "switch_statement",
            "switch_expression", "match_statement", "catch_clause", "except_clause",
            "conditional_expression", "ternary_expression", "for_in_clause", "if_clause"}
NUMBERS = {"integer", "float", "integer_literal", "real_literal", "number_literal",
           "decimal_integer_literal", "hex_integer_literal", "octal_integer_literal",
           "binary_integer_literal", "decimal_floating_point_literal", "hex_floating_point_literal"}
COMMENTS = {"comment", "line_comment", "block_comment"}
PARAMETERS = {"formal_parameter", "spread_parameter", "receiver_parameter", "parameter",
              "parameter_declaration", "optional_parameter_declaration", "variadic_parameter",
              "variadic_parameter_declaration",
              "identifier", "default_parameter", "typed_parameter", "typed_default_parameter",
              "list_splat_pattern", "dictionary_splat_pattern"}
PREPROCESSOR = {"preproc_if", "preproc_ifdef", "preproc_def", "preproc_function_def", "preproc_call"}
MAX_FILE_BYTES = 8 * 1024 * 1024


def walk(node, barriers=False):
    yield node
    for child in node.named_children:
        if not barriers or child.type not in SCOPE_BARRIERS:
            yield from walk(child, barriers)


def text(node):
    return node.text.decode("utf-8")


def function_parts(node, language):
    body = node.child_by_field_name("body")
    if body is None:
        return None
    declaration = node
    if language in ("c", "cpp"):
        declaration = node.child_by_field_name("declarator")
        while declaration is not None and declaration.type != "function_declarator":
            declaration = declaration.child_by_field_name("declarator")
        if declaration is None:
            raise ValueError("Unsupported function declarator.")
        name = declaration.child_by_field_name("declarator")
    else:
        name = node.child_by_field_name("name")
        if name is None and node.type in ("operator_declaration", "conversion_operator_declaration"):
            name = node.child_by_field_name("operator") or node.child_by_field_name("type")
    parameters = declaration.child_by_field_name("parameters")
    if name is None or parameters is None:
        raise ValueError("Unsupported function signature.")
    return text(name), parameters, body


def parameter_count(parameters, language):
    children = [c for c in parameters.named_children if c.type not in COMMENTS]
    if language in ("c", "cpp") and len(children) == 1 and text(children[0]).strip() == "void":
        return 0
    count = sum(c.type in PARAMETERS and (language == "python" or c.type != "identifier") for c in children)
    if language == "csharp":
        # This grammar exposes `params T[] name` as fields on parameter_list.
        count += len(parameters.children_by_field_name("name"))
    count += sum(c.type == "..." for c in parameters.children)
    if language == "c" and any(c.type == "identifier" for c in children):
        raise ValueError("Old-style C function parameters are outside v1.")
    if language in ("c", "cpp") and parameters.parent.type == "function_declarator":
        if language == "c" and not children:
            raise ValueError("C empty parameter list does not specify parameter count.")
    ignored = ({"positional_separator", "keyword_separator"} if language == "python" else set())
    field_nodes = (parameters.children_by_field_name("name") + parameters.children_by_field_name("type")
                   if language == "csharp" else [])
    if any(c.type not in PARAMETERS and c.type not in ignored and c not in field_nodes
           for c in children):
        raise ValueError("Unsupported parameter syntax.")
    return count


def nesting(node, depth=0):
    maximum = depth
    for child in node.named_children:
        if child.type in SCOPE_BARRIERS:
            continue
        increment = int(child.type in CONTROLS)
        # An else-if chain is one decision level, not successive nesting.
        if node.type == child.type == "if_statement" and node.child_by_field_name("alternative") == child:
            increment = 0
        if node.type == "else_clause" and child.type == "if_statement":
            increment = 0
        maximum = max(maximum, nesting(child, depth + increment))
    return maximum


def body_lines(body, language):
    rows = set()
    stack = [body]
    while stack:
        node = stack.pop()
        if node.type in COMMENTS or (node != body and node.type in SCOPE_BARRIERS):
            continue
        if language == "python" and node.type == "expression_statement":
            if node.named_children and node.named_children[0].type in ("string", "concatenated_string"):
                continue
        if node.children:
            stack.extend(node.children)
        elif node.type not in ("{", "}", ";") and text(node).strip():
            rows.update(range(node.start_point.row + 1, node.end_point.row + 2))
    return len(rows)


def constant_initializer(node, body, language):
    current = node.parent
    while current is not None and current != body:
        if current.type in FUNCTIONS:
            break
        if language == "python" and current.type == "assignment":
            left = current.child_by_field_name("left")
            return left is not None and left.type == "identifier" and bool(
                re.fullmatch(r"[A-Z][A-Z0-9_]*", text(left)))
        if current.type in ("local_variable_declaration", "local_declaration_statement", "declaration"):
            modifiers = {text(c) for c in current.named_children
                         if c.type in ("modifiers", "modifier", "type_qualifier", "storage_class_specifier")}
            words = set(" ".join(modifiers).split())
            return bool(words & ({"final"} if language == "java" else
                                 {"const"} if language == "csharp" else {"const", "constexpr"}))
        current = current.parent
    return False


def numeric_value(token, language):
    value = token.lower().replace("_", "").replace("'", "")
    if language == "python":
        if value.endswith("j"):
            raise ValueError("Complex numeric literals are outside v1.")
    hex_number = value.startswith("0x")
    binary = value.startswith("0b")
    floating = ("p" in value if hex_number else
                not binary and ("." in value or "e" in value or
                                (language != "python" and value.endswith(("f", "d", "m")))))
    if floating:
        value = re.sub(r"[fdml]$", "", value) if language != "python" else value
        if hex_number:
            return float.fromhex(value)
        return Decimal(value)
    if language != "python":
        value = re.sub(r"[ulz]+$", "", value)
    if value.startswith(("0x", "0b", "0o")):
        return int(value, 0)
    if language in ("java", "c", "cpp") and len(value) > 1 and value.startswith("0"):
        return int(value, 8)
    return int(value, 10)


def magic_numbers(body, language):
    for node in walk(body, barriers=True):
        if node.type not in NUMBERS or constant_initializer(node, body, language):
            continue
        value = numeric_value(text(node), language)
        location = node
        parent = node.parent
        if parent is not None and parent.type in ("unary_expression", "prefix_unary_expression", "unary_operator"):
            if text(parent).lstrip().startswith("-"):
                value = -value
                location = parent
        if value not in RULES["SYN004"]["allowed_values"]:
            yield location, text(location)


def incomplete(reason, language=None):
    return {"language": language, "status": "incomplete", "findings": [],
            "coverage": {rule: {"status": "incomplete", "reasons": [reason]} for rule in RULES}}


def analyze(content, language, path="<memory>"):
    if language not in GRAMMARS:
        return incomplete("Unsupported or ambiguous language.", language)
    if len(content) > MAX_FILE_BYTES:
        return incomplete("File exceeds 8 MiB limit.", language)
    try:
        content.decode("utf-8-sig")
        grammar = importlib.import_module("tree_sitter_" + GRAMMARS[language])
        tree = Parser(Language(grammar.language())).parse(content)
        if tree.root_node.has_error:
            return incomplete("Syntax tree contains an error or missing node.", language)
        nodes = list(walk(tree.root_node))
        if any(n.type == "compact_constructor_declaration" for n in nodes):
            return incomplete("Implicit record constructor parameters are outside v1.", language)
        if language in ("c", "cpp", "csharp") and any(n.type in PREPROCESSOR for n in nodes):
            return incomplete("Conditional compilation or macro definitions require preprocessing.", language)
        functions = []
        for node in nodes:
            if node.type in FUNCTIONS:
                parts = function_parts(node, language)
                if parts:
                    functions.append((node, parts))
    except (UnicodeError, ValueError, RecursionError) as error:
        return incomplete(str(error), language)
    result = {"language": language, "status": "complete", "findings": [],
              "coverage": {rule: {"status": "complete", "reasons": []} for rule in RULES},
              "function_count": len(functions)}
    for node, (name, parameters, body) in functions:
        entity = {"name": name, "line": node.start_point.row + 1,
                  "column": node.start_point.column + 1, "end_line": node.end_point.row + 1}
        for rule in RULES:
            try:
                if rule == "SYN004":
                    hits = [(location, literal, None) for location, literal in magic_numbers(body, language)]
                else:
                    measure = (parameter_count(parameters, language) if rule == "SYN001" else
                               nesting(body) if rule == "SYN002" else body_lines(body, language))
                    threshold = RULES[rule]["threshold"]
                    hits = [(node, measure, threshold)] if measure > threshold else []
                for location, value, threshold in hits:
                    result["findings"].append({
                        "rule": rule, "path": path, "entity": entity,
                        "line": location.start_point.row + 1, "column": location.start_point.column + 1,
                        "value": value, "threshold": threshold,
                    })
            except (ValueError, InvalidOperation, OverflowError, RecursionError) as error:
                result["coverage"][rule]["status"] = "incomplete"
                result["coverage"][rule]["reasons"].append(f"{name}: {error}")
                result["status"] = "incomplete"
    # A partial rule/file result is not a usable zero or a complete finding list.
    result["findings"] = [f for f in result["findings"]
                          if result["coverage"][f["rule"]]["status"] == "complete"]
    return result


def scan(root, requested, language=None):
    root = root.resolve()
    files = {}
    for name in sorted(set(requested)):
        relative = Path(name)
        path = root / relative
        lang = language or EXTENSIONS.get(path.suffix) or EXTENSIONS.get(path.suffix.lower())
        if relative.is_absolute() or ".." in relative.parts or not path.resolve().is_relative_to(root):
            raise ValueError("Requested file escapes source root.")
        if any(p.is_symlink() for p in (path, *path.parents) if p != root and root in p.parents):
            files[name] = incomplete("Symlinks are not analyzed.", lang)
            continue
        try:
            metadata = path.stat()
            if not stat.S_ISREG(metadata.st_mode):
                files[name] = incomplete("Not a regular file.", lang)
                continue
            if metadata.st_size > MAX_FILE_BYTES:
                files[name] = incomplete("File exceeds 8 MiB limit.", lang)
                continue
            data = path.read_bytes()
            files[name] = {**analyze(data, lang, name), "sha256": hashlib.sha256(data).hexdigest()}
        except OSError as error:
            files[name] = incomplete(type(error).__name__, lang)
    packages = {"tree-sitter": version("tree-sitter")}
    packages.update({f"tree-sitter-{name.replace('_', '-')}":
                     version(f"tree-sitter-{name.replace('_', '-')}")
                     for name in GRAMMARS.values()})
    fingerprint = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    return {"schema": VERSION, "detector_sha256": fingerprint, "packages": packages,
            "rules": RULES, "scope": "named function bodies; raw-source syntax only",
            "status": "complete" if files and all(v["status"] == "complete" for v in files.values())
            else "incomplete", "files": files}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--language", choices=GRAMMARS, help="Required for ambiguous .h files.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("files", nargs="+", help="Explicit root-relative files; missing is never clean.")
    args = parser.parse_args()
    result = scan(args.root, args.files, args.language)
    with args.output.open("x") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")
    return 0 if result["status"] == "complete" else 2


if __name__ == "__main__":
    sys.exit(main())

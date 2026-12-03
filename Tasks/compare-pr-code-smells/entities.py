"""Static entity/location indexes; subject modules are never imported."""

import ast
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tokenize


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def line_hashes(text):
    return [digest(line.strip()) if len(line.strip()) >= 8 and
            not line.lstrip().startswith(("#", "//", "/*", "*")) else None
            for line in text.splitlines()]


def python_index(text):
    tree = ast.parse(text)
    entities = []

    def visit(node, scope, parent):
        kind = ("type" if isinstance(node, ast.ClassDef) else
                "function" if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else
                "control" if isinstance(node, ast.If) else None)
        if kind:
            name = getattr(node, "name", "<if>")
            qualified = ".".join([*scope, name])
            identity = f"{kind}:{node.lineno}:{node.col_offset}"
            normalized = copy.deepcopy(node)
            if hasattr(normalized, "name"):
                normalized.name = "__declaration__"
            parameters = ast.dump(node.args, include_attributes=False) if kind == "function" else ""
            entities.append({
                "id": identity, "kind": kind, "name": name, "qualified": qualified,
                "signature": parameters, "start": node.lineno, "end": node.end_lineno,
                "name_line": node.lineno, "parent": parent,
                "shape": digest(ast.dump(normalized, include_attributes=False)),
            })
            parent = identity
            if kind != "control":
                scope = [*scope, name]
        for child in ast.iter_child_nodes(node):
            visit(child, scope, parent)

    visit(tree, [], None)
    return {"entities": entities, "lines": line_hashes(text)}


TYPE_NODES = {"class_declaration", "interface_declaration", "enum_declaration",
              "record_declaration", "struct_declaration", "annotation_type_declaration"}
FUNCTION_NODES = {"method_declaration", "constructor_declaration", "compact_constructor_declaration",
                  "destructor_declaration", "operator_declaration", "conversion_operator_declaration",
                  "local_function_statement"}
PROPERTY_NODES = {"property_declaration", "indexer_declaration", "event_declaration"}
COMMENT_NODES = {"comment", "line_comment", "block_comment"}


def syntax_index(text, language):
    from tree_sitter import Language, Parser
    if language == "java":
        import tree_sitter_java as grammar
    else:
        import tree_sitter_c_sharp as grammar
    parser = Parser(Language(grammar.language()))
    tree = parser.parse(text.encode("utf-8"))
    if tree.root_node.has_error:
        raise ValueError("Syntax grammar could not fully parse the file.")
    entities = []

    def tokens(node, omitted=None):
        if node.type in COMMENT_NODES:
            return []
        if omitted is not None and node.start_byte == omitted.start_byte and node.end_byte == omitted.end_byte:
            return ["__declaration__"]
        if not node.children:
            return [node.text.decode("utf-8")]
        return [token for child in node.children for token in tokens(child, omitted)]

    def visit(node, scope, parent):
        kind = ("type" if node.type in TYPE_NODES else
                "function" if node.type in FUNCTION_NODES else
                "property" if node.type in PROPERTY_NODES else None)
        if node.type == "variable_declarator" and node.parent and node.parent.parent:
            if node.parent.parent.type in ("field_declaration", "event_field_declaration"):
                kind = "field"
        name_node = node.child_by_field_name("name")
        if kind and name_node is not None:
            name = name_node.text.decode("utf-8")
            identity = f"{kind}:{node.start_point.row + 1}:{node.start_point.column}"
            parameters = node.child_by_field_name("parameters")
            entities.append({
                "id": identity, "kind": kind, "name": name,
                "qualified": ".".join([*scope, name]),
                "signature": digest(tokens(parameters)) if parameters else "",
                "start": node.start_point.row + 1, "end": node.end_point.row + 1,
                "name_line": name_node.start_point.row + 1, "parent": parent,
                "shape": digest(tokens(node, name_node)),
            })
            parent = identity
            if kind in ("type", "function"):
                scope = [*scope, name]
        for child in node.named_children:
            visit(child, scope, parent)

    visit(tree.root_node, [], None)
    return {"entities": entities, "lines": line_hashes(text)}


def index_file(path, language):
    content = path.read_bytes()
    if len(content) > 64 * 1024**2:
        raise ValueError("Changed source file exceeds the indexing size limit.")
    if language == "python":
        encoding, _ = tokenize.detect_encoding(io.BytesIO(content).readline)
        text = content.decode(encoding)
        result = python_index(text)
    else:
        result = syntax_index(content.decode("utf-8-sig"), language)
    return {"status": "complete", "sha256": hashlib.sha256(content).hexdigest(),
            "language": language, **result}


def main():
    source, requests, output = map(Path, sys.argv[1:])
    result = {}
    for name, language in json.loads(requests.read_text()).items():
        path = source / name
        if not path.resolve().is_relative_to(source.resolve()) or path.is_symlink():
            raise ValueError("Entity index path escaped the source snapshot.")
        try:
            result[name] = index_file(path, language)
        except (SyntaxError, UnicodeError, ValueError, RecursionError, tokenize.TokenError) as error:
            result[name] = {"status": "incomplete", "reason": type(error).__name__ + ": " + str(error).splitlines()[0]}
    output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

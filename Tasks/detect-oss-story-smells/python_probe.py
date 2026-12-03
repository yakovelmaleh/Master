"""Controlled coverage instrumentation, loaded only by this task's Pylint runner."""

from pathlib import Path

import astroid
from pylint.checkers import BaseChecker


class CoverageProbe(BaseChecker):
    name = "study-coverage"
    msgs = {
        "I9901": ("%s", "study-file-visited", "Record the files visited by Pylint."),
        "I9902": ("%s", "study-unresolved-base", "An unresolved class base prevents complete structural coverage."),
    }

    def leave_module(self, node):
        self.add_message("study-file-visited", node=node, args=str(Path(node.file).resolve()))

    def visit_classdef(self, node):
        def check_bases(current, seen):
            if current in seen:
                return
            seen.add(current)
            for base in current.bases:
                values = list(base.infer())
                if not values or any(v is astroid.Uninferable or not isinstance(v, astroid.nodes.ClassDef)
                                     for v in values):
                    raise ValueError("Unresolved class base")
                for value in values:
                    check_bases(value, seen)

        try:
            check_bases(node, set())
        except (astroid.AstroidError, ValueError, RecursionError):
            self.add_message("study-unresolved-base", node=node, args=node.name)


def register(linter):
    linter.register_checker(CoverageProbe(linter))

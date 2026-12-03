"""Authored qualification fixtures; never execute the subject functions."""

from pathlib import Path


def python_fixture(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    lines = ["def many_args(a, b, c, d, e, f):", "    return a + b + c + d + e + f", "",
             "def many_locals():",
             *[f"    value_{i} = {i}" for i in range(16)],
             "    return " + " + ".join(f"value_{i}" for i in range(16)), "",
             "def many_returns(value):"]
    for i in range(7):
        lines += [f"    if value == {i}:", f"        return {i}"]
    lines += ["    return -1", "", "def many_branches(value):"]
    for i in range(14):
        lines += [f"    {'if' if i == 0 else 'elif'} value == {i}:", f"        result = {i}"]
    lines += ["    else:", "        result = -1", "    return result", "",
              "def many_statements():", "    value = 0",
              *(["    value += 1"] * 60), "    return value", "",
              "def many_booleans(a, b, c, d, e, f):",
              "    if a and b and c and d and e and f:", "        return 1", "    return 0", "",
              "class ManyAttributes:", "    def __init__(self):",
              *[f"        self.attribute_{i} = {i}" for i in range(8)], "",
              "class ManyMethods:"]
    for i in range(21):
        lines += [f"    def method_{i}(self):", f"        return {i}", ""]
    (root / "bad.py").write_text("\n".join(lines) + "\n")
    (root / "clean.py").write_text("def increment(value):\n    return value + 1\n")


def csharp_fixture(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    lines = ["namespace Qualification {", "public class Root {}"]
    for i in range(7):
        lines.append(f"public class Level{i} : {'Root' if i == 0 else 'Level' + str(i - 1)} {{}}")
    for i in range(110):
        lines.append(f"public class UsedType{i} {{}}")
    lines += ["public class Coupled {"]
    lines += [f"public UsedType{i} Value{i};" for i in range(110)]
    lines += ["}", "public class Complex {", "public int Evaluate(int value) {"]
    lines += [f"if (value == {i}) return {i};" for i in range(180)]
    lines += ["return -1;", "}", "}", "}"]
    (root / "Bad.cs").write_text("\n".join(lines) + "\n")
    (root / "Clean.cs").write_text("namespace Qualification { public class Clean { "
                                 "public int Increment(int value) { return value + 1; } } }\n")

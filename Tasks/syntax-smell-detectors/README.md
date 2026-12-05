# Syntax-only smell detector experiment (v1)

This task demonstrates four measurable rules for **Java, Python, C#, C and C++**.
It is a separate experiment, not a replacement for the study's approved detector
catalog. It does not modify the frozen 860-story cohort, partitions, primary
labels, active cluster run, or prior checkpoints. Large Class, Switch Statements,
semantic analysis, model training and cohort expansion are out of scope.

## Files and process

- `detector.py`: parsing, language adapters, four rules, coverage and JSON CLI.
- `requirements.txt`: exact parser/library versions (Python 3.10+).
- `test_detector.py`: positive, negative, boundary, numeric, language-specific,
  failure-isolation, CLI and input-safety controls.

Tree-sitter builds a syntax tree; subject code, imports, build systems and hooks
are **never executed**. All results are raw-source syntax measurements, not
compiler validation or evidence of behavior at runtime.

## Operational definitions

These are explicit experimental definitions, not universal formal definitions
of smells and not equivalent implementations of Pylint, Designite or NetAnalyzers.
Thresholds are initial research choices, not empirically calibrated cutoffs.
Changing definitions or thresholds requires a new detector version and new outputs.

| ID | Definition | Finding condition |
|---|---|---|
| SYN001 | Number of syntactically declared parameters of a named function with a body. Count receiver/self, variadic slots and parameter packs as declared slots; ignore Python `/` and bare `*`; C/C++ `(void)` is zero. | More than 5 |
| SYN002 | Maximum nested control depth within the body: if, loops, switch/match, catch/except, ternary expressions and comprehension control clauses. Else-if chains share one level. `try`, `else`, `finally`, `with` and ordinary blocks add no level. | More than 3 |
| SYN003 | Number of physical body lines occupied by noncomment tokens, excluding brace/semicolon-only lines, nested function/type/lambda bodies and Python standalone string expressions. Multiline tokens occupy every spanned line. Multiple statements on one line count once. | More than 50 |
| SYN004 | Each numeric literal in a function body, other than the allowed values or syntactically named constant initializers. One finding per literal occurrence, not per function. | Value is not -1, 0 or 1 |

### Language and scope details

- Analyze named functions/methods, explicit constructors, C++ operators,
  C# operators/conversions/local functions and expression-bodied methods where
  their signatures are represented by the supported grammar. Bodyless declarations,
  lambdas, property accessors and module/class field initializers are not targets.
  Nested named functions are measured independently, not added to their parent.
- Compact Java record constructors are unknown: implicit parameters require
  additional handling. Old-style/unspecified C parameters are unknown for SYN001.
- For SYN004, Java `final`, C# `const`, C/C++ `const`/`constexpr` local declarations
  and Python assignments to a single `UPPER_CASE` identifier are syntactic constant
  exceptions. No constant propagation or verification of immutability is attempted.
  All numeric expressions within those initializers are excluded.
- Binary, octal, hexadecimal, separators and standard numeric suffixes are handled
  without evaluating source expressions. Unary minus is included in the finding
  location. Decimal floating tokens use decimal arithmetic; hexadecimal floating
  tokens use Python's binary float conversion. This is not a model of every
  language's numeric type/rounding rules. Unsupported numeric forms (e.g. complex
  Python or C++ user-defined literals) make SYN004 unknown, not clean.
- Default arguments, annotations and decorators are outside body-only SYN004.
  Numeric array elements, indices and loop bounds have no special exemption.
- C/C++/C# conditional-compilation and macro-definition nodes make the file
  incomplete. Includes are not resolved. There is no preprocessing, type binding,
  cross-file resolution, inheritance/coupling/cohesion analysis or build execution.
  Thus even a successfully parsed file is only covered under this syntax protocol.
- `.h` is ambiguous and requires `--language c` or `--language cpp`.
- UTF-8 input only; syntax errors/missing nodes, unreadable/oversized files and
  symlinks are unknown. Maximum input size is 8 MiB per file.

## Commands

Run from this task directory, using an isolated environment:

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip --isolated install --index-url https://pypi.org/simple -r requirements.txt
.venv/bin/python -m unittest -q test_detector
.venv/bin/python detector.py --root /path/to/snapshot --output /outside/snapshot/report.json src/A.java src/helper.py
.venv/bin/python detector.py --root /path/to/snapshot --language cpp --output /outside/snapshot/header.json include/A.h
```

Inputs are an **explicit inventory** of root-relative files. Missing requested
files stay in the report. Parent traversal and absolute paths are rejected.
No automatic language guessing for headers and no silent directory filtering.
Output creation is exclusive: an existing report is never overwritten.
Exit 0 means all requested files/rules are covered under the declared scope;
exit 2 means at least one result is incomplete. Findings themselves do not fail
the command. Configuration/unexpected failures terminate without a success claim.

## Output and use in comparisons

Each JSON report contains the detector version/source hash, exact parser versions,
rule definitions, source SHA256, per-file/per-rule coverage with reasons, and
individual findings (rule, path, entity, line/column, measured value/literal and
threshold). Locations use 1-based lines and UTF-8 byte columns. Findings for an incomplete rule/file are withheld; complete rules in
that file remain available. No overall zero is inferred from partial coverage.

Run the same version on both pinned PR snapshots with their respective explicit
file inventories and keep separate reports. **This prototype does not yet produce
introduced/resolved/persisting transitions or primary story labels.** Integrating
its findings into the comparison matcher needs separate qualification, especially
when entity signatures or names change. Equal finding counts do not prove
persistence. Successful syntax parsing is not equivalent to compiler coverage.

Existing tools remain useful cross-checks, not interchangeable ground truth.
Disagreements need manual inspection with each tool's definition and scope in view.

## Initial real-file feasibility check

For [IoTDB PR #6737](https://github.com/apache/iotdb/pull/6737), the three changed
Java files were downloaded at the verified comparison base
`58048ecfa6f378a75e61479b90670d5f779671ba` and head
`28ba8251d31c5a77b6e1028d94f3087dd53c57a0`, with source checksums recorded.
All three files have complete coverage under this limited syntax protocol on
both sides. Each side has two SYN001 findings (8-parameter constructors
`QueryExecution` and `ClusterScheduler`) and one SYN002 finding
(`QueryExecution.getExecutionResult`, depth 4), with no SYN003/SYN004 findings.
The reported head-side parameters and nested controls were checked against the
source. These are **per-side observations**, not qualified transition labels or
evidence that the native detector's broader catalog is complete.

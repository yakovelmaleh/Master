# Isolated Java numeric-literal repair

This task reproduces and repairs a specific DesigniteJava Community failure:
binary tokens fall through to decimal parsing; large hexadecimal integers exceed
`Long.parseLong`; hex floating tokens are treated as integers. Exceptions cause
the comparison adapter to withhold snapshot coverage. Affected PRs are unknown,
not clean, even if the native process prints `Done`.

The repair parses integer source tokens by radix with `BigInteger`, and floating
tokens with Java floating parsers. It retains native 0/1 and array-initializer
exceptions. Unary signs remain governed by the unchanged native AST visitor.
Invalid tokens still fail; no source files or warning logs are rewritten.
This fixes numeric literal handling, not memory overflow, ambiguous attribution,
unsupported syntax, missing history or every other detector limitation.

## Contents

- `build.py`: verifies the original JAR and clean upstream commit; changes only
  `isNotZeroOrOne`, adds a numeric helper, compiles with Java 8 bytecode and checks
  every non-target method's disassembly against the original (normalizing only
  constant-pool indices). Produces a new JAR, never overwrites the original.
- `JavaNumericLiteral.java`: independently authored numeric-token helper.
- `NumericLiteralTest.java`: binary/octal/hex/float/overflow/invalid-token controls.
- `qualify.py`: reproduces the old native failure, requires corrected findings and
  full fixture coverage, compares all four native CSV reports on ordinary controls.
- `smoke_pr.py`: consumes a checksum-verified prepared merged-PR proof, analyzes
  both full pinned repository snapshots in an isolated output, uses the existing
  conservative finding matcher and verifies checkpoint reuse. Optional replay
  reparses verified saved native reports without rerunning the native detector.
- `test_replay.py`: rejects changed tool profiles and changed snapshot inventories
  before saved reports can be used; checks compatibility with the existing
  comparison side-checkpoint reader without native re-execution.

The comparison task also retains native root-cause reasons in future result
records, alongside `uncovered_changed_file`. Its completeness gate is not relaxed.
The Java adapter recognizes Designite's `(default package)` marker only for
actual unqualified declarations; unresolved and ambiguous entities remain blocked.
Non-UTF-8 Java source now produces an explicit `source_encoding:<path>` incomplete
reason instead of aborting a batch with an uncaught decoding exception. It is not
silently decoded with a guessed encoding.
Recognized native analysis-gap handling also accepts the exact qualified repaired
JAR checksum, not arbitrary binaries with its filename. Recognized gaps retain
unknown labels; unknown errors and licensing failures remain hard failures.

## Provenance and license

Original JAR SHA256:
`92b17ae9d286a6d932d3bc67a5b1763e876ea4776275619a18fb3ede48765dc4`.

Upstream: <https://github.com/tushartushar/DesigniteJava>,
commit `bf0a8c5c9b051e3315735abce3c0af32536696e4`, under Apache-2.0.
This same-era source is checked against the pinned binary's non-target bytecode;
current upstream source is not binary-compatible. Upstream license and any NOTICE
are copied into the build output. Preserve those files and `manifest.json` when
distributing the repaired JAR. The manifest explicitly identifies our modification.

Source syntax reference: Java Language Specification
[integer literals](https://docs.oracle.com/javase/specs/jls/se8/html/jls-3.html#jls-3.10.1)
and [floating-point literals](https://docs.oracle.com/javase/specs/jls/se8/html/jls-3.html#jls-3.10.2).

## Build and qualification

Use an allocated worker for native analysis, not a cluster login node. Supply
absolute paths; every output directory must be new.

```sh
git clone https://github.com/tushartushar/DesigniteJava.git /scratch/designite-source
git -C /scratch/designite-source checkout --detach bf0a8c5c9b051e3315735abce3c0af32536696e4
python build.py --original /tools/DesigniteJavaCommunity.jar \
  --source /scratch/designite-source --jdk /tools/jdk-11 --output /results/repair-build
python qualify.py --runtime /path/to/pinned/Master \
  --profile /profiles/java-community-linux.json --original /tools/DesigniteJavaCommunity.jar \
  --build /results/repair-build --jdk /tools/jdk-11 --output /results/repair-qualification
python smoke_pr.py --runtime /path/to/pinned/Master \
  --qualification /results/repair-qualification --build /results/repair-build \
  --proof /existing/prepared/pairs/KEY/proof.json \
  --tools /tools/oss-860-v1 --parser-tools /tools/pr-delta-parsers-v1 \
  --jdk /tools/jdk-11 --scratch /scratch --output /results/isolated-pr-smoke
```

Runtime dependencies are the existing pinned comparison/runtime environment.
`smoke_pr.py` uses sibling `compare-pr-code-smells` and `detect-oss-story-smells`
task directories. Native subprocesses use the existing credential-free environment.
Snapshots are bounded, safely extracted, verified against frozen blob identities,
analyzed one at a time and removed from scratch by the existing snapshot pipeline.

To apply a corrected adapter to an earlier repaired-binary smoke, use the same
command with a **new** `--output` and
`--reparse-from /results/previous-repaired-pr-smoke`. Replay requires identical
profile and PR-proof fingerprints, verifies the previous bundles and every
artifact checksum, downloads the pinned snapshots and requires the original
source inventory/hashes. It rechecks native error logs before reparsing CSVs.
Replay is Java-only and records its prior-run/record and new-runtime provenance.
It cannot turn reports from the original broken binary into repaired results.

## Outputs and rollout boundary

Build: repaired JAR, patched source, compiled classes, copied LICENSE/NOTICE,
`manifest.json` with input/output checksums and bytecode-preservation assertion.
Qualification: native CSVs/logs, hashes, `qualification.json` and a distinct
`profile.json`. Smoke: before/after audit bundles, comparison records, `run.json`,
and `smoke.json` with status, reasons and individual-transition totals.
Smoke exit 2 means incomplete, not successful labeling.

## Real-PR acceptance

For [IoTDB PR #6737](https://github.com/apache/iotdb/pull/6737), the original
detector failed on numeric literals. The repaired binary analyzed both full
pinned snapshots, exposing a second adapter issue: attribution of
`(default package).MavenWrapperDownloader`. With the corrected alias, the
hash-verified repaired reports were replayed successfully against the same
snapshots:

- Before: `58048ecfa6f378a75e61479b90670d5f779671ba`.
- After: `28ba8251d31c5a77b6e1028d94f3087dd53c57a0`.
- Both sides and the comparison are complete for the approved changed-file
  catalog: **0 introduced, 0 resolved, 15 persisting individual findings**.
- Reading the new checkpoints again reproduced the comparison exactly.

Qualification job `25149093` passed 33 runtime regressions and the original/new
native fixtures, including a default-package control. Replay job `25149188`
completed successfully, with output in
`experiments/numeric-repair-v1/smoke-iotdb6737-v3` under the cluster's
`master-code-smells` storage. Earlier experiment outputs remain preserved.
This recovers one concrete failure case, not every incomplete production story.
The syntax-only prototype uses different definitions and is not interchangeable
with these native findings.

These are **experimental outputs**. They do not update installed production tools,
the existing 860-story run, frozen partitions, existing results or study gates.
The generated profile is not automatically promoted into the production qualified
tool store. Any rollout requires review, full comparison qualification under the
new binary/profile fingerprint and a new output directory. Never reuse old
detector results as though they came from the repaired binary.
For production comparison against the frozen cohort, keep the original
`--parent-repo` and explicitly select the reviewed adapter with `--java-adapter`
as documented in the sibling comparison task. Qualify that exact combination
before processing; do not point the frozen-parent argument at the repair checkout.

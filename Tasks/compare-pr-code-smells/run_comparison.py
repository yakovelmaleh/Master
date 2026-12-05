#!/usr/bin/env python3
"""Versioned before/after comparisons for the approved merged-PR cohort."""

import argparse
from pathlib import Path
import time

import pairs
import parser_tools
from shared import REPO, population, runtime, write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("setup", "prepare", "qualify", "process"), required=True)
    for name in ("parser-tools", "tools", "parent-repo", "study", "analysis", "output", "storage", "java-profile"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--java-adapter", type=Path,
                        help="Reviewed Java adapter source; the frozen parent runtime remains unchanged.")
    parser.add_argument("--scratch", type=Path, default=Path("/tmp"))
    parser.add_argument("--source", choices=tuple(population.EXPECTED))
    parser.add_argument("--story")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive.")
    args.scratch = args.scratch.resolve()
    if not args.scratch.is_dir() or args.scratch.is_relative_to(Path.home()):
        parser.error("--scratch must exist outside the home directory.")
    if args.stage == "setup":
        if args.parser_tools is None:
            parser.error("--parser-tools is required.")
        parser_tools.setup(args.parser_tools.resolve())
        return
    required = ["parent_repo"]
    if args.stage != "qualify":
        required += ["study", "analysis", "output"]
    if args.stage in ("qualify", "process"):
        required += ["tools", "parser_tools", "storage", "java_profile"]
    for name in required:
        if getattr(args, name) is None:
            parser.error("--" + name.replace("_", "-") + " is required.")
        setattr(args, name, getattr(args, name).resolve())
    common, evidence, detectors, _ = runtime(args.parent_repo, args.java_adapter)
    if args.stage == "qualify":
        import qualification
        with common.lock(args.parser_tools / "comparison-qualification.lock"):
            qualification.qualify(args, common, detectors)
        return
    protected = [args.study, args.analysis, args.parent_repo, REPO]
    protected.extend(p for p in (args.tools, args.parser_tools) if p)
    if any(args.output.is_relative_to(p) or p.is_relative_to(args.output) for p in protected):
        parser.error("Output must be outside the frozen inputs and parent checkout.")
    with common.lock(args.output / "process.lock"):
        write(args.output / "status.json", {"state": "running", "stage": args.stage, "started_at": time.time()})
        try:
            if args.stage == "prepare":
                selection = pairs.select(args.study, args.analysis, common, evidence)
                pairs.prepare(args.output, selection, pairs.GitHub())
            else:
                import workflow
                workflow.process(args, common, evidence, detectors)
        except Exception as error:
            write(args.output / "status.json", {"state": "failed", "stage": args.stage,
                                               "error_type": type(error).__name__, "finished_at": time.time()})
            raise
        write(args.output / "status.json", {"state": "succeeded", "stage": args.stage, "finished_at": time.time()})


if __name__ == "__main__":
    main()

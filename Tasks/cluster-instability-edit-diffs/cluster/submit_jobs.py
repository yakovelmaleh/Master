#!/usr/bin/env python3
"""Submit one explicit edit-diff stage without importing scientific libraries."""

import argparse
from pathlib import Path
import re
import shlex
import subprocess
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diff_contracts import (  # noqa: E402
    TASK, REPO, code_hash, digest, exclusive_lock, external_path, read_json,
    run_contract, slug, write_json,
)


def directive(value):
    if not value or any(c.isspace() for c in value) or "#" in value:
        raise ValueError("Invalid SLURM directive.")
    return value


def render(args, logs, fingerprint):
    command = [
        "python", "-u", str(TASK / "run_edit_diffs.py"), "--stage", args.stage,
        "--run-id", args.run_id, "--output-root", str(args.output_root),
        "--expected-code-sha256", fingerprint,
    ]
    if args.cache:
        command += ["--cache", str(args.cache)]
    lines = [
        "#!/usr/bin/env bash", f"#SBATCH --job-name=master-hf-edit-diffs-{args.stage}",
        "#SBATCH --partition=" + directive(args.partition),
        "#SBATCH --time=" + ("02:00:00" if args.stage == "prepare" else "04:00:00"),
        "#SBATCH --mem=16G", "#SBATCH --cpus-per-task=4", "#SBATCH --ntasks=1",
        "#SBATCH --output=" + directive(str(logs / "slurm-%j.out")),
        "#SBATCH --error=" + directive(str(logs / "slurm-%j.err")),
        "#SBATCH --mail-user=" + directive(args.mail_user), "#SBATCH --mail-type=ALL",
    ]
    if args.stage == "embed":
        lines.append("#SBATCH --gres=" + directive(args.gres))
    lines += [
        "set -euo pipefail", "umask 077", "cd " + shlex.quote(str(REPO)),
        'echo "SLURM_JOB_ID=${SLURM_JOB_ID}"', "date -u",
        "module load " + shlex.quote(args.module),
        "source activate " + shlex.quote(args.conda_env),
        "export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false",
        "export OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4",
        "export PYTHONDONTWRITEBYTECODE=1",
    ]
    if args.stage != "embed":
        lines.append('export CUDA_VISIBLE_DEVICES=""')
    return "\n".join(lines + [shlex.join(command), ""])


def submit(args):
    args.run_id = slug(args.run_id)
    args.output_root = external_path(args.output_root)
    root = args.output_root / args.run_id
    if args.stage == "embed":
        if not args.cache or not args.gres or not re.fullmatch(r"gpu(?::[A-Za-z0-9_-]+)?:1", args.gres):
            raise ValueError("Embedding needs an existing --cache and exactly one --gres gpu:<type>:1.")
        args.cache = external_path(args.cache)
        if args.cache == root or args.cache in root.parents or root in args.cache.parents:
            raise ValueError("Cache and output must be separate.")
    elif args.cache or args.gres:
        raise ValueError("Prepare/cluster/density are CPU-only; omit --cache and --gres.")
    fingerprint = code_hash()
    submission = TASK / "cluster_runs" / f"{args.run_id}-{args.stage}-{uuid.uuid4().hex[:8]}"
    script = render(args, submission / "logs", fingerprint)
    if args.dry_run:
        print(script)
        return
    if args.stage == "prepare":
        if root.exists():
            raise ValueError("Run already exists; do not overwrite it.")
    else:
        run = read_json(root / "run.json")
        if run != run_contract(args.run_id):
            raise ValueError("Run configuration/code differs from this checkout.")
        prerequisite = "prepare" if args.stage == "embed" else "embed"
        state = read_json(root / f"{prerequisite}_status.json")
        if state["status"] != "succeeded" or state["run_sha256"] != digest(run):
            raise ValueError(f"Complete the matching {prerequisite} stage first.")
        existing = root / f"{args.stage}_status.json"
        if existing.exists() and (args.stage in ("cluster", "density") or read_json(existing)["status"] == "succeeded"):
            raise ValueError("Stage already produced output; do not duplicate it.")
    with exclusive_lock(Path.home() / ".cache/master-hf/submission.lock"):
        active = subprocess.check_output(["squeue", "--me", "--noheader", "--format=%j"], text=True)
        if any(name.strip().startswith("master-hf-") for name in active.splitlines()):
            raise ValueError("Another Master HF job is active; wait before submitting.")
        submission.mkdir(parents=True, exist_ok=False)
        (submission / "logs").mkdir()
        path = submission / "submit.sbatch"
        path.write_text(script)
        plan = {
            "run_id": args.run_id, "stage": args.stage, "outputs": str(root),
            "code_sha256": fingerprint, "status": "submitting",
            "stdout": str(submission / "logs/slurm-%j.out"),
            "stderr": str(submission / "logs/slurm-%j.err"),
        }
        write_json(submission / "job_manifest.json", plan)
        try:
            job_id = subprocess.check_output(["sbatch", "--parsable", str(path)], text=True).strip().split(";")[0]
            if not job_id.isdigit():
                raise ValueError("Submission response unclear; inspect squeue before retrying.")
        except (OSError, ValueError, subprocess.CalledProcessError):
            write_json(submission / "job_manifest.json", {**plan, "status": "submission_unconfirmed"})
            raise
        write_json(submission / "job_manifest.json", {**plan, "status": "submitted", "job_id": job_id})
        print(f"Submitted {job_id}\nManifest: {submission / 'job_manifest.json'}")
        print(f"Logs: {submission / 'logs'}\nResults: {root}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("prepare", "embed", "cluster", "density"), required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output-root", type=Path, default=Path.home() / "master-hf/edit-diff-clusters")
    parser.add_argument("--partition", required=True)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--gres")
    parser.add_argument("--module", default="anaconda")
    parser.add_argument("--conda-env", default="master-hf")
    parser.add_argument("--mail-user", default="yakovelm@post.bgu.ac.il")
    parser.add_argument("--dry-run", action="store_true")
    try:
        submit(parser.parse_args())
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()

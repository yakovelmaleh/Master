#!/usr/bin/env python3
"""Submit one CPU job for the task's explicitly approved population and counts."""

import argparse
from pathlib import Path
import shlex
import subprocess
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from comparison_contracts import (  # noqa: E402
    COUNTS, REPO, TASK, code_hash, exclusive_lock, external_path, read_json,
    separate_output, slug, storage_for, task_for, write_json,
)


def directive(value):
    if not value or any(c.isspace() for c in value) or "#" in value:
        raise ValueError("Invalid SLURM directive.")
    return value


def render(args, logs, fingerprint):
    command = [
        "python", "-u", str(TASK / "run_comparison.py"), "--population", args.population,
        "--source-run", str(args.source_run), "--run-id", args.run_id,
        "--output-root", str(args.output_root),
        "--expected-code-sha256", fingerprint,
    ]
    return "\n".join([
        "#!/usr/bin/env bash", f"#SBATCH --job-name=master-hf-clusters-{args.population}",
        "#SBATCH --partition=" + directive(args.partition),
        "#SBATCH --time=04:00:00", "#SBATCH --mem=16G", "#SBATCH --cpus-per-task=4",
        "#SBATCH --ntasks=1", "#SBATCH --output=" + directive(str(logs / "slurm-%j.out")),
        "#SBATCH --error=" + directive(str(logs / "slurm-%j.err")),
        "#SBATCH --mail-user=" + directive(args.mail_user), "#SBATCH --mail-type=ALL",
        "set -euo pipefail", "umask 077", "cd " + shlex.quote(str(REPO)),
        'echo "SLURM_JOB_ID=${SLURM_JOB_ID}"', "date -u",
        "module load " + shlex.quote(args.module), "source activate " + shlex.quote(args.conda_env),
        'export CUDA_VISIBLE_DEVICES=""',
        "export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false",
        "export OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4",
        "export PYTHONDONTWRITEBYTECODE=1", shlex.join(command), "",
    ])


def submit(args):
    args.run_id = slug(args.run_id)
    args.output_root = external_path(args.output_root)
    args.source_run, output = separate_output(args.source_run, args.output_root / args.run_id)
    submission = f"{args.run_id}-{uuid.uuid4().hex[:8]}"
    root = task_for(args.population) / "cluster_runs" / submission
    fingerprint = code_hash()
    script_text = render(args, root / "logs", fingerprint)
    if args.dry_run:
        print(script_text)
        return
    if output.exists():
        raise ValueError("Output already exists; do not overwrite or duplicate this run.")
    for name in ("embedding_status.json", "cluster_status.json"):
        if read_json(args.source_run / name)["status"] != "succeeded":
            raise ValueError("Both original stages must have succeeded.")
    with exclusive_lock(Path.home() / ".cache/master-hf/submission.lock"):
        active = subprocess.check_output(["squeue", "--me", "--noheader", "--format=%j"], text=True)
        if any(name.strip().startswith("master-hf-") for name in active.splitlines()):
            raise ValueError("Another Master HF job is active; wait before submitting.")
        root.mkdir(parents=True, exist_ok=False)
        (root / "logs").mkdir()
        script = root / "submit.sbatch"
        script.write_text(script_text)
        plan = {
            "run_id": args.run_id, "population": args.population,
            "cluster_counts": list(COUNTS[args.population]), "source_run": str(args.source_run),
            "outputs": str(output), "status": "submitting", "code_sha256": fingerprint,
            "stdout": str(root / "logs/slurm-%j.out"), "stderr": str(root / "logs/slurm-%j.err"),
        }
        write_json(root / "job_manifest.json", plan)
        try:
            job_id = subprocess.check_output(
                ["sbatch", "--parsable", str(script)], text=True).strip().split(";")[0]
            if not job_id.isdigit():
                raise ValueError("Submission response unclear; check squeue before retrying.")
        except (OSError, ValueError, subprocess.CalledProcessError):
            write_json(root / "job_manifest.json", {**plan, "status": "submission_unconfirmed"})
            raise
        write_json(root / "job_manifest.json", {**plan, "status": "submitted", "job_id": job_id})
        print(f"Submitted {job_id}\nManifest: {root / 'job_manifest.json'}")
        print(f"Logs: {root / 'logs'}\nResults: {output}\nReport: {output / 'report.html'}")


def main(population="all"):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output-root", type=Path, default=storage_for(population))
    parser.add_argument("--partition", default="cpu")
    parser.add_argument("--module", default="anaconda")
    parser.add_argument("--conda-env", default="master-hf")
    parser.add_argument("--mail-user", default="yakovelm@post.bgu.ac.il")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    args.population = population
    try:
        submit(args)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()

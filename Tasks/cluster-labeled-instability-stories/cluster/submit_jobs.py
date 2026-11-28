#!/usr/bin/env python3
"""Submit one explicit embedding or clustering job; never chain submissions."""

import argparse
from pathlib import Path
import shlex
import subprocess
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from contracts import (  # noqa: E402
    TASK, REPO, digest, exclusive_lock, external_path, read_json,
    separate_output, slug, validate_config, write_json,
)


def directive(value):
    if not value or any(c.isspace() for c in value) or "#" in value:
        raise ValueError("Invalid SLURM directive.")
    return value


def render(args, logs, config_path):
    command = [
        "python", "-u", str(TASK / "run_clustering.py"), "--stage", args.stage,
        "--source-run", str(args.source_run), "--run-id", args.run_id,
        "--output-root", str(args.output_root), "--config", str(config_path),
    ]
    if args.stage == "embed":
        command += ["--cache", str(args.cache)]
    lines = [
        "#!/usr/bin/env bash",
        f"#SBATCH --job-name=master-hf-all-stories-{args.stage}",
        "#SBATCH --partition=" + directive(args.partition),
        "#SBATCH --time=" + ("04:00:00" if args.stage == "embed" else "02:00:00"),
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
    if args.stage == "cluster":
        lines.append('export CUDA_VISIBLE_DEVICES=""')
    return "\n".join(lines + [shlex.join(command), ""])


def submit(args):
    args.run_id = slug(args.run_id)
    args.output_root = external_path(args.output_root)
    args.source_run, output = separate_output(args.source_run, args.output_root / args.run_id)
    args.cache = external_path(args.cache) if args.cache else None
    config = read_json(args.config)
    validate_config(config)
    if args.stage == "embed":
        if not args.cache or not args.gres:
            raise ValueError("Embedding stage requires --cache and --gres gpu:<type>:1 (or gpu:1).")
        import re
        if not re.fullmatch(r"gpu(?::[A-Za-z0-9_-]+)?:1", args.gres):
            raise ValueError("Exactly one GPU is authorized.")
    elif args.cache or args.gres:
        raise ValueError("Clustering is CPU-only; omit --cache and --gres.")
    if not args.dry_run:
        if not (args.source_run / "run.json").is_file():
            raise ValueError("Completed milestone-one source run is required.")
        if args.stage == "cluster":
            if read_json(output / "embedding_status.json")["status"] != "succeeded":
                raise ValueError("Complete embedding coverage is required before clustering.")
        if (output / "cluster_status.json").is_file() and read_json(
                output / "cluster_status.json")["status"] == "succeeded":
            raise ValueError("Run already completed; do not overwrite exploratory results.")
    submission = f"{args.run_id}-{args.stage}-{uuid.uuid4().hex[:8]}"
    root = TASK / "cluster_runs" / submission
    if args.dry_run:
        print(render(args, root / "logs", args.config.resolve()))
        return
    with exclusive_lock(Path.home() / ".cache/master-hf/submission.lock"):
        active = subprocess.check_output(
            ["squeue", "--me", "--noheader", "--format=%j"], text=True)
        if any(name.strip().startswith("master-hf-") for name in active.splitlines()):
            raise ValueError("Another Master HF job is active; wait before submitting.")
        root.mkdir(parents=True, exist_ok=False)
        (root / "logs").mkdir()
        write_json(root / "configuration.json", config)
        script = root / "submit.sbatch"
        script.write_text(render(args, root / "logs", root / "configuration.json"))
        plan = {
            "run_id": args.run_id, "stage": args.stage, "status": "submitting",
            "source_run": str(args.source_run), "outputs": str(output),
            "configuration_sha256": digest(config), "stdout": str(root / "logs/slurm-%j.out"),
            "stderr": str(root / "logs/slurm-%j.err"),
        }
        write_json(root / "job_manifest.json", plan)
        try:
            job_id = subprocess.check_output(["sbatch", "--parsable", str(script)], text=True).strip().split(";")[0]
            if not job_id.isdigit():
                raise ValueError("Submission response unclear; check squeue before retrying.")
        except (OSError, ValueError, subprocess.CalledProcessError):
            write_json(root / "job_manifest.json", {**plan, "status": "submission_unconfirmed"})
            raise
        write_json(root / "job_manifest.json", {**plan, "status": "submitted", "job_id": job_id})
        print(f"Submitted {job_id}\nManifest: {root / 'job_manifest.json'}")
        print(f"Logs: {root / 'logs'}\nResults: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("embed", "cluster"), required=True)
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output-root", type=Path, default=Path.home() / "master-hf/story-clusters")
    parser.add_argument("--config", type=Path, default=TASK / "configuration.json")
    parser.add_argument("--partition", required=True)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--gres")
    parser.add_argument("--module", default="anaconda")
    parser.add_argument("--conda-env", default="master-hf")
    parser.add_argument("--mail-user", default="yakovelm@post.bgu.ac.il")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        submit(args)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()

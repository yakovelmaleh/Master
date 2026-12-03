"""One explicit local-SLM job; shared Master HF submission lock and quota guard."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import shlex
import subprocess
import sys
import uuid

TASK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TASK.parent / "train-hf-instability-within-project"))
from common import REPO, exclusive_lock, external_path, slug, write_json


def directive(value):
    if not value or any(c.isspace() for c in value) or "#" in value:
        raise ValueError("Unsafe SLURM directive.")
    return value


def render(args, directory):
    gpu = args.stage in ("profile", "validation", "test")
    if gpu and (not args.model or not args.gres):
        raise ValueError("GPU stages require one --model and a site-verified --gres.")
    if args.gres and (not args.gres.startswith("gpu:") or args.gres.split(":")[-1] != "1"):
        raise ValueError("Request exactly one GPU.")
    if args.stage in ("plan", "prepare") and not args.source:
        raise ValueError("Sizing/preparation requires --source pointing to prepared OpenAI sufficiency data.")
    if args.cpus < 1:
        raise ValueError("--cpus must be positive.")
    command = ["python", str(TASK / "run_experiment.py"), args.stage,
               "--storage", str(args.storage), "--cache", str(args.cache), "--run-id", args.run_id]
    if args.source:
        command.extend(["--source", str(external_path(args.source))])
    if args.model:
        command.extend(["--model", args.model])
    lines = [
        "#!/usr/bin/env bash", "#SBATCH --job-name=master-hf-sufficiency",
        "#SBATCH --partition=" + directive(args.partition),
        "#SBATCH --time=" + directive(args.time), "#SBATCH --mem=" + directive(args.mem),
        "#SBATCH --ntasks=1", f"#SBATCH --cpus-per-task={args.cpus}",
        "#SBATCH --output=" + directive(str(directory / "logs/slurm-%j.out")),
        "#SBATCH --error=" + directive(str(directory / "logs/slurm-%j.err")),
        "#SBATCH --mail-user=" + directive(args.mail_user), "#SBATCH --mail-type=ALL",
    ]
    if gpu:
        lines.append("#SBATCH --gres=" + directive(args.gres))
    lines.extend([
        "set -euo pipefail", "cd " + shlex.quote(str(REPO)),
        "module load " + shlex.quote(args.module), "source activate " + shlex.quote(args.conda_env),
        "export HF_HUB_OFFLINE=1", "export TRANSFORMERS_OFFLINE=1", "export HF_HUB_DISABLE_TELEMETRY=1",
        "export TOKENIZERS_PARALLELISM=false", shlex.join(command), "",
    ])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True,
                        choices=("plan", "prepare", "profile", "validation", "seal", "test", "report"))
    parser.add_argument("--model", choices=("phi", "qwen", "gemma"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--storage", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--partition", required=True)
    parser.add_argument("--gres")
    parser.add_argument("--mem", default="48G")
    parser.add_argument("--cpus", type=int, default=4)
    parser.add_argument("--time", default="1-00:00:00")
    parser.add_argument("--module", default="anaconda")
    parser.add_argument("--conda-env", default="master-hf")
    parser.add_argument("--mail-user", default="yakovelm@post.bgu.ac.il")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    args.run_id = slug(args.run_id)
    args.storage, args.cache = external_path(args.storage), external_path(args.cache)
    submission = args.run_id + "-" + args.stage + "-" + datetime.now(timezone.utc).strftime(
        "%Y%m%d-%H%M%S",
    ) + "-" + uuid.uuid4().hex[:8]
    directory = TASK / "cluster_runs" / submission
    script = render(args, directory)
    if args.dry_run:
        print(script)
        return
    with exclusive_lock(Path.home() / ".cache/master-hf/submission.lock"):
        active = subprocess.check_output(
            ["squeue", "--me", "--noheader", "--format=%j"], text=True,
        ).splitlines()
        if any(name.strip().startswith("master-hf-") for name in active):
            raise ValueError("Another Master HF job is active; wait before submitting.")
        (directory / "logs").mkdir(parents=True, exist_ok=False)
        (directory / "submit.sbatch").write_text(script)
        plan = {"stage": args.stage, "model": args.model, "status": "submitting"}
        write_json(directory / "job.json", plan)
        try:
            response = subprocess.check_output(
                ["sbatch", "--parsable", str(directory / "submit.sbatch")], text=True,
            ).strip().split(";")[0]
        except subprocess.CalledProcessError:
            write_json(directory / "job.json", {**plan, "status": "submission_failed"})
            raise
        if not response.isdigit():
            raise ValueError("Unknown sbatch response; inspect squeue before retrying.")
        write_json(directory / "job.json", {**plan, "status": "submitted", "job_id": response})
        print(f"Submitted {response}. Logs: {directory / 'logs'}")


if __name__ == "__main__":
    main()

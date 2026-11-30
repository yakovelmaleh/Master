#!/usr/bin/env python3
"""Dedicated entry point: only K=5-positive stories, refitted at 4/8/16 clusters."""

from pathlib import Path
import sys

SHARED = Path(__file__).resolve().parents[2] / "compare-story-cluster-counts/cluster"
sys.path.insert(0, str(SHARED))
from submit_jobs import main  # noqa: E402


if __name__ == "__main__":
    main("unstable-k5")

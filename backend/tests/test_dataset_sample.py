"""Run the same label-leakage gate in the backend CI job without starting services."""
import subprocess
import sys
from pathlib import Path


def test_committed_sample_has_no_label_terms():
    root = Path(__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, root / "datagen/leakage_check.py", root / "datasets/sample"],
        check=True,
    )

"""Pytest wrapper: each suite is a standalone script that exits non-zero
on failure. Running them as subprocesses keeps their semantics intact
while making the whole set collectable with a single `pytest -q`.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SUITES = sorted(
    p.name for p in HERE.glob("test_*.py") if p.name != "test_suites.py"
)


@pytest.mark.parametrize("suite", SUITES)
def test_suite(suite):
    env = {**os.environ, "NO_PROXY": "127.0.0.1,localhost",
           "PYTHONPATH": str(HERE.parent)}
    result = subprocess.run(
        [sys.executable, str(HERE / suite)],
        capture_output=True, text=True, env=env, timeout=600,
    )
    assert result.returncode == 0, (
        f"{suite} failed:\n{result.stdout[-4000:]}\n{result.stderr[-4000:]}"
    )

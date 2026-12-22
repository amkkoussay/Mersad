"""MIRSAD_DB values starting with "~" must expand to the home directory.

The quickstart JSON passes MIRSAD_DB=~/mirsad.db via env; before the fix
expanduser only applied to the default, so sqlite tried to open the
literal "~/mirsad.db" path and failed on first run (#40 follow-up).
"""
import os
import subprocess
import sys


def _db_path_with_env(tmp_path, value):
    env = dict(os.environ, HOME=str(tmp_path), MIRSAD_DB=value)
    out = subprocess.run(
        [sys.executable, "-c",
         "from mirsad.mcp_server import DB_PATH; print(DB_PATH)"],
        capture_output=True, text=True, env=env, check=True)
    return out.stdout.strip()


def test_tilde_env_value_expands_to_home(tmp_path):
    assert _db_path_with_env(tmp_path, "~/mirsad.db") == str(
        tmp_path / "mirsad.db")


def test_memory_value_is_left_alone(tmp_path):
    assert _db_path_with_env(tmp_path, ":memory:") == ":memory:"

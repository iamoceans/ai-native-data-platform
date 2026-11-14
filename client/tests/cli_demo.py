"""Process-level CLI acceptance against the stub API (no services needed).

Run from the repository root:
    python client/tests/cli_demo.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path("client").resolve()))
from tests.fake_api import FakeOceanus  # noqa: E402

fake = FakeOceanus().start()
tmp = tempfile.TemporaryDirectory()
config = str(Path(tmp.name) / "credentials.json")
env = dict(os.environ)
env["PYTHONPATH"] = str(Path("client").resolve())
env["OCEANUS_TEST_PASSWORD"] = "pw"


def run(*args: str) -> int:
    completed = subprocess.run(
        [sys.executable, "-m", "oceanus_client", *args, "--config", config],
        capture_output=True,
        text=True,
        env=env,
    )
    print("$ oceanus", " ".join(args))
    print(completed.stdout.strip())
    if completed.stderr.strip():
        print("[stderr]", completed.stderr.strip())
    print("-> exit", completed.returncode)
    print()
    return completed.returncode


codes = []
codes.append(run("login", "--url", fake.base_url, "--username", "admin", "--password-env", "OCEANUS_TEST_PASSWORD"))
codes.append(run("tables", "--json"))
codes.append(run("lineage", "ads_revenue_daily", "--depth", "2"))
codes.append(run("sql", "select * from ads_revenue_daily", "--datasource", "pg_demo"))
codes.append(run("jobs", "list", "--limit", "6"))
codes.append(run("jobs", "scheduling"))
codes.append(run("jobs", "rerun", "a-done", "--json"))
codes.append(run("jobs", "modify", "--since", "-2h", "--until", "now", "--action", "cancel", "--dry-run"))
codes.append(run("jobs", "retime", "a-old", "--current-start", "2026-11-05", "--current-end", "2026-11-12", "--json"))
fake.stop()
tmp.cleanup()
print("exit codes:", codes)

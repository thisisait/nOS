"""The nightly scan's claude child gets an allow-listed env.

scan-runner.sh runs `claude --dangerously-skip-permissions` under the Pulse job
env, which carries WING_EVENTS_HMAC_SECRET (conductor agent.yml) — the key that
forges any actor's event. The runner keeps it for its own lib-jsonl emits; the
child must not see it. Executed on a copy of the real script with stub tools,
a fake claude that dumps its env and a fake curl, so nothing leaves the host.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
COPIED = ["files/vuln-scan/scan-runner.sh", "files/vuln-scan/lib-jsonl.sh",
          "files/anatomy/scripts/agent-run-lock.sh"]
LOCK_LINE = 'LOCK_FILE="/tmp/nos-vulnscan.lock"'

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")


def test_scan_claude_child_does_not_get_the_hmac_secret(tmp_path: Path) -> None:
    root, sec, home, bin_ = (tmp_path / d for d in ("root", "sec", "home", "bin"))
    for rel in COPIED:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, root / rel)
    runner = root / COPIED[0]
    src = runner.read_text()
    assert LOCK_LINE in src, "the scan lock moved; repoint this harness off the live lock"
    runner.write_text(src.replace(LOCK_LINE, f'LOCK_FILE="{tmp_path}/scan.lock"'))
    (root / "tools").mkdir()
    (root / "tools/job_readiness.py").write_text("")
    (root / "tools/nos_identity.py").write_text("def scan_batch(state, n):\n    return ['traefik']\n")
    sec.mkdir()
    (sec / "scan-state.json").write_text(json.dumps(
        {"scan_cycle": 0, "attack_probe_schedule": [{"name": "p"}],
         "components": {"traefik": {}}}))
    home.mkdir()
    bin_.mkdir()
    dump, curl_log = tmp_path / "child.env", tmp_path / "curl.log"
    for name, body in (("claude", f"/usr/bin/env > '{dump}'"), ("curl", f"echo \"$*\" >> '{curl_log}'")):
        (bin_ / name).write_text(f"#!/bin/bash\n{body}\n")
        (bin_ / name).chmod(0o755)
    env = {
        "HOME": str(home), "PATH": f"{bin_}:{Path(shutil.which('jq')).parent}:/usr/bin:/bin",
        "VULNSCAN_SECURITY_DIR": str(sec), "VULNSCAN_REPO_DIR": str(root),
        "NOS_AGENT_LOCK_DIR": str(tmp_path / "agent.lock"),
        "NOS_LOOPS_PAUSED_FILE": str(tmp_path / "no-pause"),
        "WING_EVENTS_URL": "http://127.0.0.1:9/api/v1/events",
        "WING_EVENTS_HMAC_SECRET": "probe-hmac", "WING_API_TOKEN": "probe-operator",
        "ANTHROPIC_BASE_URL": "http://binding.invalid",
    }
    out = subprocess.run(["/bin/bash", str(runner)], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    child = dict(ln.partition("=")[::2] for ln in dump.read_text().splitlines() if "=" in ln)
    leaked = sorted(k for k, v in child.items() if v.startswith("probe-"))
    assert not leaked, f"the scan's claude child inherited {leaked}"
    assert child["HOME"] == str(home) and child["PATH"] == env["PATH"]
    assert child["REPO_DIR"] == str(root) and child["SECURITY_DIR"] == str(sec)
    assert child["ANTHROPIC_BASE_URL"] == "http://binding.invalid", "the binding env was dropped"
    assert "X-Wing-Signature" in curl_log.read_text(), "the runner no longer signs its own emits"

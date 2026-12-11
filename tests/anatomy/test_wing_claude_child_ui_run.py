"""A UI-started run's claude child gets the agent's own Wing row, not nothing.

OperatorTrigger spawns bin/run-agent.php with Wing's env: WING_API_TOKEN is the
operator's and NOS_AGENT_WING_TOKEN is unset (only tools/run-agent.sh sets it).
The allow-list (test_wing_claude_child_env.py) rightly drops the operator token,
which left the child with no Wing credential. Factory now resolves the agent's
row from ~/.nos/secrets.yml, the key tools/run-agent.sh reads.

Report path: upgrade-architect and migration-author file conductor_report by
HMAC POST /api/v1/events, so their child keeps WING_EVENTS_HMAC_SECRET until
A2-AGENTS moves the report to bearer append. No other agent gets it.
"""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

import pytest

from test_wing_claude_child_env import CREDENTIAL, PROBES
from test_face_user_owns_its_sessions import AUTOLOAD, needs_php, needs_vendor

pytestmark = [needs_php, needs_vendor]

HMAC = "probe-WING_EVENTS_HMAC_SECRET"
ROWS = {"upgrade_architect_wing_api_token": "fake-row-upgrade-architect",
        "librarian_wing_api_token": "fake-row-librarian"}


def _child_env(tmp_path: Path, agent: str) -> dict[str, str]:
    """The env the claude child gets when Runner builds the adapter for `agent`."""
    dump = tmp_path / "env.txt"
    fake = tmp_path / "claude"
    fake.write_text(f"#!/bin/bash\n/usr/bin/env > '{dump}'\n" + """echo '{"result":"ok","usage":{}}'\n""")
    fake.chmod(0o755)
    (tmp_path / ".nos").mkdir()
    (tmp_path / ".nos/secrets.yml").write_text("".join(f"{k}: {v}\n" for k, v in ROWS.items()))
    # Wing's own env (wing.plist.j2), as a UI start inherits it.
    puts = {p: f"probe-{p}" for p in PROBES} | {"WING_API_TOKEN": "operator",
                                                "HOME": str(tmp_path), "PATH": "/usr/bin:/bin",
                                                "NOS_CLAUDE_BIN": str(fake)}
    script = tmp_path / "probe.php"
    script.write_text(f"<?php\nrequire {json.dumps(str(AUTOLOAD))};\n" + "\n".join(
        f"putenv({json.dumps(f'{k}={v}')});" for k, v in puts.items()) + textwrap.dedent(f"""
        putenv('NOS_AGENT_WING_TOKEN');
        $r = (new ReflectionClass(App\\AgentKit\\Vault\\CredentialResolver::class))->newInstanceWithoutConstructor();
        $a = (new App\\AgentKit\\LLMClient\\Factory($r))->fromUri('claude-sonnet', null, {json.dumps(agent)});
        $m = new App\\AgentKit\\LLMClient\\Message('user', [['type' => 'text', 'text' => 'hi']]);
        echo $a->send('', [$m])->contentBlocks[0]['text'];
        """))
    out = subprocess.run(["php", str(script)], capture_output=True, text=True, timeout=60,
                         env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin:/opt/homebrew/bin"})
    assert out.stdout.strip() == "ok", out.stdout + out.stderr
    return dict(ln.partition("=")[::2] for ln in dump.read_text().splitlines() if "=" in ln)


@pytest.mark.parametrize("agent,row,reports", [
    ("upgrade-architect", "fake-row-upgrade-architect", True),
    ("migration-author", "", True),          # its bearer row was removed (parked)
    ("librarian", "fake-row-librarian", False),
])
def test_a_ui_started_child_gets_its_own_row(tmp_path: Path, agent: str, row: str, reports: bool) -> None:
    env = _child_env(tmp_path, agent)
    assert env.get("WING_API_TOKEN", "") == row, "the child lost (or misread) the agent's own Wing row"
    assert env.get("NOS_AGENT_WING_TOKEN", "") == row
    allowed = {HMAC} if reports else set()
    leaked = sorted(k for k, v in env.items()
                    if (v.startswith("probe-") and v not in allowed) or v == "operator")
    assert not leaked, f"the claude child inherited Wing's credentials: {leaked}"
    # Wing's checkHmac compares the signature against this same value, so an
    # equal key is a report that posts; a missing one is a 401.
    assert (env.get("WING_EVENTS_HMAC_SECRET") == HMAC) is reports, "report-path HMAC wrong"
    shaped = sorted(k for k in env if CREDENTIAL.search(k))
    assert set(shaped) <= {"WING_API_TOKEN", "NOS_AGENT_WING_TOKEN", "WING_EVENTS_HMAC_SECRET"}, shaped

"""Wing's claude child sees an allow-listed env, never Wing's own.

ClaudeCliAdapter::run used to hand proc_open array_merge(getenv(), ...), so
the CLI (bypassPermissions) inherited AUTHENTIK_BOOTSTRAP_TOKEN,
INFISICAL_API_TOKEN, the event HMAC key and the operator's WING_API_TOKEN
from wing.plist.j2. Executed, not grepped: a fake claude dumps the env it got.
Exposure reduction while agents_separate_user is off, not a boundary.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LLM = REPO / "files/anatomy/wing/app/AgentKit/LLMClient"
PRELUDE = ["LLMResponse.php", "Message.php", "ToolSchema.php", "LLMTransientError.php",
           "LLMPermanentError.php", "LLMCapabilityError.php", "LLMClientInterface.php",
           "ClaudeCliAdapter.php"]

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php not installed")

#: Wing's own credentials (wing.plist.j2) and what a job env adds.
PROBES = ["AUTHENTIK_BOOTSTRAP_TOKEN", "INFISICAL_API_TOKEN", "WING_EVENTS_HMAC_SECRET",
          "WING_EVENTS_HMAC_SECRET_RETIRED", "KEAP_AGENT_TOKEN_RW", "WING_AGENT_CLIENT_SECRET",
          "WING_EDGE_TOKEN", "WING_TRACY_SECRET", "NOS_DEPLOY_HMAC_SECRET",
          "STALWART_ADMIN_PASSWORD", "BONE_SECRET", "ANTHROPIC_API_KEY"]
#: Same set as test_agents_run_as_their_own_user.AGENT_SCOPED, plus the
#: WING_API_TOKEN alias whose value is checked below.
AGENT_SCOPED = {"NOS_AGENT_WING_TOKEN", "NOS_AUTHENTIK_TOKEN", "KEAP_AGENT_TOKEN_RO",
                "ANTHROPIC_AUTH_TOKEN", "WING_API_TOKEN"}
CREDENTIAL = re.compile(r"TOKEN(_|$)|SECRET|HMAC|PASSWORD|_KEY$")


def _child_env(tmp_path: Path, agent_token: str) -> dict[str, str]:
    dump = tmp_path / "env.txt"
    fake = tmp_path / "claude"
    fake.write_text(f"#!/bin/bash\n/usr/bin/env > '{dump}'\n" + """echo '{"result":"ok","usage":{}}'\n""")
    fake.chmod(0o755)
    puts = {p: f"probe-{p}" for p in PROBES}
    puts |= {"WING_API_TOKEN": "operator", "NOS_AGENT_WING_TOKEN": agent_token,
             "NOS_AUTHENTIK_TOKEN": "agent-jwt", "NOS_RUN_ID": "run-1",
             "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    requires = "\n".join(f"require '{LLM}/{p}';" for p in PRELUDE)
    script = tmp_path / "probe.php"
    script.write_text(f"<?php\n{requires}\n" + "\n".join(
        f"putenv({json.dumps(f'{k}={v}')});" for k, v in puts.items()) + textwrap.dedent(f"""
        $a = new App\\AgentKit\\LLMClient\\ClaudeCliAdapter('claude-sonnet', 'sonnet', {json.dumps(str(fake))}, 30);
        $m = new App\\AgentKit\\LLMClient\\Message('user', [['type' => 'text', 'text' => 'hi']]);
        echo $a->send('', [$m])->contentBlocks[0]['text'];
        """))
    out = subprocess.run(["php", str(script)], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "ok", out.stdout + out.stderr
    return dict(ln.partition("=")[::2] for ln in dump.read_text().splitlines() if "=" in ln)


@pytest.mark.parametrize("agent_token", ["agent-own", ""])
def test_wing_claude_child_gets_only_the_allow_list(tmp_path: Path, agent_token: str) -> None:
    env = _child_env(tmp_path, agent_token)
    leaked = sorted(k for k, v in env.items() if v.startswith("probe-") or v == "operator")
    assert not leaked, f"the claude child inherited Wing's credentials: {leaked}"
    assert env.get("WING_API_TOKEN", "") == agent_token, "WING_API_TOKEN is not the agent's own"
    assert env["HOME"] == str(tmp_path) and env.get("PATH"), "the CLI needs HOME and PATH"
    assert env["NOS_AUTHENTIK_TOKEN"] == "agent-jwt" and env["NOS_RUN_ID"] == "run-1"
    shaped = sorted(k for k in env if CREDENTIAL.search(k) and k not in AGENT_SCOPED)
    assert not shaped, f"credential-shaped names outside the agent's own: {shaped}"
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096", "the cap override was dropped"

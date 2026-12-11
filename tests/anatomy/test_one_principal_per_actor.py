"""Every actor spelling in every channel resolves to exactly one principal.

One agent was stamped three ways (nos-conductor on HMAC events, conductor on
Wing bearer writes, agent:conductor on AgentKit runs) and nothing checked any
of them, so an audit row could name an actor the estate does not know. The
roster (agent.yml names + the identity layer's nos_actors) is the one list;
tools/nos_identity.canonical_actor maps each channel's spelling onto it.

Joint gate, class "every new actor" (ruling 2026-12-11 #1): a new Wing token,
Authentik agent client, Bone loop identity or x-keap-agent header must name a
roster actor. Fix a failure by adding the actor to nos_actors (or its
agent.yml), never by renaming a live client_id, token row or header value.
"""

from __future__ import annotations

import json
import pathlib
import re
import sys

import jinja2
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
from nos_identity import PERSONS, actor_spellings, actors, canonical_actor, default_config, spiffe_id  # noqa: E402
from test_face_user_owns_its_sessions import AUTOLOAD, _PRESENTERS, _agents, _php, needs_php, needs_vendor  # noqa: E402


def test_every_channel_spelling_resolves_to_one_principal():
    unmapped = [(ch, s) for ch, s in actor_spellings() if s not in PERSONS and canonical_actor(s) is None]
    assert not unmapped, f"spellings no roster actor owns (add them to nos_actors): {unmapped}"


def test_the_extractor_sees_every_channel():
    seen = actor_spellings()
    assert {ch for ch, _ in seen} == {"wing-token", "authentik-client", "bone-loop", "keap-header"}
    # The YAML walk must find every literal mint the text holds (a block: would hide one).
    text = (REPO / "roles/pazny.wing/tasks/post.yml").read_text(encoding="utf-8")
    literal = {m for m in re.findall(r"--name=(\S+)", text) if "{{" not in m}
    assert {s for ch, s in seen if ch == "wing-token"} == literal
    assert {s for ch, s in seen if ch == "bone-loop"} & PERSONS == PERSONS


def test_a_name_has_one_kind_and_legacy_spellings_converge():
    roster = actors()  # raises on a name declared twice
    assert all(p == f"{p.split(':', 1)[0]}:{n}" for n, p in roster.items())
    for raw in ("conductor", "nos-conductor", "agent:nos-conductor", "agent:conductor"):
        assert canonical_actor(raw) == "agent:conductor", raw
    assert canonical_actor("engine:evaluator") == "organ:evaluator"
    assert canonical_actor("organ:conductor") is None  # a principal names its own kind
    assert canonical_actor("nobody") is None and canonical_actor("operator") is None


def test_the_uri_is_a_pure_function_of_the_principal():
    assert spiffe_id("door:face-bff", "nos.dev.local") == "spiffe://nos.dev.local/door/face-bff"
    assert default_config()["nos_trust_domain"] == "{{ instance_name }}.{{ tenant_domain }}"  # ruling #2


def test_each_wing_mint_names_its_roster_principal():
    """post.yml passes --principal= on every mint, and it is the roster's principal for that --name.
    Non-agents read their kind from nos_actors (a literal `door:thalamus` reads as a host to the edge probe)."""
    env = {"nos_actors": default_config()["nos_actors"]}
    wrong = []
    for task in yaml.safe_load((REPO / "roles/pazny.wing/tasks/post.yml").read_text(encoding="utf-8")) or []:
        argv = [str(a) for a in ((task or {}).get("ansible.builtin.command") or {}).get("argv") or []]
        names = [a.split("=", 1)[1] for a in argv if a.startswith("--name=")]
        if not names or "--deactivate" in argv:
            continue
        given = [jinja2.Template(a.split("=", 1)[1]).render(env) for a in argv if a.startswith("--principal=")]
        if given != [canonical_actor(names[0])]:
            wrong.append((names[0], given))
    assert not wrong, f"mints whose --principal is not the roster's: {wrong}"


# A Wing row's principal is what its writes record; a lapsed row is refused at the door (401).
_ROWS = {
    "fake-conductor": {"name": "conductor", "principal": "agent:conductor", "scopes": "wing.write"},
    "fake-legacy": {"name": "librarian", "scopes": "wing.write"},
    "fake-lapsed": {"name": "tester:e2e:gone", "scopes": "wing.write", "expires_at": "2000-01-01T00:00:00Z"},
    "fake-leased": {"name": "tester:e2e:live", "scopes": "wing.write", "expires_at": "2999-01-01T00:00:00Z"},
    "fake-garbled": {"name": "tester:e2e:odd", "scopes": "wing.write", "expires_at": "soon"},
}
_TABLE = "scopes TEXT, last_used_at TEXT)"
_INSERT = ("foreach (['bff-secret' => 'face-bff', 'ops-secret' => 'ansible-provisioned'] as $t => $n) {\n"
           "  $pdo->query('INSERT INTO api_tokens', ['token' => hash('sha256', $t), 'name' => $n, 'scopes' => 'wing.write']);\n}")


@needs_php
@needs_vendor
def test_a_row_principal_is_the_recorded_actor_and_a_lapsed_row_is_refused(tmp_path):
    assert _PRESENTERS.count(_TABLE) == 1 and _PRESENTERS.count(_INSERT) == 1, "the borrowed harness changed shape"
    harness = _PRESENTERS.replace(_TABLE, "scopes TEXT, last_used_at TEXT, principal TEXT, expires_at TEXT)").replace(
        _INSERT, "foreach (json_decode('" + json.dumps(_ROWS) + "', true) as $t => $row) {\n"
        "  $pdo->query('INSERT INTO api_tokens', ['token' => hash('sha256', $t)] + $row);\n}")
    cases = [{"presenter": "Agents", "method": "POST", "params": {"action": "sessions", "name": "helper"},
              "body": {"prompt": "hi"}, "token": t} for t in _ROWS]
    got = {t: (r["code"], (r["body"] or {}).get("actor_id"))
           for t, r in zip(_ROWS, _php(harness, str(AUTOLOAD), str(_agents(tmp_path)), json.dumps(cases)))}
    assert got["fake-conductor"] == (202, "agent:conductor"), got
    assert got["fake-legacy"] == (202, "librarian"), "a row with no principal records its name, as before"
    assert got["fake-leased"] == (202, "tester:e2e:live"), got
    assert got["fake-lapsed"][0] == 401 and got["fake-garbled"][0] == 401, f"a lapsed or unreadable expiry: {got}"

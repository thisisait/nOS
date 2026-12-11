"""Every actor spelling in every channel resolves to exactly one principal.

One agent was stamped three ways (nos-conductor on HMAC events, conductor on
Wing bearer writes, agent:conductor on AgentKit runs) and nothing checked any
of them, so an audit row could name an actor the estate does not know. The
roster (agent.yml names + config.d/35-identity.yml nos_actors) is the one list;
tools/nos_identity.canonical_actor maps each channel's spelling onto it.

Joint gate, class "every new actor" (ruling 2026-12-11 #1): a new Wing token,
Authentik agent client, Bone loop identity or x-keap-agent header must name a
roster actor. Fix a failure by adding the actor to nos_actors (or its
agent.yml), never by renaming a live client_id, token row or header value.
"""

from __future__ import annotations

import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
from nos_identity import PERSONS, actor_spellings, actors, canonical_actor, default_config, spiffe_id  # noqa: E402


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

"""Anatomy gate (SEC-02) — calibre-web + 2FAuth isolated on the Traefik-only gated_net.

These header-trust backends blindly trust the forwarded X-authentik-* identity
header (zero validation upstream), so a peer container on the flat shared_net could
forge it direct to the backend. Fix: put them on a Traefik-only `gated_net` (off
shared_net / stack nets) so only Traefik reaches them. Pins the wiring so it can't
silently regress back onto shared_net.

CI-safe: source/YAML scan; no Docker.
"""
from __future__ import annotations

import pathlib
import re

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CALIBRE = REPO / "roles/pazny.calibre_web/templates/compose.yml.j2"
TWOFAUTH = REPO / "apps/twofauth.yml"
TRAEFIK_DEFAULTS = REPO / "roles/pazny.traefik/defaults/main.yml"
SHARED_NET = REPO / "tasks/stacks/shared-network.yml"


def _service_networks(template_text: str) -> list[str]:
    """The `- <name>` items under the FIRST service-level `networks:` block."""
    m = re.search(r"\n    networks:\n((?:\s*#.*\n|\s*-\s*\S+\n)+)", template_text)
    assert m, "no service networks: block found"
    return re.findall(r"^\s*-\s+(\S+)", m.group(1), re.M)


def test_calibre_on_its_own_edge_net_only():
    # Ruling 2026-12-19: calibre-web left gated_net for calibre_net (only it and Traefik), so no
    # gated_net peer can forge its header login (row calibre-web-behind-the-edge-only).
    items = _service_networks(CALIBRE.read_text())
    assert items == ["calibre_net"], (
        f"calibre-web must join ONLY calibre_net (shared with Traefik alone), got {items}"
    )


def test_twofauth_on_gated_net_only():
    d = yaml.safe_load(TWOFAUTH.read_text())
    nets = (((d.get("compose") or {}).get("services") or {}).get("twofauth") or {}).get("networks")
    assert nets == ["gated_net"], f"2FAuth must declare networks: [gated_net], got {nets!r}"


def test_traefik_joins_both_gated_nets():
    d = yaml.safe_load(TRAEFIK_DEFAULTS.read_text())
    nets = d.get("traefik_networks") or []
    assert "gated_net" in nets and "gated_b2b_net" in nets, (
        f"Traefik must join both gated nets to route the isolated backends, got {nets}"
    )


def test_shared_network_task_creates_gated_nets():
    t = SHARED_NET.read_text()
    assert "gated_net" in t and "gated_b2b_net" in t and "network create" in t, (
        "shared-network.yml must pre-create gated_net + gated_b2b_net (external)"
    )


# Ruling 2026-12-05 (gated-net-is-not-traefik-only): the public static nginx (apex,
# landing) left gated_net for public_net (2026-12-23: the internal open_net), so an RCE there cannot forge identity headers
# into 2FAuth/calibre-web. gated_net holds header-trust backends only; a new member is a
# decision, not a drift.
GATED = {"roles/pazny.face", "roles/pazny.keap", "apps/twofauth.yml"}  # calibre-web: calibre_net, 2026-12-19
def _joins(path: pathlib.Path) -> bool:
    code = "\n".join(ln for ln in path.read_text().splitlines() if not ln.lstrip().startswith(("#", "{#")))
    return re.search(r"\bgated_net\b", code) is not None


def test_gated_net_holds_only_header_trust_members():
    roles = {"roles/" + p.relative_to(REPO).parts[1] for p in REPO.glob("roles/*/templates/**/*.j2") if _joins(p)}
    apps = {f"apps/{p.name}" for p in REPO.glob("apps/*.yml") if _joins(p)}
    assert roles | apps == GATED, f"on gated_net {sorted(roles | apps)} != {sorted(GATED)}"


def test_public_nginx_on_the_internal_open_net_only():
    # Operator 2026-12-23: public_net was a plain bridge, a way out to the Mac's loopback and the internet.
    for role in ("apex", "landing"):
        text = (REPO / f"roles/pazny.{role}/templates/compose.yml.j2").read_text()
        items = _service_networks(text)
        assert items == ["open_net"], f"{role} must join ONLY open_net, got {items}"
        assert not re.search(r"^\s+(ports|extra_hosts|network_mode):", text, re.M), f"{role} opened a host path"
    assert "open_net" in (yaml.safe_load(TRAEFIK_DEFAULTS.read_text()).get("traefik_networks") or [])
    creates = [str(c.get("ansible.builtin.command", "")) for c in yaml.safe_load(SHARED_NET.read_text())]
    assert any("network create open_net" in c and "--internal" in c for c in creates), "open_net must be created --internal"

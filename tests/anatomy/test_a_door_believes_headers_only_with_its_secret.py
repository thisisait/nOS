"""A door that believes X-Authentik-* refuses when its edge secret is missing (row rbac-fail-closed-doors).

A peer that reaches a door directly (loopback port, gated_net) sends X-Authentik-Username itself; only Traefik
holds the edge secret. A door that skips its check when the secret is unset believes the forged header: the face
did exactly that on 2026-11-14 (test_face_env_declared). Discovery reads code and app env, not comments, so a new
door must be named in DOORS. OPEN pins the doors still open, each with its reason; a door with a proof that
closes while still listed turns this red. twofauth and firefly have no proof yet: their row closes them.
"""
from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

import jinja2
import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]

# A line that makes a process believe the forwarded identity: a one-argument read (a setter such as the thalamus's
# .header(name, value) is a client, not a door), or an upstream app told which header to trust.
TRUSTS = re.compile(
    r"""(getHeader|\.get|\.header|headers\[|\$_SERVER\[)\(?\s*['"](x-authentik-|HTTP_X_AUTHENTIK_)"""
    r"""(username|uid|groups)['"]\s*[)\]]"""
    r"|AUTH_PROXY_HEADER_FOR_USER|AUTHENTICATION_GUARD_HEADER|config_allow_reverse_proxy_header_login",
    re.I,
)
COMMENT = re.compile(r"^\s*(#|//|\*|/\*|\{#)")


def _discovered() -> set[str]:
    files = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
    hits = set()
    for rel in files:
        if rel.startswith(("tests/", "docs/")) or "/tests/" in rel or rel.endswith((".md", ".test.ts", ".spec.ts")):
            continue
        p = REPO / rel
        if p.suffix not in (".py", ".ts", ".js", ".mjs", ".svelte", ".php", ".rs", ".yml", ".yaml", ".j2") or not p.is_file():
            continue
        if any(TRUSTS.search(line) and not COMMENT.match(line) for line in p.read_text(errors="ignore").splitlines()):
            hits.add(rel)
    return hits


def _face_denies(_mp) -> bool:
    src = (REPO / "files/anatomy/face/src/hooks.server.ts").read_text()
    body = re.search(r"function edgeTrusted\(.*?\n\}", src, re.S).group(0)
    return "if (!expected) return false;" in body and "if (!trusted)" in src and "env.FACE_EDGE_TOKEN && !trusted" not in src


def _wing_denies(_mp) -> bool:
    src = (REPO / "files/anatomy/wing/app/Presenters/BasePresenter.php").read_text()
    empty = re.search(r"if \(\$expected === ''\) \{(.*?)\n\t\t\}", src, re.S)
    return empty is None or "return;" not in empty.group(1)


def _mcp_denies(monkeypatch) -> bool:
    spec = importlib.util.spec_from_file_location("mcp_tables_http", REPO / "tools/mcp-tables-http.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("NOS_MCP_EDGE_TOKEN", "")
    monkeypatch.setenv("KEAP_PROXY_SECRET", "x")
    status, _ = mod.answer("", {"X-Authentik-Username": "akadmin", "X-Authentik-Groups": "nos-admins"}, b"{}")
    return status >= 400


def _calibre_header_login_off(_mp) -> bool:
    """No edge check can sit in front of upstream's header login, so it must resolve off even with autologin on."""
    raw = yaml.safe_load((REPO / "roles/pazny.calibre_web/defaults/main.yml").read_text())["calibreweb_proxy_auth_enabled"]
    env = jinja2.Environment()
    env.filters["bool"] = lambda v: str(v).lower() in ("true", "1", "yes", "on")
    on = {"sso_autologin": True, "sso_autologin_min_tier_3": True, "sso_autologin_calibreweb": True}
    return env.from_string(str(raw)).render(**on).strip().lower() in ("false", "0", "")


# door -> (files that trust the header, the secret it names, proof that it denies without that secret)
DOORS = {
    "wing": ({"files/anatomy/wing/app/Presenters/BasePresenter.php",
              "files/anatomy/wing/app/Security/ForwardAuthUserStorage.php"}, "WING_EDGE_TOKEN", _wing_denies),
    "face": ({"files/anatomy/face/src/hooks.server.ts"}, "FACE_EDGE_TOKEN", _face_denies),
    "mcp-tables-http": ({"tools/mcp-tables-http.py"}, "NOS_MCP_EDGE_TOKEN", _mcp_denies),
    "calibre-web": ({"roles/pazny.calibre_web/tasks/post.yml"}, "none upstream: header login must be off", _calibre_header_login_off),
    "twofauth": ({"apps/twofauth.yml"}, "X-Nos-Edge-Token (injected, unchecked upstream)", None),
    "firefly": ({"roles/pazny.firefly/templates/compose.yml.j2"}, "none upstream", None),
}
# Still open, each with its reason. Closing one = remove it here in the same commit.
OPEN = {
    "calibre-web": "header login live without an edge secret; row calibre-web-behind-the-edge-only isolates it "
                   "so only the edge reaches it (operator 2026-12-19)",
    "wing": "GATE CONFLICT: test_wing_edge_trust.py::test_base_presenter_graceful_when_token_unset asserts the skip",
    "twofauth": "upstream reverse-proxy-guard checks no secret; needs a sidecar in front (follow-up)",
    "firefly": "upstream remote_user_guard checks no secret; needs a sidecar in front (follow-up)",
}


def test_every_door_that_trusts_the_header_is_named():
    named = set().union(*(files for files, _, _ in DOORS.values()))
    found = _discovered()
    assert found, "discovery found nothing: the scan is broken, not the estate"
    assert found == named, f"unnamed doors: {sorted(found - named)}; named but gone: {sorted(named - found)}"


@pytest.mark.parametrize("door", sorted(DOORS))
def test_a_door_without_its_secret_refuses(door, monkeypatch):
    _, secret, proof = DOORS[door]
    if door in OPEN:
        denies = bool(proof and proof(monkeypatch))
        assert not denies, f"{door} now fails closed: remove it from OPEN"
        pytest.xfail(f"{door} ({secret}) open: {OPEN[door]}")
    assert proof(monkeypatch), f"{door} believes X-Authentik-* when {secret} is unset"

"""A door that believes X-Authentik-* refuses when its edge secret is missing (row rbac-fail-closed-doors).

A peer that reaches a door directly (loopback port, gated_net) sends X-Authentik-Username itself; only Traefik
holds the edge secret. A door that skips its check when the secret is unset believes the forged header: the face
did exactly that on 2026-11-14 (test_face_env_declared). Discovery reads code and app env, not comments, so a new
door must be named in DOORS. OPEN pins the doors still open, each with its reason; a door with a proof that
closes while still listed turns this red. twofauth and firefly have no proof yet: their row closes them.
calibre-web has no secret upstream, so its proof is isolation: the edge is the only peer that reaches it.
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


def _calibre_reachable_only_from_the_edge(_mp) -> bool:
    """Upstream header login checks no secret, so only the edge may reach it (operator 2026-12-19): no host port,
    one network shared with Traefik alone, and that edge overwrites the trusted header after forward-auth."""
    ctx = {"ansible_facts": {"env": {"HOME": "/h"}, "user_uid": 1, "user_gid": 1},
           "calibreweb_books_dir": "/b", "calibreweb_version": "v"}
    env = jinja2.Environment()

    def svc(rel):
        return yaml.safe_load(env.from_string((REPO / rel).read_text()).render(**ctx))["services"]["calibre-web"]

    def joins(p):
        return re.search(r"\bcalibre_net\b", "\n".join(ln for ln in p.read_text().splitlines() if not COMMENT.match(ln)))

    role, ext = svc("roles/pazny.calibre_web/templates/compose.yml.j2"), \
        svc("files/anatomy/plugins/calibre-web-base/templates/calibre-web-base.compose.yml.j2")
    members = {str(p.relative_to(REPO)) for glob in ("roles/*/templates/**/*.j2", "apps/*.yml", "templates/stacks/*/*.j2",
                                                     "files/anatomy/plugins/*/templates/*.j2")
               for p in REPO.glob(glob) if joins(p)}
    tvars = yaml.safe_load((REPO / "roles/pazny.traefik/vars/main.yml").read_text())
    trusted = yaml.safe_load((REPO / "roles/pazny.calibre_web/defaults/main.yml").read_text())["calibreweb_proxy_auth_header"]
    forward = re.search(r"authResponseHeaders:\n((?:\s+- .*\n)+)",
                        (REPO / "roles/pazny.traefik/templates/dynamic/middlewares.yml.j2").read_text()).group(1)
    return ("ports" not in role and role.get("networks") == ["calibre_net"] and not {"ports", "networks"} & set(ext)
            and members == {"roles/pazny.calibre_web/templates/compose.yml.j2", "templates/stacks/infra/docker-compose.yml.j2"}
            and "calibre_net" in yaml.safe_load((REPO / "roles/pazny.traefik/defaults/main.yml").read_text())["traefik_networks"]
            and tvars["traefik_auth_modes"]["calibre_web"] == "proxy"
            and trusted.lower() in forward.lower())


# door -> (files that trust the header, the secret it names, proof that it denies without that secret)
DOORS = {
    "wing": ({"files/anatomy/wing/app/Presenters/BasePresenter.php",
              "files/anatomy/wing/app/Security/ForwardAuthUserStorage.php"}, "WING_EDGE_TOKEN", _wing_denies),
    "face": ({"files/anatomy/face/src/hooks.server.ts"}, "FACE_EDGE_TOKEN", _face_denies),
    "mcp-tables-http": ({"tools/mcp-tables-http.py"}, "NOS_MCP_EDGE_TOKEN", _mcp_denies),
    "calibre-web": ({"roles/pazny.calibre_web/tasks/post.yml"}, "none upstream: reachable only from the edge",
                    _calibre_reachable_only_from_the_edge),
    "twofauth": ({"apps/twofauth.yml"}, "X-Nos-Edge-Token (injected, unchecked upstream)", None),
    "firefly": ({"roles/pazny.firefly/templates/compose.yml.j2"}, "none upstream", None),
}
# Still open, each with its reason. Closing one = remove it here in the same commit.
OPEN = {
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

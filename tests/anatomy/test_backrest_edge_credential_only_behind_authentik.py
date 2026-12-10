"""The Backrest edge credential rides only behind authentik@file (row backrest-login-behind-sso).

Traefik sends `Authorization: Basic admin:<backrest_admin_password>` so an SSO'd operator sees no
second form. On a router without authentik@file that header makes every visitor a Backrest admin,
and Backrest hooks run host commands. Renders services.yml.j2 + middlewares.yml.j2.
"""
from __future__ import annotations

import base64

import yaml

from test_origin_pull_is_a_second_door import REPO, _ctx, _env

MW = "roles/pazny.traefik/templates/dynamic/middlewares.yml.j2"
SVC = "roles/pazny.traefik/templates/dynamic/services.yml.j2"
SENTINEL = "SENTINEL-backrest-pw-7c1e"


def _render(rel: str, **over) -> dict:
    e = _env(trim_blocks=True, keep_trailing_newline=True)
    e.filters["b64encode"] = lambda s: base64.b64encode(s.encode()).decode()
    return yaml.safe_load(e.from_string((REPO / rel).read_text()).render(
        _ctx(backrest_admin_password=SENTINEL, **over)))


def _backrest_mw(**over) -> list[str]:
    return _render(SVC, **over)["http"]["routers"]["backrest"]["middlewares"]


def test_the_edge_credential_follows_authentik_on_the_backrest_router():
    mw = _backrest_mw()
    assert "backrest-edge@file" in mw and mw.index("authentik@file") < mw.index("backrest-edge@file"), mw
    hdr = _render(MW)["http"]["middlewares"]["backrest-edge"]["headers"]["customRequestHeaders"]
    assert base64.b64decode(hdr["Authorization"].removeprefix("Basic ")).decode() == f"admin:{SENTINEL}"


def test_an_ungated_backrest_router_never_carries_it():
    ctx = _ctx()
    modes = {**ctx["traefik_auth_modes"], "backrest": "none"}
    assert "backrest-edge@file" not in _backrest_mw(traefik_auth_modes=modes)


def test_backrest_off_defines_no_credential():
    assert "backrest-edge" not in (_render(MW, install_backrest=False)["http"].get("middlewares") or {})

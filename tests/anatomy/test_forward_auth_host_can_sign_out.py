"""Every forward-auth host routes /outpost.goauthentik.io/ to the outpost (row forward-auth-sign-out-route).

Authentik's traefik handler passes an authenticated request straight through, so without the
sibling router `https://<app>/outpost.goauthentik.io/sign_out` reached the app (404) and the
session stayed alive. Renders services.yml.j2 and the manifest-app labels (origin door on, so
both doors are judged).
"""
from __future__ import annotations

import pytest

from test_origin_pull_is_a_second_door import docker_routers, file_routers

PREFIX = "PathPrefix(`/outpost.goauthentik.io/`)"


@pytest.mark.parametrize("kind", ["file", "docker"])
def test_every_forward_auth_host_has_an_outpost_route(kind):
    routers = file_routers(traefik_origin_pull_enabled=True) if kind == "file" else docker_routers(True)
    split = (lambda v: v) if kind == "file" else (lambda v: v.split(","))
    ep = "entryPoints" if kind == "file" else "entrypoints"

    def doors(r):
        return {(r["rule"].split(" && ")[0], e) for e in split(r.get(ep, []))}

    gated, outpost = set(), set()
    for r in routers.values():
        if PREFIX in r.get("rule", ""):
            assert "authentik@file" not in split(r.get("middlewares", [])), "a sign-out route is itself gated"
            assert r["service"] in ("authentik-outpost", "authentik-outpost@file"), r
            outpost |= doors(r)
        elif "authentik@file" in split(r.get("middlewares", [])):
            gated |= doors(r)
    assert gated, "no forward-auth router rendered: the harness is broken, not the estate"
    missing = sorted(gated - outpost)
    assert not missing, f"{kind}: sign-out on these hosts reaches the app, not the outpost: {missing[:5]}"

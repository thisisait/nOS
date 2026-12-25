"""An app open to anyone (nginx.auth none) may live on open_net alone, a Docker `internal` network.

Security path (operator 2026-12-23): on a plain bridge a container reached the Mac's own PostgreSQL
and Wing; on an internal one it did not. The parser refuses every half-way shape, the rendered
override joins open_net only behind the rate limit, and the converge refuses a non-internal open_net.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
from test_app_standards import GOOD, REPO, _rules  # noqa: E402
from test_render_module import _load_render_module, _write_app  # noqa: E402


def _open(networks=("open_net",), auth="none", others=None, **svc):
    rec = copy.deepcopy(GOOD)
    svcs = rec["compose"]["services"]
    svcs["demo"].pop("ports")
    svcs["demo"]["networks"] = list(networks) if isinstance(networks, tuple) else networks
    svcs.update({name: dict(svcs["demo"], networks=nets) for name, nets in (others or {}).items()})
    svcs["demo"].update(svc)
    if auth:
        rec["nginx"] = {"auth": auth}
    return rec


@pytest.mark.parametrize("rec,rules", [
    (_open(), set()),
    (_open(auth="proxy"), {"open-net-needs-auth-none"}),
    (_open(auth="oidc"), {"open-net-needs-auth-none"}),
    (_open(auth=None), {"open-net-needs-auth-none"}),  # the default is proxy
    (_open(("open_net", "shared_net")), {"open-net-not-alone"}),
    (_open(("apps_net", "open_net")), {"open-net-not-alone"}),
    (_open(("open_net", "public_net")), {"open-net-not-alone"}),
    (_open({"open_net": {"aliases": ["traefik"]}}), {"open-net-not-alone"}),
    (_open(others={"db": None}), {"open-net-not-alone"}),  # omitted = apps_net + shared_net
    (_open(others={"db": ["apps_net"]}), {"open-net-not-alone"}),
    (_open(ports=["127.0.0.1:8080:8080"]), {"open-net-no-host-path"}),
    (_open(extra_hosts=["h:host-gateway"]), {"open-net-no-host-path"}),
    (_open(("public_net",)), {"network-not-apps-net"}),  # apex's net has a way out
])
def test_open_net_is_all_or_nothing(rec, rules):
    assert _rules(rec) == rules


@pytest.mark.parametrize("rec,net,limited", [
    (_open(), "open_net", True),
    (_open(None), "shared_net", False),  # rodina's shape: public, unchanged
])
def test_the_rendered_app(tmp_path, rec, net, limited):
    _write_app(tmp_path, "demo", rec)
    app, _, violations = _load_render_module()._process_one(
        str(tmp_path / "demo.yml"), tenant_domain="dev.local", apps_subdomain="apps",
        secret_seed={}, extra_eu_registries=[], strict=True, traefik_network="shared_net", origin_pull=True)
    assert not violations
    labels = dict(x.split("=", 1) for x in app["traefik_labels"])
    assert labels["traefik.docker.network"] == net
    assert app["fqdn"] == ("demo.dev.local" if limited else "demo.apps.dev.local")
    for router in ("demo", "demo-origin"):
        chain = labels["traefik.http.routers.%s.middlewares" % router].split(",")
        assert ("open-app-ratelimit@file" in chain) is limited, chain
    if limited:
        env = jinja2.Environment(trim_blocks=True)
        env.filters["to_json"] = json.dumps
        out = yaml.safe_load(env.from_string(
            (REPO / "roles/pazny.apps_runner/templates/apps-compose-override.yml.j2").read_text()).render(
                _apps_render={"apps": [app]}, apps_traefik_network="shared_net", ansible_managed="t"))
        assert out["services"]["demo"]["networks"] == ["open_net"]
        assert out["networks"]["open_net"] == {"external": True}


def test_an_open_app_may_name_its_address(tmp_path):
    rec = _open()
    rec["nginx"]["subdomain"] = "game"
    rec["compose"]["services"]["demo"]["environment"] = ["U=https://$SERVICE_FQDN_DEMO/"]
    _write_app(tmp_path, "demo", rec)
    app, _, _ = _load_render_module()._process_one(
        str(tmp_path / "demo.yml"), tenant_domain="dev.local", apps_subdomain="apps",
        secret_seed={}, extra_eu_registries=[], strict=True, traefik_network="shared_net")
    assert app["fqdn"] == "game.dev.local"
    assert app["compose"]["services"]["demo"]["environment"] == ["U=https://game.dev.local/"]
    assert "traefik.http.routers.demo.rule=Host(`game.dev.local`)" in app["traefik_labels"]
    rec["nginx"]["subdomain"] = "game`) || Host(`auth"
    assert _rules(rec) == {"subdomain-not-a-label"}


def test_a_shared_password_guards_an_open_app(tmp_path):
    rec = _open()
    rec["nginx"].update(subdomain="game", password=True)
    _write_app(tmp_path, "demo", rec)

    def render(seed):
        return _load_render_module()._process_one(
            str(tmp_path / "demo.yml"), tenant_domain="dev.local", apps_subdomain="apps",
            secret_seed=seed, extra_eu_registries=[], strict=True, traefik_network="shared_net", origin_pull=True)

    app, secrets, _ = render({})
    minted = secrets["demo"]["PASSWORD_VISITORS"]
    assert len(minted) >= 16 and minted not in json.dumps(app["traefik_labels"])
    app, secrets, _ = render({"demo": {"PASSWORD_VISITORS": "password"}})
    assert secrets["demo"]["PASSWORD_VISITORS"] == "password"  # persisted, never re-minted
    labels = dict(x.split("=", 1) for x in app["traefik_labels"])
    assert labels["traefik.http.middlewares.demo-visitors.basicauth.users"] == "game:{SHA}W6ph5Mm5Pz8GgiULbPgzG37mj9g="
    for router in ("demo", "demo-origin"):  # every door, the limit first
        assert labels["traefik.http.routers.%s.middlewares" % router].startswith(
            "open-app-ratelimit@file,demo-visitors@docker,private-cache@file,")
    assert 200 not in app["smoke_entry"]["expect"]
    app, _, violations = render({"demo": {"PASSWORD_VISITORS": "krátké heslo"}})
    assert app is None and "krátké" not in str(violations)
    rec["nginx"]["password"] = "hunter22"
    assert _rules(rec) == {"password-not-a-switch"}
    closed = copy.deepcopy(GOOD)
    closed["nginx"] = {"auth": "none", "password": True}
    assert _rules(closed) == {"password-needs-open-net"}


def test_open_net_is_created_internal_and_checked():
    tasks = yaml.safe_load((REPO / "tasks/stacks/shared-network.yml").read_text())
    create, read, refuse = [t for t in tasks if "open_net" in t["name"]]
    assert "--internal" in create["ansible.builtin.command"].split()
    assert read["register"] in refuse["ansible.builtin.assert"]["that"]
    assert all(t["tags"] == ["always"] for t in (create, read, refuse))
    traefik = yaml.safe_load((REPO / "roles/pazny.traefik/defaults/main.yml").read_text())
    assert "open_net" in traefik["traefik_networks"]
    assert "\n  open_net:\n    external: true" in (REPO / "templates/stacks/infra/docker-compose.yml.j2").read_text()
    middlewares = (REPO / "roles/pazny.traefik/templates/dynamic/middlewares.yml.j2").read_text()
    assert "\n    open-app-ratelimit:\n      rateLimit:" in middlewares
    assert "\n    private-cache:\n      headers:" in middlewares

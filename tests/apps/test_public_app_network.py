"""A public app (nginx.auth none) may live on public_net alone, away from shared_net's databases.

Security path (operator 2026-12-23): the parser refuses every half-way shape, and the rendered
override joins public_net and nothing else, Traefik's network label included.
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

TEMPLATE = REPO / "roles/pazny.apps_runner/templates/apps-compose-override.yml.j2"


def _public(networks=("public_net",), auth="none", **more):
    rec = copy.deepcopy(GOOD)
    svcs = rec["compose"]["services"]
    svcs["demo"]["networks"] = list(networks) if isinstance(networks, tuple) else networks
    svcs.update({name: dict(svcs["demo"], ports=[], networks=nets) for name, nets in more.items()})
    if auth:
        rec["nginx"] = {"auth": auth}
    return rec


@pytest.mark.parametrize("rec,rules", [
    (_public(), set()),
    (_public(auth="proxy"), {"public-net-needs-auth-none"}),
    (_public(auth="oidc"), {"public-net-needs-auth-none"}),
    (_public(auth=None), {"public-net-needs-auth-none"}),  # the default is proxy
    (_public(("public_net", "shared_net")), {"public-net-not-alone"}),
    (_public(("apps_net", "public_net")), {"public-net-not-alone"}),
    (_public(("gated_net", "public_net")), {"public-net-not-alone"}),
    (_public({"public_net": {"aliases": ["traefik"]}}), {"public-net-not-alone"}),
    (_public(db=None), {"public-net-not-alone"}),  # omitted = apps_net + shared_net
    (_public(db=["apps_net"]), {"public-net-not-alone"}),
])
def test_public_net_is_all_or_nothing(rec, rules):
    assert _rules(rec) == rules


def test_the_rendered_app_joins_public_net_only(tmp_path):
    _write_app(tmp_path, "demo", _public())
    app, _, violations = _load_render_module()._process_one(
        str(tmp_path / "demo.yml"), tenant_domain="dev.local", apps_subdomain="apps",
        secret_seed={}, extra_eu_registries=[], strict=True, traefik_network="shared_net")
    assert not violations
    env = jinja2.Environment(trim_blocks=True)
    env.filters["to_json"] = json.dumps
    out = yaml.safe_load(env.from_string(TEMPLATE.read_text()).render(
        _apps_render={"apps": [app]}, apps_traefik_network="shared_net", ansible_managed="t"))
    svc = out["services"]["demo"]
    assert svc["networks"] == ["public_net"]
    assert [x for x in svc["labels"] if x.startswith("traefik.docker.network=")] == [
        "traefik.docker.network=public_net"]
    assert out["networks"]["public_net"] == {"external": True}

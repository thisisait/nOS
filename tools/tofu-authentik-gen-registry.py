#!/usr/bin/env python3
"""ADR-0001 Phase 1 — regenerate the OpenTofu Authentik service registry.

Reads the SAME source of truth the imperative blueprint uses — the per-plugin
`authentik:` blocks aggregated by load_plugins.run_aggregators into
authentik-base.inputs.clients — and writes a flat, data-driven registry that
the tfvars template iterates into `var.authentik_services` (for_each).

This is NOT a YAML→HCL code generator (ADR-0001 §9 trap): the HCL is a single
hand-authored `for_each` module; this only refreshes the DATA list. Add a
plugin → re-run this → it appears in tofu. Run whenever plugin authentik:
blocks change:

    python3 tools/tofu-authentik-gen-registry.py

Writes state/tofu-authentik-services.yml (committed; values stay as Jinja
strings — resolved at playbook time by the tfvars template).

    --apps-dir DIR --out FILE   the microbiome supplement (tasks/microbiome.yml): only the rows
                                of the manifests in DIR, tombstones against FILE; exit 2 when a
                                member's slug is a live public row. Never writes the public file.
"""
from __future__ import annotations

import pathlib
import sys

import yaml

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "files/anatomy"))
from module_utils import load_plugins  # noqa: E402

OUT = REPO / "state" / "tofu-authentik-services.yml"


def _load_app_manifests(apps_root: pathlib.Path | None = None) -> list[dict]:
    """apps/<name>.yml harvest — mirrors nos_plugin_loader.py (X.3).

    The live loader passes app_manifests to run_aggregators, so the blueprint
    path always covered Tier-2 authentik: blocks. This generator originally
    didn't — blank #3 (engine=tofu) left documenso/roundcube/twofauth with NO
    provider at all (404 at the outpost): the blueprint render is a no-op
    under tofu and the registry was Tier-1-only. Same skip rules as the
    loader: `_`-prefixed and `.draft` files ignored, malformed files skipped.
    """
    manifests: list[dict] = []
    apps_root = apps_root or REPO / "apps"
    if not apps_root.is_dir():
        return manifests
    for app_yml in sorted(apps_root.iterdir()):
        name = app_yml.name
        if not (name.endswith(".yml") or name.endswith(".yaml")):
            continue
        if name.startswith("_") or ".draft" in name:
            continue
        try:
            parsed = yaml.safe_load(app_yml.read_text()) or {}
        except Exception:                                      # noqa: BLE001
            continue
        if isinstance(parsed, dict):
            manifests.append(parsed)
    return manifests


def _arg(flag: str) -> pathlib.Path | None:
    argv = sys.argv[1:]
    if flag not in argv:
        return None
    i = argv.index(flag)
    if i + 1 >= len(argv):
        raise SystemExit(f"{flag} needs a path")
    return pathlib.Path(argv[i + 1]).expanduser()


def main() -> int:
    apps_dir, out = _arg("--apps-dir"), _arg("--out")
    if (apps_dir is None) != (out is None):
        print("FAIL: --apps-dir and --out go together", file=sys.stderr)
        return 2
    plugins = load_plugins.discover(REPO / "files/anatomy/plugins")
    # NO template_vars — keep values as Jinja
    load_plugins.run_aggregators(plugins, app_manifests=_load_app_manifests(apps_dir))
    ab = {p.name: p for p in plugins}.get("authentik-base")
    if ab is None:
        print("FAIL: authentik-base plugin not discovered", file=sys.stderr)
        return 2

    clients = ab.inputs.get("clients", [])
    target = OUT
    if apps_dir is not None:
        # the members' rows only; a member never takes over a live public row (spec D8)
        clients = [c for c in clients if str(c.get("plugin_name") or "").startswith("app:")]
        public = (yaml.safe_load(OUT.read_text()) or {}).get("tofu_authentik_services", [])
        live = {r.get("slug") for r in public if not r.get("retired")}
        clash = sorted({c.get("slug") for c in clients} & live)
        if clash:
            print(f"FAIL: member slug(s) {clash} are live rows of {OUT.relative_to(REPO)}", file=sys.stderr)
            return 2
        target = out
    else:
        live = set()

    services = []
    seen_slugs: set[str] = set()
    for c in clients:
        slug = c.get("slug")
        if not slug:
            continue
        # Dedupe by slug — a service can appear via BOTH a Tier-1 plugin and a
        # app manifest. Aggregation order is plugins
        # first, so the plugin block wins; the tfvars map would otherwise
        # silently keep the LAST entry.
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        mode = c.get("mode") or c.get("provider_type")
        # external_host / launch_url carry the Jinja domain expr; keep verbatim.
        ext = c.get("external_host") or c.get("launch_url") or ""
        entry = {
            "slug": slug,
            "name": c.get("name") or slug,
            "mode": mode,                       # native_oidc | forward_auth | header_oidc
            # Enable expression VERBATIM (raw Jinja, e.g.
            # "{{ install_erpnext | default(false) }}") — the generator runs
            # WITHOUT template_vars, so it must never render this. The tfvars
            # template resolves it at playbook time (full play-var scope) and
            # skips falsy services. A block with no `enabled` field defaults
            # to False — mirroring the blueprint filter in
            # 10-oidc-apps.yaml.j2: `c.enabled | default(false) | bool`.
            "enabled": c.get("enabled", False),
            "external_host": ext,
        }
        # oauth2 identity (client_id + client_secret + redirect_uris) is emitted
        # ONLY for native_oidc. The aggregator already strips these from proxy
        # harvests; do not re-synthesize client_id here — that is the data-layer
        # seed of the MTI shared-base cascade (infisical, 2026-06-02). Pinned by
        # tests/anatomy/test_tofu_no_double_providers_on_forward_auth.py.
        if mode == "native_oidc":
            entry["client_id"] = c.get("client_id") or f"nos-{slug}"
            entry["client_secret"] = c.get("client_secret") or ""
            entry["redirect_uris"] = c.get("redirect_uris") or []
        services.append(entry)

    # A slug whose block was REMOVED stays as a disabled tombstone: the tofu
    # destroy-guard refuses deleting an un-registered slug, but applies the
    # delete of one whose `enabled` is off — the same path as install_*: false.
    # ponytail: tombstones accumulate; prune once every estate has applied.
    prior = (yaml.safe_load(target.read_text()) or {}).get("tofu_authentik_services", []) if target.is_file() else []
    for old in prior:
        # a member's tombstone never disables a live public row (the supplement is read last, last wins)
        if old.get("slug") not in seen_slugs and old.get("slug") not in live:
            old = {k: v for k, v in old.items() if k != "tier"}  # left the registry 2026-11-15: blueprint 20 owns the tier
            services.append({**old, "enabled": False, "retired": True})

    services.sort(key=lambda e: e["slug"])
    shown = OUT.relative_to(REPO) if target == OUT else target
    text = ("# GENERATED by tools/tofu-authentik-gen-registry.py from the\n"
            "# aggregated per-plugin authentik: blocks (ADR-0001 Phase 1).\n"
            "# Data only — the tfvars template resolves the Jinja + the\n"
            "# for_each module in terraform/authentik/services.tf consumes it.\n"
            + ("# Regenerate when plugin authentik: blocks change. Committed.\n" if target == OUT else
               "# The microbiome's rows (--apps-dir), rewritten every converge. Not committed.\n")
            + yaml.safe_dump({"tofu_authentik_services": services}, sort_keys=False,
                             default_flow_style=False, width=200))
    # --check (tools/regenerate.py, state/generated.yml): a plugin's authentik: block that never
    # reached this registry left rustfs behind forward-auth with no provider: the edge 404'd (11-13).
    if "--check" in sys.argv[1:]:
        current = target.read_text(encoding="utf-8") if target.is_file() else ""
        if current != text:
            print(f"{shown} is stale: run tools/tofu-authentik-gen-registry.py", file=sys.stderr)
            return 1
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print(f"wrote {len(services)} services -> {shown}")
    from collections import Counter
    print("modes:", dict(Counter(s["mode"] for s in services)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/python
# -*- coding: utf-8 -*-
# (c) 2026, This is AIT / nOS project
# GNU GPL v3.0 — distributed with the nOS Ansible playbook.
"""
nos_apps_render — Ansible module that walks ``apps/*.yml`` Tier-2 manifests,
validates them via ``module_utils.nos_app_parser``, runs the three deploy
gates (TLS / SSO / EU residency), resolves magic tokens with stable secret
seeding, and returns a structured result the caller can splice into
``service-registry.json``, Wing's ``systems`` table, Authentik's
``authentik_oidc_apps`` list, and the apps-stack compose override.

The module is INTENT-ONLY: it never writes to disk. The runner role
(``pazny.apps_runner``) takes the dict it returns and feeds it into the
existing template/lineinfile/include_role infrastructure.

Returned shape (what the role consumes):

    {
      "apps": [
        {
          "id": "documenso",
          "version": "1.0.0",
          "fqdn": "documenso.apps.dev.local",
          "category": "productivity",
          "auth_mode": "proxy" | "oidc" | "none",
          "compose": {<resolved compose service block(s)>},
          "traefik_labels": [<list of label strings>],
          "registry_entry": {<for service-registry.json>},
          "wing_system": {<for /api/v1/hub/systems upsert>},
          "authentik_entry": {<for authentik_oidc_apps>} | null,
          "kuma_monitor": {<for uptime_kuma manifest extension>},
          "smoke_entry": {<for state/smoke-catalog.yml extension>},
          "gdpr": {<full Article 30 record>},
          "secrets_used": ["PASSWORD_DB", "BASE64_32_SESSION", ...]
        },
        ...
      ],
      "generated_secrets": {
        "documenso": {"PASSWORD_DB": "...", "BASE64_32_SESSION": "..."},
        ...
      },
      "gate_violations": [<list of human-readable strings>]
    }

The role emits a hard fail when ``gate_violations`` is non-empty (unless
``apps_force: true``). Each violation includes the app id and the gate
that fired so the operator can fix it in one read.
"""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
    name: nos_apps_render
    short_description: Parse, gate, and resolve Tier-2 app manifests under apps/.
    description:
      - Discovers every apps/*.yml (skips _-prefixed files), parses + validates
        each via module_utils.nos_app_parser.parse_app_file, runs the TLS / SSO
        / EU-residency deploy gates, resolves magic tokens with stable secret
        seeding, and returns a structured dict for the runner role to consume.
    options:
      apps_dir:
        description: Directory containing apps/*.yml manifests.
        required: true
        type: path
      extra_apps_dir:
        description: |
          A second manifest dir (the microbiome snapshot, tasks/microbiome.yml).
          A stem in both dirs is a gate violation. Empty (default) = apps_dir only.
        required: false
        type: path
        default: ""
      tenant_domain:
        description: Primary TLD used in $SERVICE_FQDN_<APP> token expansion.
        required: true
        type: str
      host_alias:
        description: |
          Per-host segment slotted between the service name and the rest
          of the FQDN. Empty (default) drops the segment entirely; e.g.
          host_alias='lab' → documenso.lab.apps.dev.local.
        required: false
        type: str
        default: ""
      apps_subdomain:
        description: Subdomain segment for Tier-2 apps. Default 'apps'.
        required: false
        type: str
        default: "apps"
      secret_seed:
        description: |
          Pre-seed for PASSWORD/BASE64 tokens. Pass the previous run's
          generated_secrets here so values stay stable across runs.
        required: false
        type: dict
        default: {}
      eu_registries:
        description: Extra image registries treated as EU-resident.
        required: false
        type: list
        elements: str
        default: []
      strict:
        description: Raise on first gate violation. Default false (collect all).
        required: false
        type: bool
        default: false
"""

import base64
import hashlib
import os
import sys

# Standard Ansible module API
from ansible.module_utils.basic import AnsibleModule  # noqa: E402

# nOS parser (relative import — module_utils is on sys.path during play)
try:
    from ansible.module_utils.nos_app_parser import (  # type: ignore[import]
        parse_app_file,
        gate_tls_required,
        gate_sso_required,
        gate_eu_residency,
        resolve_tokens,
        app_address,
        AppParseError,
    )
except Exception:  # pragma: no cover — pytest fallback path
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(_here, ".."))
    from module_utils.nos_app_parser import (  # type: ignore[no-redef]
        parse_app_file,
        gate_tls_required,
        gate_sso_required,
        gate_eu_residency,
        resolve_tokens,
        app_address,
        AppParseError,
    )


# ---------------------------------------------------------------------------
# Per-app derivations

def _fqdn_for(app_name, tenant_domain, host_alias="", subdomain=""):
    """Tier-2 hostname: <id>[.<host_alias>].<subdomain>.<tenant_domain>.

    `apps_subdomain` keeps Tier-2 out of Tier-1 routing so a 'gitea' Tier-2
    app can coexist with the Tier-1 pazny.gitea role on git.<tenant_domain>.

    `host_alias` slots a per-host segment for multi-instance deploys (lab,
    factory, branch). Empty (default) drops the segment so default deploys
    keep producing byte-identical FQDNs to the pre-Track-F layout.
    """
    sub = subdomain.strip(".") if subdomain else ""
    alias = (host_alias or "").strip(".")
    parts = [app_name]
    if alias:
        parts.append(alias)
    if sub:
        parts.append(sub)
    parts.append(tenant_domain)
    return ".".join(parts)


def _primary_port(record):
    """Resolve the app's primary HTTP port (used for Traefik label).

    Order of preference:
      1. record.meta.ports[0]                         (operator-declared)
      2. compose.services.<app_name>.ports[0]         (compose port mapping)
      3. fall back to 80                              (last resort, will warn)
    """
    name = record["meta"]["name"]
    meta_ports = (record.get("meta") or {}).get("ports") or []
    if meta_ports:
        try:
            return int(str(meta_ports[0]).split(":")[-1])
        except (TypeError, ValueError):
            pass
    services = ((record.get("compose") or {}).get("services") or {})
    svc = services.get(name) or next(iter(services.values()), {})
    for p in (svc.get("ports") or []):
        # accept "8080" / "8080:80" / "127.0.0.1:8080:80"
        try:
            return int(str(p).split(":")[-1])
        except (TypeError, ValueError):
            continue
    return 80


def _auth_mode(record):
    """Authentication mode hint for Traefik labels + Authentik provider type.

    Manifest may set `nginx.auth: proxy|oidc|none`. Default `proxy` (safest:
    Authentik forward-auth gates the request before it reaches the app).
    Operator must opt out explicitly to `none`, and the parser already
    enforces SSO requirements via gate_sso_required.
    """
    mode = ((record.get("nginx") or {}).get("auth") or "proxy").lower()
    if mode not in ("proxy", "oidc", "none"):
        mode = "proxy"
    return mode


def _traefik_labels(app_name, fqdn, port, auth_mode, traefik_network,
                    origin_pull=False, edge_token="", visitor=None):
    """Standard Traefik Docker-provider labels for a Tier-2 app. visitor = (name, password) or None."""
    name_safe = app_name.replace("_", "-")
    labels = [
        "traefik.enable=true",
        "traefik.docker.network={}".format(traefik_network),
        "traefik.http.routers.{}.rule=Host(`{}`)".format(name_safe, fqdn),
        "traefik.http.routers.{}.entrypoints=websecure".format(name_safe),
        "traefik.http.routers.{}.tls=true".format(name_safe),
        "traefik.http.services.{}.loadbalancer.server.port={}".format(name_safe, port),
    ]
    if auth_mode == "proxy":
        # Any peer on apps_net/shared_net can send X-authentik-* straight to the app; only
        # Traefik holds the edge token, and it overwrites a client-sent one. After authentik
        # so the token never reaches the outpost.
        labels += [
            "traefik.http.middlewares.{}-edge.headers.customrequestheaders.X-Nos-Edge-Token={}"
            .format(name_safe, edge_token),
            "traefik.http.routers.{0}.middlewares=authentik@file,{0}-edge@docker,security-headers@file,compress@file"
            .format(name_safe),
        ]
        # Sign-out: /outpost.goauthentik.io/ on the app host goes to the outpost, not the app
        # (row forward-auth-sign-out-route; services.yml.j2 `outpost`).
        labels += _outpost_labels(name_safe + "-outpost", fqdn, "websecure")
    else:
        # open_net = open to anyone (parser: auth none only), so the edge bounds its requests.
        limit = "open-app-ratelimit@file," if traefik_network == "open_net" else ""
        if visitor:
            # After the limit, so guesses are counted. {SHA}: checked on every file of a page, where
            # bcrypt would cost ~50 ms each; whoever reads the label reads credentials.yml too.
            digest = base64.b64encode(hashlib.sha1(visitor[1].encode()).digest()).decode()
            mw = "traefik.http.middlewares.{}-visitors.basicauth.".format(name_safe)
            labels += [mw + "users={}:{{SHA}}{}".format(visitor[0], digest),
                       mw + "realm=" + name_safe, mw + "removeheader=true"]
            limit += "{}-visitors@docker,private-cache@file,".format(name_safe)
        labels.append(
            "traefik.http.routers.{}.middlewares={}security-headers@file,compress@file"
            .format(name_safe, limit)
        )
    if origin_pull:
        # Twin on the mTLS-only Cloudflare origin-pull door; auth stays identical.
        r = "traefik.http.routers.{}".format(name_safe)
        o = "traefik.http.routers.{}-origin".format(name_safe)
        labels += [
            "{}.rule=Host(`{}`)".format(o, fqdn),
            "{}.entrypoints=websecure-origin".format(o),
            "{}.tls.options=origin-pull@file".format(o),
            "{}.service={}".format(o, name_safe),
        ] + [o + lbl[len(r):] for lbl in labels if lbl.startswith(r + ".middlewares=")]
        if auth_mode == "proxy":
            labels += [l for l in _outpost_labels(name_safe + "-outpost-origin", fqdn, "websecure-origin")
                       if ".tls=" not in l] + [
                "traefik.http.routers.{}-outpost-origin.tls.options=origin-pull@file".format(name_safe)]
    return labels


def _outpost_labels(router, fqdn, entrypoint):
    r = "traefik.http.routers." + router
    return [
        "{}.rule=Host(`{}`) && PathPrefix(`/outpost.goauthentik.io/`)".format(r, fqdn),
        "{}.entrypoints={}".format(r, entrypoint),
        "{}.tls=true".format(r),
        "{}.service=authentik-outpost@file".format(r),
        "{}.middlewares=security-headers@file".format(r),
    ]


def _rbac_tier(record):
    """The app's RBAC tier (1-4) for the directory.

    With an authentik block: the tier the blueprint binds, in the loader's order
    (authentik.tier, then nginx.rbac_tier); the parser refused a missing or
    out-of-range one, so nothing defaults or clamps. Without a block nothing is
    bound and the value is a directory label: nginx.rbac_tier, else 3, clamped.
    """
    ak = record.get("authentik")
    if isinstance(ak, dict):
        return ak["tier"] if ak.get("tier") is not None else record["nginx"]["rbac_tier"]
    raw = ((record.get("nginx") or {}).get("rbac_tier"))
    try:
        tier = int(raw) if raw is not None else 3
    except (TypeError, ValueError):
        tier = 3
    return max(1, min(4, tier))  # clamp


def _registry_entry(app_name, record, fqdn):
    """Shape that lines up with templates/service-registry.json.j2 schema.
    Note: `tier` is an INT — Tier-1 entries above use the int form too,
    so the consumer (Bone /api/services + Wing /systems) sees a uniform type.
    """
    meta = record.get("meta") or {}
    return {
        "id": "app_" + app_name,   # = _wing_system's id
        "name": app_name,
        "category": meta.get("category", "app"),
        "tier": 2,
        "rbac_tier": _rbac_tier(record),   # the directory page shows tier 3-4
        "enabled": True,
        "toggle_var": "install_app_" + app_name,
        "domain": fqdn,
        "port": _primary_port(record),
        "url": "https://{}/".format(fqdn),
        "type": "docker",
        "stack": "apps",
        "description": meta.get("summary", ""),
        # Future-UI cross-link metadata (Wing /apps cards consume these)
        "version": meta.get("version", "unknown"),
        "homepage": meta.get("homepage", ""),
    }


def _wing_system(app_name, record, fqdn, auth_mode, rbac_tier):
    """Shape that fits Wing's POST /api/v1/hub/systems upsert payload.

    Includes future-UI cross-link metadata (auth_mode, rbac_tier,
    gdpr_id, traefik_router) so Wing's planned /apps cards can link to
    /gdpr/<id>, the Traefik dashboard router page, and the Authentik
    application slug without re-derivation.
    """
    meta = record.get("meta") or {}
    return {
        "id": "app_" + app_name,
        "name": meta.get("name", app_name),
        "type": "app",
        "category": meta.get("category", "app"),
        "stack": "apps",
        "domain": fqdn,
        "port": _primary_port(record),
        "url": "https://{}/".format(fqdn),
        "enabled": True,
        # Future-UI metadata
        "tier": 2,
        "rbac_tier": rbac_tier,
        "auth_mode": auth_mode,
        "version": meta.get("version", "unknown"),
        "homepage": meta.get("homepage", ""),
        "gdpr_id": "app_" + app_name,             # gdpr_processing.id
        "traefik_router": app_name.replace("_", "-"),
        "authentik_slug": app_name.replace("_", "-") if auth_mode != "none" else None,
    }


def _authentik_entry(app_name, record, fqdn, auth_mode, secrets_):
    """Shape mirroring entries in default.config.yml authentik_oidc_apps.

    auth=none → no Authentik entry needed.
    auth=oidc → OAuth2 provider (redirect_uris).
    auth=proxy → Proxy provider (external_host + type: proxy).
    """
    if auth_mode == "none":
        return None
    meta = record.get("meta") or {}
    common = {
        "name": meta.get("name") or app_name,
        "slug": app_name.replace("_", "-"),
        "enabled": True,
        "client_id": "nos-app-" + app_name,
        "client_secret": secrets_.get(
            "PASSWORD_AUTHENTIK",
            "REPLACE_ME_app_" + app_name + "_authentik",
        ),
    }
    if auth_mode == "oidc":
        # Apps wired to OIDC are expected to declare their callback path
        # in the manifest's nginx.oidc_callback hint; default = /oauth/callback.
        callback = ((record.get("nginx") or {}).get("oidc_callback")
                    or "/oauth/callback")
        common["redirect_uris"] = "https://{}{}".format(fqdn, callback)
    else:  # proxy
        common["external_host"] = "https://{}".format(fqdn)
        common["launch_url"] = "https://{}".format(fqdn)
        common["type"] = "proxy"
    return common


def _kuma_monitor(app_name, record, fqdn, auth_mode):
    """Pseudo-manifest entry the existing pazny.uptime_kuma role consumes
    via the runtime fact extension (see C3)."""
    return {
        "id": "app_" + app_name,
        "domain_var": "__inline__",
        "_resolved_domain": fqdn,
        "install_flag": "__always__",
        "auth_mode": auth_mode,  # proxy = forward_auth: the monitor stops at the gate
        "stack": "apps",
        "category": (record.get("meta") or {}).get("category", "app"),
    }


def _smoke_entry(app_name, fqdn, password=False):
    """Auto-extending entry for state/smoke-catalog.yml. The runner appends
    these so every onboarded Tier-2 app gets a smoke probe automatically.

    Status code shape:
      200 — app rendered (no auth gate)
      301/302/308 — redirect to Authentik for proxy auth, or app's own /login
      401 — proxy gate response before user logs in
      502 — Traefik gets the request but the upstream container is still
            booting (first 30-60s after compose-up). Smoke runs immediately
            after stack-up so this is the most common transient.
    """
    return {
        "id": "app_" + app_name,
        "url": "https://{}/".format(fqdn),
        # behind the visitor password a 200 means the password is not asked for
        "expect": [401, 502] if password else [200, 301, 302, 308, 401, 502],
        "tier": 2,
        "note": "Tier-2 app onboarded via apps_runner",
    }


# ---------------------------------------------------------------------------
# Compose service block resolution

def _resolve_compose_block(app_name, record, tenant_domain, secret_seed,
                           host_alias="", apps_subdomain=""):
    """Walk record.compose.services, resolve magic tokens in every string
    field, return (resolved compose dict, generated secrets dict, secret keys
    actually used).

    Pass-through of host_alias + apps_subdomain so $SERVICE_FQDN_<APP>
    resolves to ``<host>[.<host_alias>].<apps_subdomain>.<tenant_domain>``
    matching what _fqdn_for() emits for the Traefik label. Without this the
    env-var FQDN diverges from the Traefik route — Documenso ends up
    advertising https://documenso.dev.local/ in NEXT_PUBLIC_WEBAPP_URL while
    Traefik actually routes documenso.apps.dev.local. Magic-link emails
    would point at a host with no route.
    """
    import json
    compose = record.get("compose") or {}

    # Serialize → token-resolve → deserialize. Resolves tokens uniformly across
    # nested env strings, image refs, command lines, etc. without per-key
    # special-casing.
    raw = json.dumps(compose, ensure_ascii=False)
    resolved, secrets = resolve_tokens(
        raw, app_name=app_name, tenant_domain=tenant_domain,
        secret_seed=secret_seed,
        host_alias=host_alias, apps_subdomain=apps_subdomain,
    )
    try:
        out = json.loads(resolved)
    except ValueError as exc:
        raise AppParseError(app_name, [
            "compose JSON re-parse failed after token resolve: {}".format(exc),
        ])
    return out, secrets, sorted(secrets.keys())


# ---------------------------------------------------------------------------
# Main per-app processor

def _app_traefik_network(record, default_net, app_name):
    """SEC-02: if the primary service declares exactly ONE custom network (e.g.
    `networks: [gated_net]`), Traefik's docker-provider must route the app over
    THAT network, not the global shared bus — else Traefik (not on the gated net
    for label routing) can't reach the isolated backend. Falls back to the global
    apps_traefik_network for the normal (apps_net + shared_net) apps."""
    svcs = ((record.get("compose") or {}).get("services") or {})
    svc = svcs.get(app_name) or svcs.get(app_name.replace("_", "-")) or {}
    nets = svc.get("networks")
    if isinstance(nets, list) and len(nets) == 1 and nets[0] not in ("apps_net", default_net):
        return nets[0]
    return default_net


def _process_one(path, tenant_domain, apps_subdomain, secret_seed,
                 extra_eu_registries, strict, traefik_network,
                 host_alias="", origin_pull=False):
    """Return ({app dict OR None}, {generated secrets OR {}}, [violations])."""
    name = os.path.splitext(os.path.basename(path))[0]
    try:
        record = parse_app_file(path)
    except AppParseError as exc:
        return None, {}, [
            "[{}] {}".format(exc.app_name, v) for v in exc.violations
        ]
    except Exception as exc:  # noqa: BLE001
        return None, {}, ["[{}] unexpected: {}".format(name, exc)]

    violations = []

    # Gate 1 — TLS required for sensitive subjects
    if gate_tls_required(record):
        # The runner role enforces TLS at the Traefik label level
        # (entrypoints=websecure, tls=true). Nothing to validate here beyond
        # that the manifest didn't ask for plain HTTP — which the parser
        # already rejected at validate() time. So this is informational.
        pass

    # Gate 2 — SSO required when legal_basis: consent
    if gate_sso_required(record):
        mode = _auth_mode(record)
        if mode == "none":
            violations.append(
                "[{}] gate_sso_required: legal_basis=consent demands "
                "Authentik wiring (nginx.auth must be 'proxy' or 'oidc')"
                .format(name)
            )

    # Gate 3 — EU residency
    eu_ok, eu_offenders = gate_eu_residency(record, extra_eu_registries=extra_eu_registries)
    if not eu_ok:
        for o in eu_offenders:
            violations.append(
                "[{}] gate_eu_residency: {}".format(name, o)
            )

    if violations and strict:
        return None, {}, violations

    # Per-app secret seed (operator's previous-run secrets, if any)
    seed_for_app = dict((secret_seed or {}).get(name, {}) or {})
    if not seed_for_app.get("EDGE_TOKEN"):  # empty: Traefik would delete the header
        seed_for_app.pop("EDGE_TOKEN", None)

    label, apps_subdomain = app_address(record, name, apps_subdomain)
    fqdn = _fqdn_for(label, tenant_domain, host_alias=host_alias,
                     subdomain=apps_subdomain)
    port = _primary_port(record)
    auth_mode = _auth_mode(record)

    # Resolve compose block tokens — pass host_alias + apps_subdomain so
    # $SERVICE_FQDN_* in env strings matches the Traefik-routed hostname.
    try:
        compose_resolved, generated_secrets, secrets_used = _resolve_compose_block(
            name, record, tenant_domain,
            dict(seed_for_app, **{"FQDN_" + name.upper().replace("-", "_"): fqdn}),
            host_alias=host_alias,
            apps_subdomain=apps_subdomain,
        )
    except AppParseError as exc:
        return None, {}, ["[{}] {}".format(exc.app_name, v) for v in exc.violations]

    # The edge token is persisted like any secret, used or not, so labels stay stable.
    edge_token, edge_secret = resolve_tokens(
        "$SERVICE_EDGE_TOKEN", app_name=name, tenant_domain=tenant_domain,
        secret_seed=dict(seed_for_app, **generated_secrets))
    generated_secrets.update(edge_secret)

    visitor = None
    if (record.get("nginx") or {}).get("password"):
        pw, pw_secret = resolve_tokens(
            "$SERVICE_PASSWORD_VISITORS", app_name=name, tenant_domain=tenant_domain,
            secret_seed=dict(seed_for_app, **generated_secrets))
        generated_secrets.update(pw_secret)
        if len(pw) < 8 or not (pw.isascii() and pw.isprintable()):
            return None, {}, ["[{}] app_secrets.{}.PASSWORD_VISITORS needs 8 or more characters, "
                              "without diacritics".format(name, name)]
        visitor = (label, pw)

    # Authentik entry (if applicable) + RBAC tier for the runtime
    # extension of authentik_app_tiers in apps_runner post.yml.
    authentik = _authentik_entry(name, record, fqdn, auth_mode, generated_secrets)
    rbac_tier = _rbac_tier(record)

    out = {
        "id": name,
        "version": (record.get("meta") or {}).get("version", "unknown"),
        "fqdn": fqdn,
        "category": (record.get("meta") or {}).get("category", "app"),
        "image_source": (record.get("meta") or {}).get("image_source", "registry"),
        "auth_mode": auth_mode,
        "rbac_tier": rbac_tier,
        "compose": compose_resolved,
        "traefik_labels": _traefik_labels(
            name, fqdn, port, auth_mode,
            _app_traefik_network(record, traefik_network, name),
            origin_pull=origin_pull, edge_token=edge_token, visitor=visitor),
        "registry_entry": _registry_entry(name, record, fqdn),
        "wing_system": _wing_system(name, record, fqdn, auth_mode, rbac_tier),
        "authentik_entry": authentik,
        "kuma_monitor": _kuma_monitor(name, record, fqdn, auth_mode),
        "smoke_entry": _smoke_entry(name, fqdn, bool(visitor)),
        "gdpr": record.get("gdpr") or {},
        "secrets_used": secrets_used,
    }
    return out, ({name: generated_secrets} if generated_secrets else {}), violations


# ---------------------------------------------------------------------------
# Ansible entrypoint

def main():
    module = AnsibleModule(
        argument_spec=dict(
            apps_dir=dict(type="path", required=True),
            extra_apps_dir=dict(type="path", default=""),
            tenant_domain=dict(type="str", required=True),
            host_alias=dict(type="str", default=""),
            apps_subdomain=dict(type="str", default="apps"),
            secret_seed=dict(type="dict", default={}),
            eu_registries=dict(type="list", elements="str", default=[]),
            strict=dict(type="bool", default=False),
            traefik_network=dict(type="str", default="shared_net"),
            # apps_skip: manifest ids (file stems) this estate declines.
            skip=dict(type="list", elements="str", default=[]),
            # Twin every router onto websecure-origin (traefik_origin_pull_enabled).
            origin_pull=dict(type="bool", default=False),
        ),
        supports_check_mode=True,
    )
    p = module.params
    dirs = [d for d in (p["apps_dir"], p["extra_apps_dir"]) if d and os.path.isdir(d)]
    if not dirs:
        module.exit_json(changed=False, apps=[], generated_secrets={},
                         gate_violations=[],
                         msg="apps_dir {} does not exist — nothing to render".format(p["apps_dir"]))

    apps = []
    generated = {}
    violations = []
    seen = set()
    for apps_dir in dirs:
        for fname in sorted(os.listdir(apps_dir)):
            if not fname.endswith((".yml", ".yaml")):
                continue
            if fname.startswith("_"):  # skip templates
                continue
            if fname.endswith((".draft", ".draft.yml", ".draft.yaml")):
                continue
            stem = os.path.splitext(fname)[0]
            if stem in set(p["skip"]):
                continue
            if stem in seen and apps_dir == p["extra_apps_dir"]:
                violations.append("[{}] declared in apps/ and in the microbiome".format(stem))
                continue
            seen.add(stem)
            path = os.path.join(apps_dir, fname)
            app, secrets, viol = _process_one(
                path,
                tenant_domain=p["tenant_domain"],
                host_alias=p["host_alias"],
                apps_subdomain=p["apps_subdomain"],
                secret_seed=p["secret_seed"],
                extra_eu_registries=p["eu_registries"],
                strict=p["strict"],
                traefik_network=p["traefik_network"],
                origin_pull=p["origin_pull"],
            )
            if app is not None:
                apps.append(app)
            generated.update(secrets)
            violations.extend(viol)

    module.exit_json(
        changed=False,  # render is pure / cacheable; the role drives changes
        apps=apps,
        generated_secrets=generated,
        gate_violations=violations,
        ids=[a["id"] for a in apps],
    )


if __name__ == "__main__":
    main()

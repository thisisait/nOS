"""nos_app_parser — parser + validator for Tier-2 apps (`apps/<name>.yml`).

Tier-2 apps are Coolify-style templates: a single YAML file with `meta:`,
`gdpr:`, and `compose:` blocks. Onboarding cost is ~30 min once the
schema is internalised, vs the ~half-day cost of writing a full
`pazny.<service>` role for a Tier-1 app. The trade-off: Tier-2 apps
get stack-level integration only — host loopback, networks, nginx vhost
auto-derivation — but no bespoke post-start API calls, no OIDC
auto-provisioning, no DB-prep tasks.

GDPR: the parser is the gate. **A Tier-2 app cannot deploy without a
complete `gdpr:` block.** This module surfaces three deploy gates the
runner must consult before `docker compose up`:

- ``gate_tls_required``  — if the app processes ``end_users`` data, the
  vhost must terminate TLS. Reject deploy without ssl_cert_path.
- ``gate_sso_required``  — if ``legal_basis == "consent"``, an authenticated
  Authentik identity channel is required so any consent later captured can be
  ATTRIBUTED to a real subject. SSO is NOT consent collection — see
  ``consent_capture_satisfied`` (pure additive, never called) + Wing's
  gdpr_consent registry.
- ``gate_eu_residency``  — if ``transfers_outside_eu == false``, every
  compose service image must come from an EU-or-neutral registry
  (docker.io, ghcr.io, registry.gitlab.com, lscr.io, quay.io). Reject
  US-only registries (gcr.io, public.ecr.aws, mcr.microsoft.com).

The parser is plain Python so it's unit-testable without Ansible. The
runner role (``pazny.apps_runner``, lands D4) imports it via
``ansible.module_utils.nos_app_parser`` from a custom action plugin or
a small helper module.

Spec lives in ``state/schema/app.schema.json`` (D3 too). Worked example
in ``apps/_template.yml``.
"""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import base64
import os
import re
import secrets
import string
import sys
from typing import Any, Dict, List, Optional, Tuple

try:
    import yaml  # PyYAML
except Exception:  # pragma: no cover
    yaml = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Errors

class AppParseError(ValueError):
    """Raised when an app manifest fails schema or gate validation.

    Carries ``app_name`` (from the file basename, even if parse failed
    before reading ``meta.name``) and a list of structured ``violations``
    so the runner can surface them all at once instead of one at a time.
    """

    def __init__(self, app_name: str, violations: List[str]):
        self.app_name = app_name
        self.violations = list(violations)
        msg = "App %r failed validation:\n  - %s" % (
            app_name, "\n  - ".join(self.violations),
        )
        super(AppParseError, self).__init__(msg)


# ---------------------------------------------------------------------------
# Schema constants — the contract operators write against

REQUIRED_TOP_LEVEL = ("meta", "gdpr", "compose")

REQUIRED_META = ("name", "version", "summary")

# meta.image_source: `local` = every image is built on this host, so a host without
# it skips the app by name; `registry` (default) must resolve or the runner refuses.
IMAGE_SOURCES = ("registry", "local")

# `gdpr` block — every key REQUIRED. No defaults. The whole point is
# that operators have to think about each one before the app deploys.
REQUIRED_GDPR = (
    "purpose",                # plain-language sentence: why we process
    "legal_basis",            # GDPR Art 6(1) — see GDPR_LEGAL_BASES
    "data_categories",        # list — which categories of personal data
    "data_subjects",          # list — whose data: end_users / employees / partners
    "retention_days",         # int — auto-erasure horizon, 0 = forever (REJECT in gate)
    "processors",             # list — third-party processors. [] OK, but explicit.
    "transfers_outside_eu",   # bool — drives gate_eu_residency
)

GDPR_LEGAL_BASES = (
    "consent",                # Art 6(1)(a) — opt-in, withdrawable
    "contract",               # Art 6(1)(b) — necessary to deliver service
    "legal_obligation",       # Art 6(1)(c) — required by law
    "vital_interests",        # Art 6(1)(d) — life-or-death
    "public_task",            # Art 6(1)(e) — public interest
    "legitimate_interests",   # Art 6(1)(f) — balancing test
)

# Data subject categories that flip ``gate_tls_required`` ON.
SENSITIVE_DATA_SUBJECTS = ("end_users", "patients", "minors", "employees")

# Image registries we consider EU-or-neutral. US-only registries get
# rejected when ``transfers_outside_eu: false``.
# (Trade-off: docker.io is US-headquartered but mirrors globally and
# is the de-facto registry; we treat it as neutral. Strict operators
# can override the allow-list via ``app_eu_registries`` group var.)
DEFAULT_EU_REGISTRIES = (
    "docker.io",
    "ghcr.io",
    "registry.gitlab.com",
    "lscr.io",          # linuxserver
    "quay.io",
    "registry.k8s.io",  # mirrored, OK
)

US_ONLY_REGISTRIES = (
    "gcr.io",
    "public.ecr.aws",
    "mcr.microsoft.com",
    "us-docker.pkg.dev",
)


# ---------------------------------------------------------------------------
# Loader

def load_app_file(path: str) -> Dict[str, Any]:
    """Read a YAML app manifest, return the parsed dict.

    Raises ``AppParseError`` on YAML parse failure. Does NOT validate
    the schema — call ``validate(record)`` after.
    """
    if yaml is None:
        # Surface the offending interpreter so the operator knows where
        # to install pyyaml. Ansible's auto-discovered interpreter on
        # macOS is /opt/homebrew/bin/python3, which Homebrew's python@3.13
        # upgrades occasionally strip pyyaml from. The pazny.apps_runner
        # role's main.yml ensures pyyaml is present before invoking the
        # render module — this branch is the safety net for callers
        # importing the parser directly.
        raise RuntimeError(
            "PyYAML required for nos_app_parser. Install with: "
            + sys.executable + " -m pip install --user --break-system-packages pyyaml"
        )
    app_name = os.path.splitext(os.path.basename(path))[0]
    try:
        with open(path, "r") as fh:
            data = yaml.safe_load(fh) or {}
    except yaml.YAMLError as exc:
        raise AppParseError(app_name, ["YAML parse error: %s" % exc])
    if not isinstance(data, dict):
        raise AppParseError(app_name, ["top-level must be a mapping"])
    return data


# ---------------------------------------------------------------------------
# Schema validation — pure structural checks

def validate(record: Dict[str, Any], app_name: Optional[str] = None) -> None:
    """Validate an app record against the Tier-2 schema.

    Raises ``AppParseError`` accumulating ALL violations found. Caller
    sees every issue at once, not the first.

    The mandatory-`gdpr:`-block check is the highest-priority validation:
    if `gdpr:` is missing the parser refuses to look at anything else.
    """
    name = app_name or (record.get("meta", {}) or {}).get("name") or "<unknown>"
    violations: List[str] = []

    # ── 1. Top-level shape ──────────────────────────────────────────────
    for key in REQUIRED_TOP_LEVEL:
        if key not in record:
            violations.append("missing top-level key %r" % key)

    # GDPR check is the PRIMARY entry gate. If the block isn't there,
    # bail immediately — a runner that ignored other violations and
    # still deployed would create unregistered processing activity, a
    # GDPR Art 30 breach.
    if "gdpr" not in record:
        raise AppParseError(name, [
            "MANDATORY `gdpr:` block missing — Tier-2 apps cannot deploy "
            "without a complete GDPR Article 30 record. See "
            "apps/_template.yml for the required keys."
        ] + violations)

    # ── 2. meta block ───────────────────────────────────────────────────
    meta = record.get("meta") or {}
    if not isinstance(meta, dict):
        violations.append("`meta` must be a mapping")
    else:
        for key in REQUIRED_META:
            if not meta.get(key):
                violations.append("meta.%s is required and non-empty" % key)
        if "name" in meta and not _is_valid_app_name(meta["name"]):
            violations.append(
                "meta.name %r must match [a-z][a-z0-9-]*" % meta.get("name")
            )
        if meta.get("image_source", "registry") not in IMAGE_SOURCES:
            violations.append(
                "meta.image_source %r not in %s" % (meta.get("image_source"), list(IMAGE_SOURCES))
            )

    # ── 3. gdpr block — every key required ──────────────────────────────
    gdpr = record.get("gdpr") or {}
    if not isinstance(gdpr, dict):
        violations.append("`gdpr` must be a mapping")
    else:
        for key in REQUIRED_GDPR:
            if key not in gdpr:
                violations.append("gdpr.%s is required" % key)

        # Legal basis enum
        lb = gdpr.get("legal_basis")
        if lb is not None and lb not in GDPR_LEGAL_BASES:
            violations.append(
                "gdpr.legal_basis %r not in %s" % (lb, list(GDPR_LEGAL_BASES))
            )

        # Retention semantics: 0 means "forever", which is a GDPR Art 5(1)(e)
        # red flag (storage limitation). Operators that genuinely need
        # forever retention must opt out explicitly via retention_days: -1.
        rd = gdpr.get("retention_days")
        if rd is not None:
            if not isinstance(rd, int) or isinstance(rd, bool):
                violations.append("gdpr.retention_days must be an integer")
            elif rd == 0:
                violations.append(
                    "gdpr.retention_days: 0 is invalid — use a positive "
                    "integer for auto-erasure, or -1 to opt out explicitly"
                )

        # Type checks for list keys
        for list_key in ("data_categories", "data_subjects", "processors"):
            v = gdpr.get(list_key)
            if v is not None and not isinstance(v, list):
                violations.append("gdpr.%s must be a list" % list_key)

        # Type check for transfers_outside_eu
        teu = gdpr.get("transfers_outside_eu")
        if teu is not None and not isinstance(teu, bool):
            violations.append("gdpr.transfers_outside_eu must be a boolean")

        # Art. 6(1)(f) — LIA + Art. 14 origin. Root gate: parse_app_file
        # and the apps runner call validate(); do not re-check in the runner.
        ok_6f, reason_6f = legitimate_interests_satisfied(record)
        if not ok_6f:
            violations.append(reason_6f)

    # ── 4. compose block — minimal structural check ─────────────────────
    compose = record.get("compose") or {}
    if not isinstance(compose, dict):
        violations.append("`compose` must be a mapping")
    elif "services" not in compose:
        violations.append("compose.services is required")
    elif not isinstance(compose["services"], dict) or not compose["services"]:
        violations.append("compose.services must be a non-empty mapping")
    else:
        violations.extend(standards_violations(record))

    violations.extend(access_violations(record))

    if violations:
        raise AppParseError(name, violations)


def access_violations(record: Dict[str, Any]) -> List[str]:
    """An authentik block binds one tier, 1-4, no default: authentik.tier or
    nginx.rbac_tier, and both spellings, when present, say the same; nginx.auth
    agrees with the block's mode. An app with no block binds nothing; its
    nginx.rbac_tier is a directory label only."""
    ak = record.get("authentik")
    if not isinstance(ak, dict):
        return []
    out: List[str] = []
    nginx = record.get("nginx") if isinstance(record.get("nginx"), dict) else {}
    declared = {"authentik.tier": ak.get("tier"), "nginx.rbac_tier": nginx.get("rbac_tier")}
    declared = {k: v for k, v in declared.items() if v is not None}
    for k, v in declared.items():
        if not (isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 4):
            out.append("%s %r is not a tier 1-4" % (k, v))
    if len(set(map(repr, declared.values()))) > 1:
        out.append("authentik.tier and nginx.rbac_tier disagree: %s" % declared)
    if not declared:
        out.append("an authentik block needs a tier 1-4 (authentik.tier); there is no default")
    # The edge (nginx.auth, default proxy as the render reads it) and the provider agree.
    auth = str(nginx.get("auth") or "proxy").lower()
    mode = ak.get("mode") or ak.get("provider_type")
    want = {"none": (), "oidc": ("native_oidc",), "proxy": ("forward_auth", "header_oidc")}.get(auth)
    if want is not None and mode not in want:
        out.append("nginx.auth %s disagrees with authentik.mode %s (%s)" % (
            auth, mode, "auth none binds no provider: drop the block" if auth == "none"
            else "nginx.auth %s takes mode %s" % (auth, " or ".join(want))))
    return out


# ---------------------------------------------------------------------------
# nOS standards for the compose block. Each refusal starts with its rule name
# ("standard <rule>:") so whoever authored the manifest (often a model) can fix
# it point by point. Gate: tests/apps/test_app_standards.py.

# Docker's default capability set: cap_add may restore these after cap_drop ALL,
# never exceed them (apps/openhuman.yml.draft drops ALL, re-adds CHOWN/SETUID/SETGID).
DOCKER_DEFAULT_CAPS = frozenset((
    "AUDIT_WRITE", "CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "MKNOD",
    "NET_BIND_SERVICE", "NET_RAW", "SETFCAP", "SETGID", "SETPCAP", "SETUID", "SYS_CHROOT",
))

# A service with no `networks:` gets apps_net + the Traefik network from the
# runner (apps-compose-override.yml.j2). A declared list replaces that default,
# so it must hold apps_net; gated_net alone is SEC-02's Traefik-only net for a
# header-trust backend (apps/twofauth.yml). shared_net is the runner's own default.
APP_NETWORKS = ("apps_net", "shared_net", "gated_net")
# open_net (docker `internal`: Traefik in, nothing out) is all or nothing: every service of a
# nginx.auth none app, as exactly this list. A mapping could claim an alias there.
OPEN_NETWORK = "open_net"



def app_address(record: Dict[str, Any], name: str, apps_subdomain: str) -> Tuple[str, str]:
    """(first label, segment before the tenant domain) of the app's hostname.

    An open_net app sits right under the domain, <nginx.subdomain or name>.<tenant_domain>: Cloudflare proxies that
    level (`*.<domain>`, one certificate level) and can limit each visitor; `*.apps.<domain>` is
    DNS-only, so it named the host's own address (measured 2026-12-25).
    """
    services = ((record.get("compose") or {}).get("services") or {}).values()
    on_open = any(OPEN_NETWORK in _strings(d.get("networks")) for d in services if isinstance(d, dict))
    if not on_open:
        return name, apps_subdomain
    return str((record.get("nginx") or {}).get("subdomain") or name), ""


_PLATFORM_SECRET_RE = re.compile(
    r"^(KEAP_|WING_|BONE_|PULSE_|CORTEX_|INFISICAL_|AUTHENTIK_|NOS_|GLOBAL_PASSWORD)"
    r"|_API_TOKEN$|_EDGE_TOKEN$", re.IGNORECASE)
# ponytail: major.minor counts as a version (postgres has no patch level), so a
# semver image's 7.2 still floats on patch; a registry lookup would close that.
_VERSION_TAG_RE = re.compile(r"\d+\.\d+|\d{4}-?\d{2}-?\d{2}")
_VOLUME_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _strings(node: Any):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def _interpolations(text: str) -> List[str]:
    """Each `$NAME` / `${...}` (as written) compose would interpolate that is not a magic token."""
    out = []
    i = 0
    while True:
        i = text.find("$", i)
        if i < 0:
            return out
        if text.startswith("$$", i):
            i += 2
            continue
        m = _TOKEN_RE.match(text, i)
        if m:
            i = m.end()
            continue
        b = re.match(r"\$\{[^}]*\}?|\$[A-Za-z_][A-Za-z0-9_]*|\$", text[i:])
        out.append(b.group(0))
        i += b.end()


def _image_floats(image: str) -> bool:
    if "@sha256:" in image:
        return False
    tail = image.rsplit("/", 1)[-1]
    tag = tail.split(":", 1)[1] if ":" in tail else ""
    return tag in ("", "latest") or not _VERSION_TAG_RE.search(tag)


def _host_ports(svc: str, ports: Any, meta_ports: List[Any]) -> List[str]:
    v = []
    for p in ports or []:
        if isinstance(p, dict):
            ip, host = str(p.get("host_ip") or ""), p.get("published")
        else:
            s = str(p).split("/", 1)[0]
            ip, _, rest = s.rpartition(":")
            ip, _, host = ip.rpartition(":")  # "[ip:]host:container"; bare "C" has no host port
        if ip != "127.0.0.1":
            v.append("standard host-port-not-loopback: services.%s publishes %r on every "
                     "interface, past Traefik and Authentik; bind it as \"127.0.0.1:<host>:<container>\" "
                     "or drop ports: (Traefik reaches the container without one)" % (svc, p))
        if host in (None, "") and ip != "127.0.0.1":
            continue
        try:
            host = int(host)
        except (TypeError, ValueError):
            v.append("standard host-port-unparseable: services.%s port %r is not "
                     "127.0.0.1:<host>:<container> with one host port" % (svc, p))
            continue
        if host not in meta_ports:
            v.append("standard host-port-not-in-meta-ports: services.%s publishes host port %d "
                     "but meta.ports does not list it; add %d to meta.ports or drop the publish"
                     % (svc, host, host))
    return v


def standards_violations(record: Dict[str, Any]) -> List[str]:
    """nOS compose standards, one named reason per breach (empty = compliant)."""
    meta_ports = (record.get("meta") or {}).get("ports") or []
    v: List[str] = []
    services = (record.get("compose") or {}).get("services") or {}
    on_open = any(OPEN_NETWORK in _strings(d.get("networks"))
                  for d in services.values() if isinstance(d, dict))
    nginx = record.get("nginx") if isinstance(record.get("nginx"), dict) else {}
    if on_open and str(nginx.get("auth") or "proxy").lower() != "none":
        v.append("standard open-net-needs-auth-none: open_net is for an app open to anyone; "
                 "set nginx.auth: \"none\", or drop networks: to keep sign-on")
    label = nginx.get("subdomain")
    if on_open and label is not None and not _is_valid_app_name(label):
        v.append("standard subdomain-not-a-label: nginx.subdomain %r; one lowercase label, "
                 "e.g. \"game\"" % (label,))
    gate = nginx.get("password")
    if gate is not None and not isinstance(gate, bool):
        v.append("standard password-not-a-switch: nginx.password is true or false; the password itself lives in "
                 "credentials.yml, app_secrets.<app>.PASSWORD_VISITORS")
    elif gate and not on_open:
        v.append("standard password-needs-open-net: nginx.password guards an open_net app; "
                 "any other app has nginx.auth")
    for svc, d in services.items():
        d = d if isinstance(d, dict) else {}
        image = d.get("image")
        if isinstance(image, str) and _image_floats(image):
            v.append("standard floating-image-tag: services.%s image %r floats; pin a full "
                     "version tag (e.g. nginx:1.27.3-alpine) or an @sha256: digest" % (svc, image))
        v.extend(_host_ports(svc, d.get("ports"), meta_ports))
        labels = d.get("labels") or {}
        keys = labels.keys() if isinstance(labels, dict) else [str(l).split("=", 1)[0] for l in labels]
        if any(str(k).lower().startswith("traefik.") for k in keys):
            v.append("standard traefik-label: services.%s sets traefik.* labels; the runner derives "
                     "routing from meta.name + meta.ports[0], delete them" % svc)
        for key in ("extends", "env_file", "label_file", "build"):
            if key in d:
                v.append("standard host-file: services.%s uses %s, which reads a host file the "
                         "parser never sees; a manifest ships no files, inline it" % (svc, key))
        for ref in sorted(set(r for t in _strings(d) for r in _interpolations(t))):
            if _PLATFORM_SECRET_RE.search(re.split(r"[:?+-]", ref.strip("${}"), maxsplit=1)[0]):
                v.append("standard platform-secret: services.%s references %s, a platform "
                         "credential no tenant app may hold; remove it" % (svc, ref))
            else:
                v.append("standard env-interpolation: services.%s uses %s; only $SERVICE_FQDN_*, "
                         "$SERVICE_PASSWORD_*, $SERVICE_USER_*, $SERVICE_BASE64_*, $SERVICE_EDGE_TOKEN are filled, "
                         "write the value itself, or $$ for a literal $" % (svc, ref))
        for vol in d.get("volumes") or []:
            src, kind = (str(vol.get("source") or ""), vol.get("type")) if isinstance(vol, dict) \
                else (str(vol).split(":", 1)[0] if ":" in str(vol) else "", None)
            if "docker.sock" in src:
                v.append("standard docker-socket: services.%s mounts %s, root on the host; remove it"
                         % (svc, src))
            elif kind == "bind" or (src and not _VOLUME_NAME_RE.match(src)):
                v.append("standard bind-mount: services.%s mounts host path %r; a manifest ships no "
                         "files, use a named volume declared under compose.volumes" % (svc, src))
        nets = d.get("networks")
        if on_open:
            if nets != [OPEN_NETWORK]:
                v.append("standard open-net-not-alone: services.%s networks %r; one service on "
                         "open_net means every service has exactly networks: [open_net]"
                         % (svc, nets))
            for key in ("ports", "extra_hosts"):
                if d.get(key):
                    v.append("standard open-net-no-host-path: services.%s sets %s; an open_net app "
                             "has no path to or from the host, remove it (Traefik needs none)"
                             % (svc, key))
        elif nets is not None:
            nets = list(nets) if isinstance(nets, (list, dict)) else [nets]
            if "apps_net" not in nets and nets != ["gated_net"] or set(nets) - set(APP_NETWORKS):
                v.append("standard network-not-apps-net: services.%s networks %r; omit networks: "
                         "(the runner attaches apps_net) or list apps_net, nothing outside %s"
                         % (svc, nets, list(APP_NETWORKS)))
        limits = ((d.get("deploy") or {}).get("resources") or {}).get("limits") or {}
        if not (d.get("mem_limit") or limits.get("memory")) or not (d.get("cpus") or limits.get("cpus")):
            v.append("standard no-resource-limits: services.%s needs mem_limit and cpus "
                     "(e.g. mem_limit: 256m, cpus: 0.5)" % svc)
        if d.get("privileged"):
            v.append("standard privileged: services.%s is privileged; remove it" % svc)
        caps = [str(c).upper().replace("CAP_", "", 1) for c in d.get("cap_add") or []]
        dropped = [str(c).upper() for c in d.get("cap_drop") or []]
        if caps and ("ALL" not in dropped or set(caps) - DOCKER_DEFAULT_CAPS):
            v.append("standard cap-add: services.%s adds %s; cap_add may only restore Docker's "
                     "default capabilities after cap_drop: [ALL]" % (svc, caps))
        for key in ("network_mode", "pid", "ipc"):
            if str(d.get(key) or "").lower() == "host":
                v.append("standard host-namespace: services.%s sets %s: host; remove it" % (svc, key))
    return v


# ---------------------------------------------------------------------------
# Deploy gates — consulted by the runner before `docker compose up`

def gate_tls_required(record: Dict[str, Any]) -> bool:
    """True if processing demands TLS termination (end_users etc.).

    Runner enforcement: when this returns True, the rendered nginx
    vhost MUST point at a real cert (no self-signed-only fallback).
    """
    subjects = (record.get("gdpr") or {}).get("data_subjects") or []
    return any(s in SENSITIVE_DATA_SUBJECTS for s in subjects)


def gate_sso_required(record: Dict[str, Any]) -> bool:
    """True if the app needs an authenticated identity channel (Authentik).

    DOES NOT mean "SSO == consent". SSO is AUTHENTICATION; consent is a
    separate, explicit, recorded act (see ``consent_capture_satisfied`` and
    Wing's gdpr_consent registry). When ``legal_basis == "consent"`` we still
    require Authentik wiring, but only so that any consent later captured can
    be ATTRIBUTED to a real, authenticated subject — NOT because logging in is
    itself consent. Authentik proxy auth at minimum; native OIDC if the app
    supports it. Behaviour is byte-identical to the pre-decoupling gate; the
    change is in what the gate MEANS, plus the new ``consent_capture_satisfied``
    predicate below.
    """
    return (record.get("gdpr") or {}).get("legal_basis") == "consent"


# Consent-capture mechanisms the parser recognises in gdpr.consent_capture.
# Exported for tests + future consumers even though NOTHING in the runner reads
# it today (see consent_capture_satisfied — pure additive, never called).
CONSENT_CAPTURE_MECHANISMS = ("record-consent", "external", "none")


def consent_capture_satisfied(record: Dict[str, Any]) -> Tuple[bool, str]:
    """Honest check that consent is actually COLLECTED, not just SSO-gated.

    NOT CALLED ANYWHERE in the runner. This is a pure additive predicate —
    forward-ready metadata only, exactly like the consent_granted/
    consent_withdrawn event-whitelist entries. The runner
    (files/anatomy/library/nos_apps_render.py) does NOT consult it and there is
    NO opt-in enforcement var. So adding this function changes ZERO deploy
    outcomes; it exists to (a) make the "SSO == consent" falsehood nameable in
    code, and (b) give a future enforcement edit (or a Wing/CI audit) a single
    correct predicate to call instead of re-deriving the rule.

    The old gate conflated SSO enrollment with consent collection: an app
    declaring ``legal_basis: consent`` was deemed fine the moment Authentik was
    wired, even though NO consent record was ever written. That is the
    "consent == collected" falsehood this decoupling names.

    Returns ``(ok, reason)``:
      * ``(True, "")``                 — not a consent app (N/A), OR a declared
                                         writing mechanism is present & complete.
      * ``(False, "<advisory text>")`` — consent app with no/insufficient
                                         consent-capture declaration.

    The accepted declaration is an OPTIONAL ``gdpr.consent_capture`` sub-block:
        consent_capture:
          mechanism: record-consent   # record-consent | external | none
          activity: <gdpr_consent.activity slug>   # required for 'record-consent'
          attestation: <text/url>                  # required for 'external'
          tos_version_hash: <hash>                 # optional; pins terms shown
    """
    gdpr = record.get("gdpr") or {}
    if gdpr.get("legal_basis") != "consent":
        return True, ""  # gate not applicable to non-consent bases

    cc = gdpr.get("consent_capture")
    if not isinstance(cc, dict) or not cc:
        return False, (
            "legal_basis is 'consent' but no gdpr.consent_capture mechanism is "
            "declared. Authentik SSO is AUTHENTICATION, not consent — a real "
            "consent record must be written (e.g. via record-consent.php into "
            "the gdpr_consent registry). Add a gdpr.consent_capture block."
        )

    mech = cc.get("mechanism")
    if mech not in CONSENT_CAPTURE_MECHANISMS:
        return False, (
            "gdpr.consent_capture.mechanism %r not in %s"
            % (mech, list(CONSENT_CAPTURE_MECHANISMS))
        )
    if mech == "none":
        return False, (
            "gdpr.consent_capture.mechanism is 'none' — an explicit declaration "
            "that consent is NOT collected. Incompatible with legal_basis: "
            "consent. Use a different legal_basis or declare a real mechanism."
        )
    if mech == "record-consent" and not cc.get("activity"):
        return False, (
            "gdpr.consent_capture.mechanism 'record-consent' requires an "
            "'activity' slug (the gdpr_consent.activity the consent covers)."
        )
    if mech == "external" and not cc.get("attestation"):
        return False, (
            "gdpr.consent_capture.mechanism 'external' requires an 'attestation' "
            "field (text or URL pointing to where/how the external consent is "
            "collected + recorded) — bare 'external' would reintroduce the "
            "'consent == collected' false-positive this predicate exists to catch."
        )
    return True, ""


# Art. 14 origin flag required when legal_basis is legitimate_interests.
# from_subject → Art. 13 (collected from the data subject);
# not_from_subject → Art. 14 (obtained otherwise; information duty applies).
DATA_SOURCE_FLAGS = ("from_subject", "not_from_subject")


def legitimate_interests_satisfied(record: Dict[str, Any]) -> Tuple[bool, str]:
    """Honest check that Art. 6(1)(f) carries a balancing test (LIA) + Art. 14 origin.

    Same shape as ``consent_capture_satisfied``: returns ``(ok, reason)`` and
    is N/A (True, "") for every other legal basis — including ``consent``, so a
    future device.importer.yml on 6(1)(a) is not forced onto 6f.

    Called from ``validate()`` so the apps runner cannot deploy a 6f
    manifest that skipped the LIA. CI also pins the predicate directly
    (``tests/anatomy/test_gdpr_6f_gate.py``).

    Required when ``gdpr.legal_basis == legitimate_interests``:
        balancing_test: <non-empty LIA prose>
        data_source: from_subject | not_from_subject
    """
    gdpr = record.get("gdpr") or {}
    if gdpr.get("legal_basis") != "legitimate_interests":
        return True, ""

    lia = gdpr.get("balancing_test")
    if not isinstance(lia, str) or not lia.strip():
        return False, (
            "legal_basis is 'legitimate_interests' but no gdpr.balancing_test "
            "(LIA) is declared. Art. 6(1)(f) is not a default — record the "
            "interest, necessity, and balancing against the data subject's "
            "rights. Add a gdpr.balancing_test string."
        )

    ds = gdpr.get("data_source")
    if ds not in DATA_SOURCE_FLAGS:
        return False, (
            "legal_basis is 'legitimate_interests' but gdpr.data_source is "
            "missing or not in %s. Art. 14 applies when personal data are "
            "not obtained from the data subject — declare the origin."
            % (list(DATA_SOURCE_FLAGS),)
        )
    return True, ""


def gate_eu_residency(
    record: Dict[str, Any],
    extra_eu_registries: Optional[List[str]] = None,
) -> Tuple[bool, List[str]]:
    """Verify every compose image lives in an EU-or-neutral registry.

    Returns ``(ok, offending_images)``. Only enforced when
    ``gdpr.transfers_outside_eu == false``. If True, the parser
    short-circuits — operator has acknowledged the transfer.
    """
    gdpr = record.get("gdpr") or {}
    if gdpr.get("transfers_outside_eu") is True:
        return True, []  # explicitly acknowledged, parser is silent

    allowed = set(DEFAULT_EU_REGISTRIES)
    if extra_eu_registries:
        allowed.update(extra_eu_registries)

    services = ((record.get("compose") or {}).get("services") or {})
    offenders: List[str] = []
    for svc_name, svc in services.items():
        image = (svc or {}).get("image")
        if not image:
            continue  # build: directives are operator-built — assume OK
        registry = _split_registry(image)
        if registry in US_ONLY_REGISTRIES:
            offenders.append("%s -> %s (registry %s)" % (svc_name, image, registry))
        elif registry not in allowed:
            # Unknown explicit registry — flag for review. (Implicit
            # docker.io always matches `allowed`, so this only fires for
            # genuinely third-party hosts the operator named directly.)
            offenders.append("%s -> %s (registry %s, not in allow-list)" %
                             (svc_name, image, registry))
    return (not offenders), offenders


# ---------------------------------------------------------------------------
# Magic-token resolution (Coolify-style)
#
# Tier-2 templates use placeholders that the runner expands per-host. This
# keeps templates portable and readable — operators write
# ``$SERVICE_FQDN_IMMICH`` instead of `{{ tenant_domain }}`. The expansion
# happens AFTER schema validation so a mistyped token is reported with
# the rendered text in scope, not the raw placeholder.
#
# Supported tokens:
#   $SERVICE_FQDN_<APP>          -> immich[.<host_alias>][.<apps_subdomain>].<tenant_domain>
#   $SERVICE_PASSWORD_<SUFFIX>   -> 32-char random, suffix groups same secret
#   $SERVICE_USER_<SUFFIX>       -> <app>_user (lowercase suffix)
#   $SERVICE_BASE64_64_<NAME>    -> 64-byte base64 (e.g. session keys)
#   $SERVICE_BASE64_32_<NAME>    -> 32-byte base64
#   $SERVICE_EDGE_TOKEN          -> 32-char random; Traefik sends it as
#                                   X-Nos-Edge-Token (auth: proxy apps)
#
# `_<SUFFIX>` groups identical credentials across services that share a
# DB, e.g. $SERVICE_PASSWORD_POSTGRES is the same value wherever it
# appears in the same template. This matches Coolify's behaviour.

_TOKEN_RE = re.compile(
    r"\$SERVICE_(?:(FQDN|PASSWORD|USER|BASE64_64|BASE64_32)_([A-Z0-9_]+)|(EDGE)_(TOKEN)\b)"
)


def resolve_tokens(
    text: str,
    app_name: str,
    tenant_domain: str,
    secret_seed: Optional[Dict[str, str]] = None,
    host_alias: str = "",
    apps_subdomain: str = "",
) -> Tuple[str, Dict[str, str]]:
    """Expand magic tokens in `text`. Returns (expanded, secrets_dict).

    ``secrets_dict`` exposes generated PASSWORD/BASE64 values so the
    runner can persist them to ``credentials.yml`` — without persistence
    every run regenerates and breaks the app's saved data.

    ``secret_seed`` lets the runner pre-seed values from a previous run
    so PASSWORD/BASE64 tokens stay stable across re-renders.

    ``host_alias`` slots a per-host segment between the service name and
    the rest of the FQDN. Empty (default) drops the segment so default
    deploys keep producing byte-identical FQDNs to the pre-Track-F layout.

    ``apps_subdomain`` is injected between the host_alias slot and the
    TLD when set, e.g. apps_subdomain="apps" + tenant_domain="dev.local"
    yields ``$SERVICE_FQDN_DOCUMENSO`` → ``documenso.apps.dev.local``
    (or ``documenso.lab.apps.dev.local`` with host_alias="lab"). Default
    empty string keeps the legacy Tier-1 behaviour where tokens resolve
    directly under the TLD. Tier-2 callers (``library/nos_apps_render``)
    pass ``"apps"``.
    """
    seed = dict(secret_seed or {})
    out_secrets: Dict[str, str] = {}
    sub = (apps_subdomain or "").strip(".")
    alias = (host_alias or "").strip(".")

    def replace(match: re.Match) -> str:
        kind = match.group(1) or match.group(3)
        suffix = match.group(2) or match.group(4)
        cache_key = "%s_%s" % (kind, suffix)
        if cache_key in seed:
            value = seed[cache_key]
        elif kind == "FQDN":
            # APP suffix may include the app name itself (typical) or a
            # different subdomain like API. Lowercase it for the FQDN.
            host = suffix.lower().replace("_", "-")
            parts = [host]
            if alias:
                parts.append(alias)
            if sub:
                parts.append(sub)
            parts.append(tenant_domain)
            value = ".".join(parts)
        elif kind == "USER":
            value = "%s_%s" % (app_name, suffix.lower())
        elif kind in ("PASSWORD", "EDGE"):
            value = _random_password(32)
        elif kind == "BASE64_64":
            value = base64.b64encode(secrets.token_bytes(64)).decode("ascii")
        elif kind == "BASE64_32":
            value = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        else:
            return match.group(0)
        # Cache so the same token reappearing in `text` resolves identically.
        seed[cache_key] = value
        # Only secrets get returned to the caller (FQDN/USER are derivable).
        if kind in ("PASSWORD", "BASE64_64", "BASE64_32", "EDGE"):
            out_secrets[cache_key] = value
        return value

    expanded = _TOKEN_RE.sub(replace, text)
    return expanded, out_secrets


# ---------------------------------------------------------------------------
# High-level convenience: parse + validate + gate-check in one call

def parse_app_file(path: str) -> Dict[str, Any]:
    """Load + validate. Returns the parsed record.

    Does NOT run the deploy gates — those need runner context (cert
    paths, Authentik URL, registry allow-list overrides). The runner
    calls them separately with that context in scope.
    """
    record = load_app_file(path)
    validate(record, app_name=os.path.splitext(os.path.basename(path))[0])
    return record


# ---------------------------------------------------------------------------
# Estate check — is the name, subdomain and every published host port free HERE.
# Opt-in (CLI --estate): it reads the host through tools/app-slots.py, so the
# plain parse stays offline and deterministic. For a NEW app: an enabled one
# finds its own name taken.

def estate_violations(record: Dict[str, Any], live: bool = True) -> List[str]:
    """One named reason per slot taken or UNKNOWN (an unchecked slot is refused too)."""
    import json
    import subprocess
    meta = record.get("meta") or {}
    name = str(meta.get("name") or "")
    sub = str((record.get("nginx") or {}).get("subdomain") or name)
    # normpath, lexically: the OS resolves ".." AFTER a symlinked module_utils, which reached the real repo
    # (and the live estate) from a test rig. From a symlinked module_utils the repo is the one it was called in.
    tool = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "tools", "app-slots.py"))
    argv = [sys.executable, tool, "--json", "--name", name, "--subdomain", sub] + (["--live"] if live else [])
    try:
        out = json.loads(subprocess.run(argv, capture_output=True, text=True, timeout=60, check=True).stdout)
    except Exception as exc:  # noqa: BLE001
        return ["estate unknown: tools/app-slots.py could not answer (%s); name, subdomain "
                "and ports are UNCHECKED" % exc]
    v = []
    for kind in ("name", "subdomain"):
        c = out["checks"][kind]
        if c["free"] is False:
            v.append("estate %s-taken: %r is %s; pick another" % (kind, c["value"], c["why"]))
        elif c["free"] is None:
            v.append("estate unknown: %s %r is UNCHECKED (%s)" % (kind, c["value"], c["why"]))
    port_sources = ("manifest", "apps") + (("listening",) if live else ())
    blind = [s for s in port_sources if out["sources"].get(s) != "ok"]
    taken = set(out.get("ports_taken") or [])
    for svc, d in ((record.get("compose") or {}).get("services") or {}).items():
        for p in (d or {}).get("ports") or []:
            host = p.get("published") if isinstance(p, dict) else str(p).split("/", 1)[0].rpartition(":")[0].rpartition(":")[2]
            try:
                host = int(host)
            except (TypeError, ValueError):
                continue
            if host in taken:
                v.append("estate port-taken: services.%s host port %d is in use here; "
                         "`tools/app-slots.py --free-port` names a free one" % (svc, host))
            elif blind:
                v.append("estate unknown: services.%s host port %d is UNCHECKED (%s)"
                         % (svc, host, "; ".join("%s %s" % (s, out["sources"].get(s)) for s in blind)))
    return v


# ---------------------------------------------------------------------------
# Internal helpers

_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")


def _is_valid_app_name(name: Any) -> bool:
    return isinstance(name, str) and bool(_NAME_RE.match(name))


def _split_registry(image: str) -> str:
    """Return the registry host portion of an image reference.

    Docker reference grammar: a registry host is the first ``/``-separated
    component IF and only if it contains ``.``, ``:``, or is ``localhost``.
    Otherwise the first component is part of the path and the registry is
    implicit ``docker.io``.

      ``nginx:1.27``               -> docker.io  (no slash)
      ``library/nginx:1.27``       -> docker.io  (head has no . or :)
      ``ghcr.io/foo/bar:1``        -> ghcr.io
      ``localhost:5000/foo:1``     -> localhost:5000
    """
    if "/" not in image:
        return "docker.io"
    head = image.split("/", 1)[0]
    if "." in head or ":" in head or head == "localhost":
        return head
    return "docker.io"


def _random_password(n: int) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


# ---------------------------------------------------------------------------
# CLI smoke test:  python -m module_utils.nos_app_parser [--estate] apps/<name>.yml

if __name__ == "__main__":  # pragma: no cover
    import json
    import sys

    args = sys.argv[1:]
    estate = "--estate" in args
    args = [a for a in args if a != "--estate"]
    if len(args) != 1:
        sys.stderr.write("usage: nos_app_parser.py [--estate] <path-to-app.yml>\n")
        sys.exit(2)

    try:
        rec = parse_app_file(args[0])
        if estate:
            taken = estate_violations(rec)
            if taken:
                raise AppParseError(rec["meta"]["name"], taken)
    except AppParseError as exc:
        sys.stderr.write("FAIL: %s\n" % exc)
        sys.exit(1)
    except Exception as exc:
        sys.stderr.write("ERROR: %s\n" % exc)
        sys.exit(2)

    name = rec["meta"]["name"]
    print("OK: %s" % name)
    print("  TLS required:   %s" % gate_tls_required(rec))
    print("  SSO required:   %s" % gate_sso_required(rec))
    eu_ok, eu_offenders = gate_eu_residency(rec)
    print("  EU residency:   %s" % ("OK" if eu_ok else "VIOLATIONS"))
    for o in eu_offenders:
        print("    - %s" % o)
    print(json.dumps(rec.get("gdpr") or {}, indent=2, sort_keys=True))

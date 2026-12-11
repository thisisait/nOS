"""Box Management API for nOS."""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Header
from fastapi.responses import JSONResponse, Response

import otel
import rootca

app = FastAPI(title="nOS Bone API", version="0.2.0")

# One OTel span per request (2026-08-31). Bone is the estate's HTTP bridge —
# the loop, the weakness readers and every agent go through it — and it emitted
# no traces at all, so Tempo held nothing but AgentKit sessions. See otel.py for
# why this is 100 hand-written lines instead of the instrumentation package.
otel.install(app)

# Track B (2026-04-26): operational endpoints now require Authentik-issued
# JWTs with capability scopes. The legacy BONE_SECRET / X-API-Key channel is
# retired (decision O4) — and as of 2026-08-18 NOTHING in Bone reads
# BONE_SECRET from env (the earlier claim that assert_configured and events.py
# read it was measured false: auth.py verifies Authentik JWTs, and events.py:24
# reads WING_EVENTS_HMAC_SECRET). The Ansible var `bone_secret` survives only
# as the playbook-side default for wing_events_hmac_secret — a different thing.
SERVICE_REGISTRY_PATH = os.getenv(
    "SERVICE_REGISTRY_PATH",
    os.path.expanduser("~/projects/default/service-registry.json"),
)
PLAYBOOK_DIR = os.getenv("PLAYBOOK_DIR", os.path.expanduser("~/nOS"))
VERSION_FILE = os.path.join(PLAYBOOK_DIR, "VERSION")
BOOT_TIME = time.time()

# Held for Bone's lifetime: keeps wing.db's WAL sidecars on disk so `mode=ro`
# readers (Grafana datasource, tools/) never hit CANTOPEN. See clients/wing.py.
try:
    from clients import wing as _wing_anchor_mod
    WING_WAL_ANCHOR = _wing_anchor_mod.anchor_wal()
except Exception:  # noqa: BLE001 — no wing.db yet must not stop Bone serving
    WING_WAL_ANCHOR = None

#: The git ref this Bone was DEPLOYED from, stamped by pazny.bone at converge
#: into Bone's OWN runtime dir — read relative to this file, NOT from
#: PLAYBOOK_DIR, so it is the deploy-time provenance and does not drift when the
#: checkout moves. That distinction is the whole point: `repo != running system`
#: cannot be asked of an organ whose health omits what it is running
#: (roadmap organ-health-carries-a-version). "unknown" until the next converge
#: stamps it — honest, never a guess.
DEPLOYED_REF_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "DEPLOYED_REF")


def _deployed_ref() -> str:
    try:
        with open(DEPLOYED_REF_FILE, encoding="utf-8") as fh:
            return fh.read().strip() or "unknown"
    except OSError:
        return "unknown"


#: Read once: the ref this PROCESS loaded, so a stamp written before a restart that never came
#: reports the old ref (e2e ship rule, row deployed-ref-ship-rule), never the new one.
BOOT_REF = _deployed_ref()


# -- Auth --------------------------------------------------------------------
# JWT-based scope checks. The dependency factory `require_scope(...)` lives
# in auth.py; importing it here gives every route a one-liner gate.

try:  # noqa: SIM105
    from auth import require_scope, assert_configured as _assert_auth_configured
    _assert_auth_configured()
    _AUTH_READY = True
except Exception as _auth_err:  # noqa: BLE001
    # Boot-time auth failures are loud — Bone refuses to serve operational
    # routes if its JWT auth isn't wired up. We still expose /api/health so
    # docker compose's healthcheck can report the underlying issue via a
    # response body, instead of just hanging the container in a restart loop.
    _AUTH_READY = False
    _AUTH_INIT_ERROR = str(_auth_err)

    def require_scope(*scopes: str):  # type: ignore[no-redef]
        async def _dep():
            raise HTTPException(
                status_code=503,
                detail=f"Bone JWT auth not initialized: {_AUTH_INIT_ERROR}",
            )
        return _dep


# -- Helpers -----------------------------------------------------------------


def _read_registry() -> list[dict]:
    path = Path(SERVICE_REGISTRY_PATH)
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("services", [])


async def _check_health(client: httpx.AsyncClient, svc: dict) -> dict:
    """Per-service liveness probe with two-stage fallback.

    Anatomy P1 (2026-05-05). Pre-fix: hardcoded `<url>/api/health` →
    16 of 36 services false-negatived because they don't expose that
    path (Nextcloud answers `/status.php`, Authentik `/-/health/live/`,
    Gitea `/`, Bluesky PDS `/xrpc/_health`, etc.). Aggregate reported
    20/16 healthy/unhealthy on a healthy box.

    Two-stage probe:
      1. <url>/api/health with 4s timeout — services that DO expose it
         (Bone, Wing) answer fast.
      2. On 4xx (path missing) or any exception, fall back to <url>/ (root)
         with 3s timeout. Treat any status < 500 as healthy: a 200/302
         on root means the service is responding to HTTP.

    A 5xx response or transport-level exception on BOTH stages → unhealthy.
    A future per-service `health_path` field in service-registry.json
    can short-circuit stage 1; deferred until A8 conductor needs the
    distinction (this commit is enough for the operator-readable view).
    """
    url = svc.get("url", "")
    if not url:
        return {**svc, "healthy": None, "error": "no url"}
    base = url.rstrip("/")

    # Stage 1: try /api/health
    try:
        resp = await client.get(base + "/api/health", timeout=4, follow_redirects=True)
        if resp.status_code < 400:
            return {**svc, "healthy": True, "probe": "/api/health"}
    except Exception:  # noqa: BLE001
        pass  # fall through to stage 2

    # Stage 2: try root URL — accept anything < 500 as "service answers HTTP"
    try:
        resp = await client.get(base + "/", timeout=3, follow_redirects=True)
        return {
            **svc,
            "healthy": resp.status_code < 500,
            "probe": "/",
            "status": resp.status_code,
        }
    except Exception as exc:  # noqa: BLE001
        return {**svc, "healthy": False, "error": str(exc), "probe": "/"}


# -- Endpoints ---------------------------------------------------------------


@app.get("/api/health")
async def health():
    """Liveness probe — "is Bone itself responding?".

    Anatomy P0.15 (2026-05-04): split from the previous aggregate. The old
    /api/health did a fan-out HTTPS GET to every registered service's own
    /api/health with a 5s per-service timeout, then asyncio.gather'd the
    lot — wall clock = the slowest peer. With ~37 services in the registry
    and several Tier-2 apps replying in 4-5s, /api/health routinely blew
    past the smoke probe's 5s timeout → DEAD. That's a readiness check
    masquerading as liveness (k8s anti-pattern).

    The cheap O(1) liveness moved here. The aggregate moved to
    /api/health/aggregate below. tools/nos-smoke.py + docker healthchecks
    + launchd checks all want the cheap one — they want to know that Bone
    itself answers HTTP, not that 37 downstream services are reachable.
    Wing /timeline + future conductor self-tests use the aggregate.
    """
    return {
        "status": "ok",
        "uptime": round(time.time() - BOOT_TIME),
        "auth_ready": _AUTH_READY,
        # Provenance: the semver of the code, and the git ref it was deployed
        # from. estate-status reads git_ref and compares it to the checkout's
        # HEAD — the answer to `repo != running system` for this organ.
        "version": app.version,
        "git_ref": BOOT_REF,
    }


@app.get("/nos-root-ca.crt")
async def root_ca():
    """The estate's PUBLIC mkcert root CA (ruling 2026-11-11), so a LAN device fetches it in one
    step and checks the sha256 the converge printed. Unauthenticated: it is a public certificate.
    Fail closed: exactly one certificate and no key in the file, else 404."""
    path = os.environ.get("NOS_ROOT_CA_PATH", "")
    try:
        pem = Path(path).read_bytes() if path else b""
    except OSError:
        pem = b""
    if pem.count(b"-----BEGIN CERTIFICATE-----") != 1 or b"PRIVATE KEY" in pem:
        raise HTTPException(status_code=404, detail="no root CA on this host")
    return Response(pem, media_type="application/x-x509-ca-cert",
                    headers={"Content-Disposition": 'attachment; filename="nos-root-ca.crt"'})


_ROOT_CA_CACHE: dict = {}
# One computation at a time: a cold cache must not fan N callers into N edge fetches (review 11-13).
_ROOT_CA_LOCK = asyncio.Lock()


def _ca_details(pem: str) -> dict:
    """subject + notAfter of the trusted CA; {} when cryptography (PyJWT[crypto]) cannot read it."""
    try:
        from cryptography import x509
        cert = x509.load_pem_x509_certificate(pem.encode("ascii"))
        return {"subject": cert.subject.rfc4514_string()[:300],
                "not_after": cert.not_valid_after_utc.isoformat()}
    except Exception:  # noqa: BLE001 - details are optional, the digest is the answer
        return {}


@app.get("/api/v1/estate/root-ca")
async def estate_root_ca():
    """The trusted root CA's digest beside what the edge serves (row
    nos-root-ca-fingerprint-second-channel). Trusted = the mkcert rootCA.pem the host signs with
    (NOS_MKCERT_ROOT_CA, fixed at converge), never the serving path; served = the edge's own answer
    at http://<tenant>/nos-root-ca.crt. One rule: rootca.verdict (estate-status uses it too).
    Never the PEM, the key or a path. PUBLIC (ruled 2026-11-13): public facts; no Traefik router
    names it (bone is in traefik_skip_ids); the 60 s cache bounds the served-side fetch."""
    hit = _ROOT_CA_CACHE.get("v")
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    async with _ROOT_CA_LOCK:
        hit = _ROOT_CA_CACHE.get("v")      # a waiter finds the answer the first caller stored
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        out = await _estate_root_ca()
        _ROOT_CA_CACHE["v"] = (time.time(), out)
        return out


async def _estate_root_ca() -> dict:
    path = os.environ.get("NOS_MKCERT_ROOT_CA", "")
    try:
        trusted = Path(path).read_text(encoding="ascii") if path else ""
    except (OSError, ValueError):
        trusted = ""
    want = rootca.fingerprint(trusted)
    if want is None:
        out: dict = {"trusted": {"unknown": "no readable mkcert rootCA.pem on this host (a public TLD has none)"},
                     "served": {"unknown": "not compared"}, "agree": False}
    else:
        tld = os.environ.get("INSTANCE_TLD", "")
        try:
            async with httpx.AsyncClient(timeout=4) as client:
                async with client.stream("GET", f"http://{tld}/nos-root-ca.crt") as r:
                    body = b""
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > 20000:
                            break
                    status = r.status_code
            if status != 200:
                served = {"unknown": f"the edge answered {status}"}
                v = None
            else:
                v = rootca.verdict(trusted, body[:20000].decode("ascii", "replace"))
                served = {"sha256": v["served"]} if v["served"] else {"unknown": v["why"]}
        except httpx.HTTPError as exc:
            served, v = {"unknown": f"the edge did not answer ({type(exc).__name__})"}, None
        out = {"trusted": {"sha256": want, **_ca_details(trusted)}, "served": served,
               "agree": bool(v and v["agree"])}
    return out


@app.get("/api/health/aggregate")
async def health_aggregate(_=Depends(require_scope("nos:state:read"))):
    """Aggregated health — fan-out to every registered service.

    Pre-P0.15 this was /api/health. Kept fully compatible (same response
    shape) under the new path for callers that actually want the cluster
    view: Wing /timeline, conductor readiness gates, manual operator
    sanity checks. NOT for smoke probes / healthchecks — see /api/health.
    """
    services = _read_registry()
    if not services:
        return {"status": "ok", "services": [], "healthy": 0, "unhealthy": 0}

    async with httpx.AsyncClient(verify=False) as client:  # noqa: S501
        results = await asyncio.gather(
            *[_check_health(client, s) for s in services]
        )

    healthy = sum(1 for r in results if r.get("healthy") is True)
    unhealthy = sum(1 for r in results if r.get("healthy") is False)
    return {
        "status": "ok" if unhealthy == 0 else "degraded",
        "services": results,
        "healthy": healthy,
        "unhealthy": unhealthy,
    }


@app.get("/api/services")
async def services(_=Depends(require_scope("nos:state:read"))):
    """Return service-registry.json content. Scope-gated (REM-110): the registry
    exposes every internal hostname/port/version — unauthenticated recon fuel."""
    path = Path(SERVICE_REGISTRY_PATH)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="service-registry.json not found")
    return json.loads(path.read_text(encoding="utf-8"))


@app.get("/api/status")
async def status(_=Depends(require_scope("nos:state:read"))):
    """Box identity and basic status. Scope-gated (REM-110) — leaks the nOS
    version + hostname. The O(1) /api/health liveness probe stays ungated."""
    version = "unknown"
    version_path = Path(VERSION_FILE)
    if version_path.is_file():
        version = version_path.read_text(encoding="utf-8").strip()

    services = _read_registry()
    uptime_seconds = time.time() - BOOT_TIME

    return {
        "instance_name": "nOS",
        "version": version,
        "uptime": round(uptime_seconds),
        "hostname": socket.gethostname(),
        "services_count": len(services),
    }


@app.post("/api/run-tag")
async def run_tag(
    tag: str,
    _=Depends(require_scope("nos:run-tag")),
):
    """Trigger ansible-playbook with a specific tag (requires API key)."""
    # Strict allow-list: must start with a letter, then alphanumeric + `_-,`.
    # Rejects values that would parse as ansible-playbook flags (e.g. starting
    # with `-`). subprocess.Popen is invoked with a list-form `cmd` and
    # shell=False so even loose validation can't reach a shell, but we keep
    # the validator strict so CodeQL's command-injection check is satisfied
    # without having to mark the alert as "won't fix".
    if not tag or not re.match(r"^[A-Za-z][A-Za-z0-9_,-]{0,99}$", tag):
        raise HTTPException(status_code=400, detail="Invalid tag format")

    cmd = [
        "ansible-playbook", "main.yml",
        "--tags", tag,
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=PLAYBOOK_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        stdout, _ = proc.communicate(timeout=600)
        return {
            "tag": tag,
            "returncode": proc.returncode,
            "output": stdout[-4000:] if len(stdout) > 4000 else stdout,
        }
    except subprocess.TimeoutExpired:
        proc.kill()
        raise HTTPException(status_code=504, detail="Playbook execution timed out")
    except FileNotFoundError:
        raise HTTPException(
            status_code=500, detail="ansible-playbook not found in PATH"
        )


# ============================================================================
# State & Migration Framework (agent 7) ------------------------------------
# Additive routes. Helper logic lives in state.py / migrations.py /
# upgrades.py / coexistence.py / events.py — all sibling modules in
# ~/bone/. Do not restructure the original routes above.
# ============================================================================

# Deferred imports so existing deployments without the new sibling modules
# or PyYAML continue booting. The new endpoints will 500 until files land.
try:  # noqa: SIM105
    import state as _nos_state  # type: ignore
    import migrations as _nos_migrations  # type: ignore
    import upgrades as _nos_upgrades  # type: ignore
    import patches as _nos_patches  # type: ignore
    import coexistence as _nos_coexistence  # type: ignore
    import events as _nos_events  # type: ignore
    import notifications as _nos_notifications  # type: ignore
    _FRAMEWORK_READY = True
except Exception as _framework_err:  # noqa: BLE001
    _FRAMEWORK_READY = False
    _FRAMEWORK_IMPORT_ERROR = str(_framework_err)

if _FRAMEWORK_READY:
    @app.middleware("http")
    async def _forwarded_actor(request, call_next):  # noqa: ANN001
        """X-Nos-Actor: the person Wing decided for (user:<uid>), read by invoke_playbook."""
        actor = request.headers.get("x-nos-actor")
        if actor is not None and not _nos_migrations.ACTOR_RE.match(actor):
            return JSONResponse({"detail": "invalid X-Nos-Actor"}, status_code=400)
        token = _nos_migrations.ACTOR.set(actor)
        try:
            return await call_next(request)
        finally:
            _nos_migrations.ACTOR.reset(token)


# ---- VFS (nOS face file backend) — isolated deferred import ----------------
# Independent of the state framework: the file browser for nOS face reaches the
# class-3 per-user tree via /api/v1/vfs/* (static-bearer auth, realpath-contained).
try:  # noqa: SIM105
    import vfs as _nos_vfs  # type: ignore

    app.include_router(_nos_vfs.router)
    _VFS_READY = True
except Exception as _vfs_err:  # noqa: BLE001
    _VFS_READY = False
    _VFS_IMPORT_ERROR = str(_vfs_err)


# ---- User-state (nOS face per-user KV store) — isolated deferred import ----
# The organ for smaller structured data: personalization, app config, sticky
# notes, desktop layout — one embedded DB per user at users/<uid>/.face/state.db.
try:  # noqa: SIM105
    import userstate as _nos_userstate  # type: ignore

    app.include_router(_nos_userstate.router)
    _USERSTATE_READY = True
except Exception as _userstate_err:  # noqa: BLE001
    _USERSTATE_READY = False
    _USERSTATE_IMPORT_ERROR = str(_userstate_err)


# ---- Delegation tokens (identity plan B2) — isolated deferred import ---------
# A door's client_credentials JWT buys a <= 300 s Ed25519 token naming one person, one
# audience and the door (contracts/delegation.yml); nothing consumes it yet.
try:  # noqa: SIM105
    import delegation as _nos_delegation  # type: ignore

    app.include_router(_nos_delegation.router)
except Exception as _delegation_err:  # noqa: BLE001
    _DELEGATION_IMPORT_ERROR = str(_delegation_err)


# ---- Agentic loop: the weakness reader — isolated deferred import ----------
# ssot/doctrine/loop-contract.md build step 3. READ-ONLY: it reads
# sources that already exist (the git working tree, the security remediation
# queue, scan freshness, the hidden-fees ledger, the corpus-diff ledger) and
# returns them ranked. It writes nothing, judges nothing, and accepts no input
# that can influence a weakness's severity — only filters.
#
# Auth is loopauth.py's third channel (loopback + static bearer), NOT JWT: the
# loop must answer at 03:00 during a blank and on a host where Authentik is
# down, which is the same bootstrap argument that keeps /api/v1/events on HMAC.
try:  # noqa: SIM105
    import weaknesses as _nos_weaknesses  # type: ignore

    app.include_router(_nos_weaknesses.router)
    _LOOP_READER_READY = True
except Exception as _loop_err:  # noqa: BLE001
    _LOOP_READER_READY = False
    _LOOP_READER_IMPORT_ERROR = str(_loop_err)

# ---- Agentic loop: judge / ledger / budget — separate import on purpose ----
# The weakness READER above is a pure projection over files and stays available
# even if the judge side cannot load. These routes can run subprocesses and
# write the ledger, so they carry more ways to fail at import (sqlite, the judge
# registry, the budget rules) and must not take the reader down with them.
try:  # noqa: SIM105
    import looproutes as _nos_looproutes  # type: ignore

    app.include_router(_nos_looproutes.router)

    # THE BOOT SWEEP. `sweep_crashed()` is documented in two places as the thing
    # that reconciles a run whose reader never returned — and it had no caller
    # anywhere in the repo, so a run killed mid-subprocess stayed 'running'
    # forever and nothing ever aggregated it to INDETERMINATE. A promise made in
    # a docstring is not a mechanism; this is the line that makes it one.
    #
    # Swallowed deliberately: a sweep that cannot run must not stop Bone from
    # serving. It is logged as a degraded start, never as a clean one.
    try:
        import ledger as _nos_ledger  # type: ignore

        _sweep_led = _nos_ledger.open_ledger("evaluator")
        try:
            _LOOP_SWEPT_AT_BOOT = _sweep_led.sweep_crashed()
        finally:
            _sweep_led.close()
    except Exception as _sweep_err:  # noqa: BLE001
        _LOOP_SWEPT_AT_BOOT = -1
        _LOOP_SWEEP_ERROR = str(_sweep_err)

    _LOOP_ENGINE_READY = True
except Exception as _loop_engine_err:  # noqa: BLE001
    _LOOP_ENGINE_READY = False
    _LOOP_ENGINE_IMPORT_ERROR = str(_loop_engine_err)


def _require_framework() -> None:
    if not _FRAMEWORK_READY:
        raise HTTPException(
            status_code=503,
            detail=f"State framework modules not loaded: {_FRAMEWORK_IMPORT_ERROR}",
        )


def _status_from_payload(payload: dict, default: int = 200) -> int:
    if isinstance(payload, dict) and isinstance(payload.get("status"), int):
        return payload["status"]
    if isinstance(payload, dict) and payload.get("error"):
        return 400
    return default


# ---- /api/state ------------------------------------------------------------


@app.get("/api/state")
async def state_root(_=Depends(require_scope("nos:state:read"))):
    _require_framework()
    return _nos_state.read_state()


@app.post("/api/state")
async def state_push(
    body: dict | None = None,
    _=Depends(require_scope("nos:state:write")),
):
    """Accept a state snapshot from pazny.state_manager (end-of-run report).

    JWT scope `nos:state:write` is required (Track B, 2026-04-26). The
    snapshot is already on disk in ~/.nos/state.yml that the role wrote
    first, so this endpoint is mostly a "telemetry trigger" + "remote
    operator can poke a state push without ssh" affordance.
    """
    _require_framework()
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=400, detail="body must be a JSON object")
    try:
        return _nos_state.write_state(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"state write failed: {exc}")


@app.get("/api/state/services")
async def state_services(_=Depends(require_scope("nos:state:read"))):
    _require_framework()
    return _nos_state.get_services()


@app.get("/api/state/services/{service_id}")
async def state_service(service_id: str, _=Depends(require_scope("nos:state:read"))):
    _require_framework()
    svc = _nos_state.get_service(service_id)
    if svc is None:
        raise HTTPException(status_code=404, detail="service not in state")
    return svc


# ---- /api/migrations -------------------------------------------------------


@app.get("/api/migrations")
async def migrations_list(_=Depends(require_scope("nos:migrations:read"))):
    _require_framework()
    return _nos_migrations.split_pending_applied()


@app.get("/api/migrations/{migration_id}")
async def migrations_get(migration_id: str, _=Depends(require_scope("nos:migrations:read"))):
    _require_framework()
    rec = _nos_migrations.get_by_id(migration_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="migration not found")
    return rec


@app.post("/api/migrations/{migration_id}/preview")
async def migrations_preview(migration_id: str, _=Depends(require_scope("nos:migrations:read"))):
    _require_framework()
    payload = _nos_migrations.preview(migration_id)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "preview failed"))
    return payload


@app.post("/api/migrations/{migration_id}/apply")
async def migrations_apply(
    migration_id: str,
    body: dict | None = None,
    _=Depends(require_scope("nos:migrations:apply")),
):
    _require_framework()
    dry_run = bool((body or {}).get("dry_run"))
    payload = _nos_migrations.apply(migration_id, dry_run=dry_run)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "apply failed"))
    return payload


@app.post("/api/migrations/{migration_id}/rollback")
async def migrations_rollback(migration_id: str, _=Depends(require_scope("nos:migrations:apply"))):
    _require_framework()
    payload = _nos_migrations.rollback(migration_id)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "rollback failed"))
    return payload


# ---- /api/upgrades ---------------------------------------------------------


@app.get("/api/upgrades")
async def upgrades_matrix(_=Depends(require_scope("nos:upgrades:read"))):
    _require_framework()
    return _nos_upgrades.matrix()


@app.get("/api/upgrades/{service}")
async def upgrades_service(service: str, _=Depends(require_scope("nos:upgrades:read"))):
    _require_framework()
    data = _nos_upgrades.for_service(service)
    if data is None:
        raise HTTPException(status_code=404, detail="service recipes not found")
    return data


@app.get("/api/upgrades/{service}/{recipe_id}")
async def upgrades_recipe(service: str, recipe_id: str, _=Depends(require_scope("nos:upgrades:read"))):
    _require_framework()
    rec = _nos_upgrades.get_recipe(service, recipe_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="recipe not found")
    return rec


@app.post("/api/upgrades/{service}/{recipe_id}/plan")
async def upgrades_plan(service: str, recipe_id: str, _=Depends(require_scope("nos:upgrades:read"))):
    _require_framework()
    payload = _nos_upgrades.plan(service, recipe_id)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "plan failed"))
    return payload


@app.post("/api/upgrades/{service}/{recipe_id}/apply")
async def upgrades_apply(service: str, recipe_id: str, _=Depends(require_scope("nos:upgrades:apply"))):
    _require_framework()
    payload = _nos_upgrades.apply(service, recipe_id)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "apply failed"))
    return payload


@app.post("/api/upgrades/{service}/{recipe_id}/apply-detached")
async def upgrades_apply_detached(service: str, recipe_id: str, _=Depends(require_scope("nos:upgrades:apply"))):
    """Launch the upgrade detached (run_mode=detached, or the session_risk recipe
    apply() refused with 409). Survives the operator's session dying."""
    _require_framework()
    payload = _nos_upgrades.apply_detached(service, recipe_id)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "detached apply failed"))
    return payload


# ---- /api/patches ---------------------------------------------------------


@app.get("/api/patches")
async def patches_list(_=Depends(require_scope("nos:patches:read"))):
    _require_framework()
    return _nos_patches.list_all()


@app.get("/api/patches/{patch_id}")
async def patches_get(patch_id: str, _=Depends(require_scope("nos:patches:read"))):
    _require_framework()
    rec = _nos_patches.get_by_id(patch_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="patch not found")
    return rec


@app.post("/api/patches/{patch_id}/plan")
async def patches_plan(patch_id: str, _=Depends(require_scope("nos:patches:read"))):
    _require_framework()
    payload = _nos_patches.plan(patch_id)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "plan failed"))
    return payload


@app.post("/api/patches/{patch_id}/apply")
async def patches_apply(patch_id: str, _=Depends(require_scope("nos:patches:apply"))):
    _require_framework()
    payload = _nos_patches.apply(patch_id)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "apply failed"))
    return payload


# ---- /api/coexistence -----------------------------------------------------


@app.get("/api/coexistence")
async def coexistence_list(_=Depends(require_scope("nos:coexistence:read"))):
    _require_framework()
    return _nos_coexistence.list_tracks()


@app.post("/api/coexistence/{service}/provision")
async def coexistence_provision(
    service: str,
    body: dict,
    _=Depends(require_scope("nos:coexistence:write")),
):
    _require_framework()
    payload = _nos_coexistence.provision(service, body or {})
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "provision failed"))
    return payload


@app.post("/api/coexistence/{service}/cutover")
async def coexistence_cutover(
    service: str,
    body: dict,
    _=Depends(require_scope("nos:coexistence:write")),
):
    _require_framework()
    target_tag = str((body or {}).get("target_tag", ""))
    if not target_tag:
        raise HTTPException(status_code=400, detail="target_tag is required")
    payload = _nos_coexistence.cutover(service, target_tag)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "cutover failed"))
    return payload


@app.post("/api/coexistence/{service}/cleanup/{tag}")
async def coexistence_cleanup(
    service: str,
    tag: str,
    body: dict | None = None,
    _=Depends(require_scope("nos:coexistence:write")),
):
    _require_framework()
    force = bool((body or {}).get("force"))
    payload = _nos_coexistence.cleanup(service, tag, force=force)
    status = _status_from_payload(payload)
    if status >= 400:
        raise HTTPException(status_code=status, detail=payload.get("error", "cleanup failed"))
    return payload


@app.post("/api/coexistence/{service}/promote/{tag}")
async def coexistence_promote(
    service: str,
    tag: str,
    body: dict | None = None,
    _=Depends(require_scope("nos:coexistence:write")),
):
    """Toggle-as-primary — the reversible operator cutover. dry_run defaults
    TRUE (mutating verb): the first call plans, dry_run=false commits."""
    _require_framework()
    payload = body or {}
    dry_run = bool(payload.get("dry_run", True))
    force = bool(payload.get("force"))
    ttl_seconds = payload.get("ttl_seconds")
    if ttl_seconds is not None:
        if not isinstance(ttl_seconds, int) or ttl_seconds < 0:
            raise HTTPException(status_code=400, detail="ttl_seconds must be a non-negative int")
    result = _nos_coexistence.promote(
        service, tag, dry_run=dry_run, ttl_seconds=ttl_seconds, force=force)
    status = _status_from_payload(result)
    if status >= 400:
        raise HTTPException(status_code=status, detail=result.get("error", "promote failed"))
    return result


@app.post("/api/coexistence/{service}/deactivate/{tag}")
async def coexistence_deactivate(
    service: str,
    tag: str,
    body: dict | None = None,
    _=Depends(require_scope("nos:coexistence:write")),
):
    """Deactivate a non-primary track (docker compose stop, data kept).
    dry_run defaults TRUE (mutating verb)."""
    _require_framework()
    payload = body or {}
    dry_run = bool(payload.get("dry_run", True))
    force = bool(payload.get("force"))
    result = _nos_coexistence.deactivate(service, tag, dry_run=dry_run, force=force)
    status = _status_from_payload(result)
    if status >= 400:
        raise HTTPException(status_code=status, detail=result.get("error", "deactivate failed"))
    return result


@app.post("/api/coexistence/{service}/copy-data/{tag}")
async def coexistence_copy_data(
    service: str,
    tag: str,
    body: dict | None = None,
    _=Depends(require_scope("nos:coexistence:write")),
):
    """Manual, re-runnable "Copy data" into a secondary track (A4 / Q3): run the
    track's recorded migration data move into the secondary's empty cluster,
    idempotently, then stamp data_copied_at. NO pointer flip. dry_run defaults
    TRUE (mutating verb): the first call plans, dry_run=false commits."""
    _require_framework()
    payload = body or {}
    dry_run = bool(payload.get("dry_run", True))
    result = _nos_coexistence.copy_data(service, tag, dry_run=dry_run)
    status = _status_from_payload(result)
    if status >= 400:
        raise HTTPException(status_code=status, detail=result.get("error", "copy_data failed"))
    return result


# ---- /api/events + /api/v1/events (aliased) -------------------------------
# Plugin's documented URL is /api/v1/events but main.py historically used the
# unversioned form. Keep both registered so existing tests + the callback
# plugin both work without a config flag.


@app.post("/api/events")
@app.post("/api/v1/events")
async def events_ingest(
    x_wing_timestamp: str = Header(default=""),
    x_wing_signature: str = Header(default=""),
    body: dict | None = None,
):
    """HMAC-authenticated (not API-key) event ingestion from the callback
    plugin. Writes directly to Wing's events.db.
    """
    _require_framework()
    # Rebuild raw body from the parsed dict — FastAPI doesn't give us the raw
    # bytes by default without a Request dep. Use a canonical JSON encoding
    # so the callback plugin can reproduce the signature on its side.
    raw = json.dumps(body or {}, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ok, err = _nos_events.verify_hmac(
        x_wing_timestamp, x_wing_signature, raw
    )
    if not ok:
        raise HTTPException(status_code=401, detail=f"HMAC check failed: {err}")

    # The callback plugin sends batches as {"events": [event, event, ...]}.
    # Iterate, validate each, insert each. Single-event payloads are also
    # accepted for backwards compat with hand-curl tests.
    payload = body or {}
    if "events" in payload and isinstance(payload["events"], list):
        events = payload["events"]
    else:
        events = [payload]

    accepted_ids: list[int] = []
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict):
            raise HTTPException(status_code=400,
                                detail=f"events[{idx}]: not a JSON object")
        verr = _nos_events.validate_payload(ev)
        if verr is not None:
            raise HTTPException(status_code=400,
                                detail=f"events[{idx}]: {verr}")
        try:
            accepted_ids.append(_nos_events.insert_event(ev))
        except _nos_events.WingDBNotReady as exc:
            # Transient — Wing hasn't been initialised yet (e.g. early in a
            # blank reset where Bone deploys before pazny.wing). 503 so the
            # callback plugin retries from its fallback queue on next run.
            raise HTTPException(status_code=503, detail=str(exc))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500,
                                detail=f"events[{idx}] insert failed: {exc}")
    return {"accepted": True, "count": len(accepted_ids), "ids": accepted_ids}


@app.get("/api/events")
async def events_list(
    run_id: str | None = None,
    type: str | None = None,
    since: str | None = None,
    migration_id: str | None = None,
    upgrade_id: str | None = None,
    limit: int = 100,
    _=Depends(require_scope("nos:state:read")),
):
    """Paginated event query. Wing also serves its own /api/v1/events
    directly from SQLite — this route is a Bone-side convenience for CLI
    users.

    Anatomy P0.1b (2026-05-04): direct sqlite3 access moved to
    ``clients.wing.query_events``. CI lint enforces no
    ``sqlite3.connect.*wing\\.db`` outside that module.
    """
    _require_framework()
    from clients import wing as _wing
    rows = _wing.query_events(
        run_id=run_id,
        type=type,
        since=since,
        migration_id=migration_id,
        upgrade_id=upgrade_id,
        limit=limit,
    )
    return {"items": rows, "count": len(rows)}


# ---- /api/v1/notifications (Anatomy A9, 2026-05-16) -----------------------
# Operator-attention fanout. Plugins + agents POST a notification with
# severity + title + channel routing; Wing inserts into wing.db.notifications.
# Reads happen Wing-side (NotificationRepository); this endpoint exists so
# external emitters (Pulse-fired scripts, AgentKit runner, manual curl) have
# a single HMAC-authenticated write seam — matches /api/v1/events shape.


@app.post("/api/v1/notifications")
async def notifications_ingest(
    x_wing_timestamp: str = Header(default=""),
    x_wing_signature: str = Header(default=""),
    body: dict | None = None,
):
    """HMAC-authenticated notification ingestion. Writes wing.db.notifications.

    Body shape:
      severity: critical|high|medium|low|info   (required)
      title:    str                              (required, ≤500 chars)
      body:     str                              (optional, markdown)
      channels: [wing-inbox|ntfy|mail]           (optional, default [wing-inbox])
      target_actor_id: str                       (optional, default "operator")
      actor_id, actor_action_id:                 (optional, A10 audit lineage)
      origin_plugin, origin_agent:               (optional, attribution hints)
      source_event_id: int                       (optional, soft FK events.id)
      metadata: object                           (optional, per-channel hints)

    Batches accepted as {"notifications": [...]}; single-object payloads
    also accepted for hand-curl tests.
    """
    _require_framework()
    raw = json.dumps(body or {}, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ok, err = _nos_notifications.verify_hmac(
        x_wing_timestamp, x_wing_signature, raw
    )
    if not ok:
        raise HTTPException(status_code=401, detail=f"HMAC check failed: {err}")

    payload = body or {}
    if "notifications" in payload and isinstance(payload["notifications"], list):
        items = payload["notifications"]
    else:
        items = [payload]

    accepted: list[dict] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise HTTPException(status_code=400,
                                detail=f"notifications[{idx}]: not a JSON object")
        verr = _nos_notifications.validate_payload(item)
        if verr is not None:
            raise HTTPException(status_code=400,
                                detail=f"notifications[{idx}]: {verr}")
        try:
            row_id, uuid_ = _nos_notifications.insert_notification(item)
            accepted.append({"id": row_id, "uuid": uuid_})
        except _nos_events.WingDBNotReady as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400,
                                detail=f"notifications[{idx}]: {exc}")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500,
                                detail=f"notifications[{idx}] insert failed: {exc}")
    return {"accepted": True, "count": len(accepted), "items": accepted}


@app.get("/api/v1/notifications")
async def notifications_list(
    target_actor_id: str = "operator",
    severity: str | None = None,
    unread_only: bool = False,
    since: str | None = None,
    actor_action_id: str | None = None,
    limit: int = 100,
    _=Depends(require_scope("nos:state:read")),
):
    """Paginated notification query — convenience for CLI users + dispatch
    worker scripts that want to check what's pending without opening
    sqlite3 directly. Wing's /inbox UI reads via the Wing-side
    NotificationRepository, not this route.
    """
    _require_framework()
    from clients import wing as _wing
    rows = _wing.query_notifications(
        target_actor_id=target_actor_id,
        severity=severity,
        unread_only=unread_only,
        since=since,
        actor_action_id=actor_action_id,
        limit=limit,
    )
    return {"items": rows, "count": len(rows)}

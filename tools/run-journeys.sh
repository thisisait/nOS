#!/usr/bin/env bash
# tools/run-journeys.sh — run the e2e journeys against the LIVE estate.
#
# WHY THIS EXISTS. The journeys under `tests/e2e/journeys/` run NOWHERE.
# `.github/workflows/ci.yml` passes `--ignore=tests/e2e` (correctly — a GitHub
# runner has no Wing, no Authentik and no estate), no playbook tag invokes them,
# no Pulse job schedules them, and no tool wrapped them until this one. They
# execute only when a person happens to type the right half-dozen environment
# variables, and `tests/e2e/lib/` reads eight of them across four modules.
#
# MEASURED 2026-08-11, and this is what the gap costs. `ApprovalsPresenter` was
# retired on 2026-08-08; every anatomy gate was updated the same day;
# `test_approval_flow.py` kept walking `/approvals` and nothing said so for
# three days. When it was finally run it reported a 301 that the CSRF helper
# attributed to the POST — the redirect actually came from the GET one step
# earlier — so even the diagnosis pointed at the wrong hop. Separately,
# `test_operator_login.py` had been SKIPPING on every run anyone ever did,
# because `authentik_login` falls back to the `dev.local` tenant and this estate
# is `pazny.eu`. A skip and a rot, both reading as quiet.
#
# WHAT THIS REFUSES TO DO. Report success when a journey skipped for missing
# CONFIGURATION. A journey that skips because Wing is genuinely down is news; a
# journey that skips because nobody exported NOS_HOST is a test that has been
# switched off by accident, and counting it as "0 failed" is how it stays off.
# `--strict` (the default) exits non-zero on any skip whose reason names a
# variable this script is supposed to have provided.
#
# USAGE
#   tools/run-journeys.sh                 # every journey, strict
#   tools/run-journeys.sh -k approval     # a subset (pytest -k passthrough)
#   tools/run-journeys.sh --lenient       # skips do not fail the run
#   tools/run-journeys.sh --show-env      # print what resolved, run nothing
#   nos journeys                          # the same, from the estate clone (after a converge)
#
# The estate answers for itself: every value below is read from
# `~/.nos/secrets.yml` and the resolved config layers, never hard-coded here. A
# second copy of the tenant domain in this file is a third place for it to be
# wrong.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

STRICT=1
SHOW_ENV=0
PYTEST_ARGS=()
for arg in "$@"; do
  case "$arg" in
    --lenient)  STRICT=0 ;;
    --show-env) SHOW_ENV=1 ;;
    *)          PYTEST_ARGS+=("$arg") ;;
  esac
done

# The tools venv the playbook builds (tools/requirements.txt carries pytest): a fresh host's
# python3 has none (the Linux mini, 11-01). NOS_JOURNEY_PY overrides.
# Resolved once, here: the env block below imports yaml, which a bare system python3 lacks too.
PY="${NOS_JOURNEY_PY:-$HOME/.nos/tools-venv/bin/python}"
[ -x "$PY" ] || PY=python3

# ── resolve the estate's own answers ────────────────────────────────────────
# `config.yml` last, because it wins (CLAUDE.md: the LAST layer wins). Reading
# `default.config.yml` alone is the defect `tools/estate-status.py` was written
# to end, and it would silently point these journeys at `dev.local`.
# No single quote in this heredoc: macOS bash 3.2 mangles them inside $( ) (FACE_URL read
# "http://127.0.0.1: '5090')" from 10-06 to 12-03, so every face journey failed on a bad URL).
eval "$("$PY" - <<'PY'
import os, pathlib, re, shlex, sys

repo = pathlib.Path.cwd()
sys.path.insert(0, str(repo / "tools"))
from nos_identity import resolve_flag
home = pathlib.Path.home()


def from_config(key: str, default: str = "") -> str:
    # Every layer, last wins (nos_identity): default.config.yml alone missed keys moved to config.d.
    return (resolve_flag(key) or [("", default)])[-1][1]


secrets = {}
sp = home / ".nos/secrets.yml"
if sp.exists():
    try:
        import yaml
        secrets = yaml.safe_load(sp.read_text(encoding="utf-8")) or {}
    except Exception as exc:                                    # noqa: BLE001
        print("echo " + shlex.quote(f"[journeys] could not read {sp}: {exc}") + " >&2")

tenant = from_config("tenant_domain", "dev.local")
# Every hostname is <svc>[.<host_alias>].<tenant> (_host_alias_seg in the edge layer): a second
# host (the Linux mini, 11-01, host_alias box) answers at auth.box.dev.local, never auth.dev.local.
alias = from_config("host_alias", "").strip(".")
hosts = f"{alias}.{tenant}" if alias else tenant

face_port = from_config("face_port", "5090")
exported = {
    # The tenant, which is what `authentik_login` falls back to `dev.local`
    # without — the reason test_operator_login had never once run here.
    "NOS_HOST": hosts,
    "TENANT_DOMAIN": tenant,
    "WING_API_URL": "http://127.0.0.1:9000",
    "WING_DB": str(home / "wing/app/data/wing.db"),
    "WING_DATA_DIR": str(home / "wing/app/data"),
    "WING_API_TOKEN": secrets.get("wing_api_token"),
    "WING_EDGE_TOKEN": secrets.get("wing_edge_token"),
    "WING_EVENTS_HMAC_SECRET": secrets.get("wing_events_hmac_secret"),
    "BONE_SECRET": secrets.get("bone_secret") or secrets.get("bone_hmac_secret"),
    "AUTHENTIK_API_TOKEN": secrets.get("authentik_bootstrap_token"),
    # face journeys (face-wing contract); absent when face is not installed.
    "FACE_URL": f"http://127.0.0.1:{face_port}",
    "FACE_EDGE_TOKEN": secrets.get("face_edge_token"),
    # `nos halt` break-glass journey (test_halt_break_glass.py).
    "WING_HALT_TOKEN": secrets.get("wing_halt_token"),
}

# The thalamus socket the RUNNING organ serves: launchd keeps ~/.nos/thalamus.sock, the
# systemd unit a shared /run/nos one (THALAMUS_SOCKET). Read it, never assume it.
sys.path.insert(0, str(repo / "tools"))
try:
    import nos_host
    sock = (nos_host.service_env("eu.thisisait.nos.thalamus") or {}).get("THALAMUS_SOCKET")
except Exception:                                               # noqa: BLE001
    sock = None
if sock and not os.environ.get("THALAMUS_SOCK"):
    print(f"export THALAMUS_SOCK={shlex.quote(sock)}")

# The run header of the record: when the estate last converged, and whether the face is on.
converged = ""
try:
    import yaml
    st = yaml.safe_load((home / ".nos/state.yml").read_text(encoding="utf-8")) or {}
    converged = str((st.get("last_run") or {}).get("at") or "")
except Exception:                                               # noqa: BLE001
    pass
print("export _CONVERGED_AT=" + shlex.quote(converged))
face_on = str(from_config("install_face", "false")).lower() in ("true", "yes", "1")
print("export _FACE_ON=" + ("1" if face_on else "0"))

missing = [k for k, v in exported.items() if not v]
for key, value in exported.items():
    if value:
        print(f"export {key}={shlex.quote(str(value))}")
print(f"export _JOURNEY_MISSING={shlex.quote(" ".join(missing))}")
PY
)"

if [ "$SHOW_ENV" = "1" ]; then
  echo "[journeys] resolved for tenant '${NOS_HOST:-?}':"
  for k in NOS_HOST WING_API_URL WING_DB WING_API_TOKEN WING_EDGE_TOKEN \
           WING_EVENTS_HMAC_SECRET BONE_SECRET AUTHENTIK_API_TOKEN; do
    v="${!k:-}"
    case "$k" in
      *TOKEN|*SECRET) [ -n "$v" ] && v="<set, ${#v} chars>" || v="<MISSING>" ;;
      *)              [ -n "$v" ] || v="<MISSING>" ;;
    esac
    printf '  %-26s %s\n' "$k" "$v"
  done
  exit 0
fi

if [ -n "${_JOURNEY_MISSING:-}" ]; then
  echo "[journeys] NOT RESOLVED from the estate: ${_JOURNEY_MISSING}" >&2
  echo "[journeys] the journeys needing them will skip, and a skip is not a pass." >&2
fi

echo "[journeys] tenant=${NOS_HOST}  wing=${WING_API_URL}"

# ── one run at a time, one run id for every lane, one header line ───────────
# A second run would provision a second tester and interleave the record; it names the holder.
LOCK="$HOME/.nos/e2e/run.lock"
mkdir -p "$HOME/.nos/e2e"
if ! mkdir "$LOCK" 2>/dev/null; then
  holder="$(cat "$LOCK/pid" 2>/dev/null || true)"
  if [ -n "$holder" ] && kill -0 "$holder" 2>/dev/null; then
    echo "[journeys] another run holds $LOCK (pid $holder); not starting a second" >&2; exit 3
  fi
  rm -rf "$LOCK"; mkdir "$LOCK"                  # its holder died: take the lock over
fi
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT

export NOS_E2E_RUN_ID="e2e_$(date -u +%Y%m%dT%H%M%SZ)"
# The whole run also lands in a file, so a reader (or an agent) needs no pasted pane: 0600, the
# newest 20 kept. ~/.nos/e2e/logs/latest.log points at the newest.
LOGDIR="$HOME/.nos/e2e/logs"; mkdir -p "$LOGDIR"; chmod 700 "$LOGDIR"
LOG="$LOGDIR/${NOS_E2E_RUN_ID}.log"; ( umask 077; : > "$LOG" ); ln -sf "$LOG" "$LOGDIR/latest.log"
ls -1t "$LOGDIR"/e2e_*.log 2>/dev/null | tail -n +21 | while IFS= read -r f; do rm -f "$f"; done
exec > >(tee -a "$LOG") 2>&1
FULL=1; [ ${#PYTEST_ARGS[@]} -eq 0 ] 2>/dev/null || FULL=0   # a filtered run never ships a row
REF="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
REF_SINCE="$(git reflog -1 --date=iso-strict --format=%gd 2>/dev/null | sed 's/^HEAD@{//; s/}$//' || true)"
# What each runtime runs, frozen at the start: --rows ships a row only on a ref that contains it.
DEPLOYED="$("$PY" tools/nos_deployed.py --json 2>/dev/null || echo "{}")"
"$PY" tests/e2e/lib/results.py header attended "$FULL" "$REF" "${REF_SINCE:-}" "${_CONVERGED_AT:-}" "$DEPLOYED"
echo "[journeys] run ${NOS_E2E_RUN_ID} ref ${REF:0:9} full=${FULL}"

# ── the browser lane first: a pytest journey may read what it left in a ledger ──
PW_RC=0
if [ "$FULL" = "1" ] && [ "${_FACE_ON:-0}" = "1" ]; then
  rm -f tests/e2e/.playwright-out/results.json   # a lane that dies in set-up hands over no old pass
  set +e
  # FACE_URL above is the loopback BFF for the pytest journeys; the browser goes through the edge
  # (https://os.<host>/, the specs' default), where loopback without the edge token answers 403.
  FACE_URL= NOS_PYTHON="$PY" FACE_E2E=1 tools/run-playwright.sh journeys/
  PW_RC=$?
  set -e
  n="$("$PY" tests/e2e/lib/results.py playwright tests/e2e/.playwright-out/results.json)"
  echo "[journeys] browser lane: rc=${PW_RC}, ${n} result(s) recorded"
  [ "$n" = "0" ] && [ "$PW_RC" = "0" ] && PW_RC=1  # no report is not a pass
else
  echo "[journeys] browser lane not run (face off or a filtered run)"
fi

set +e
# `${PYTEST_ARGS[@]+"${PYTEST_ARGS[@]}"}` and not `"${PYTEST_ARGS[@]}"`: on
# macOS's bash 3.2, an EMPTY array under `set -u` is an unbound variable, so
# running with no arguments — the normal case — aborted before pytest started.
# The estate has this exact scar already (`pulse-run-agent.sh` scope_args, and
# the sibling `${#arr[@]}` Jinja trap in backup.sh); it is written down and it
# still caught this file on its first run.
"$PY" -c 'import pytest' 2>/dev/null || {
  echo "[journeys] $PY has no pytest: converge (tasks/tools-venv.yml installs tools/requirements.txt) or set NOS_JOURNEY_PY" >&2
  exit 2; }
out="$("$PY" -m pytest tests/e2e/ -q -rs ${PYTEST_ARGS[@]+"${PYTEST_ARGS[@]}"} 2>&1)"
rc=$?
set -e
printf '%s\n' "$out"
"$PY" tests/e2e/lib/results.py end "$PW_RC" "$rc"   # both lanes finished: the run is whole

# A skip that names one of OUR variables is a switched-off test, not an absent
# dependency. Wing being down is the estate's news; NOS_HOST being unset is
# ours, and this script exists precisely so that can never be the reason again.
if [ "$STRICT" = "1" ]; then
  offenders="$(printf '%s\n' "$out" | grep -i '^SKIPPED' \
    | grep -Ei 'NOS_HOST|TENANT_DOMAIN|WING_API_TOKEN|WING_EDGE_TOKEN|HMAC|BONE_SECRET|AUTHENTIK_API_TOKEN|not set|dev\.local' || true)"
  if [ -n "$offenders" ]; then
    echo >&2
    echo "[journeys] REFUSING to call this a pass — journey(s) skipped for" >&2
    echo "[journeys] configuration this script is supposed to provide:" >&2
    printf '%s\n' "$offenders" | sed 's/^/  /' >&2
    exit 1
  fi
fi

[ "$rc" = "0" ] && rc="$PW_RC"
"$PY" tools/e2e-status.py --rows || true
exit "$rc"

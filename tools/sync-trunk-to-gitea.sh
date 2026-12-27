#!/usr/bin/env bash
# tools/sync-trunk-to-gitea.sh — keep the writable Gitea agent forge's trunk
# (dev/master) fresh from GitHub. OPERATOR-HOST only — this host is the only
# bridge between GitHub (origin) and Gitea (the forge). The forge is a WRITABLE
# repo (not a pull-mirror, see T32 / memory local-first-git-topology), so trunk
# sync is an explicit fetch-from-GitHub → push-to-Gitea here. Run after a GitHub
# trunk update, or on a cron/Pulse cadence.
#
# FAST-FORWARD ONLY — it never force-pushes, so it can never clobber agent
# branches or a Gitea `dev` that's ahead (Model A: when an agent merge has landed
# in Gitea but not yet on GitHub, the gitea trunk leads; promote it to GitHub
# first — tools/promote-public.sh — then this sync FF-converges).
#
#   tools/sync-trunk-to-gitea.sh            # sync dev + master
#   tools/sync-trunk-to-gitea.sh dev        # just dev
#
# `set -eu` only — NO pipefail (grep|sed|head config chains return 1 on no-match).
set -eu

# Exit: 0 synced or no-op · 10 Gitea's trunk is AHEAD (a finding: promote it)
# · 2 misconfigured / unprovisioned · 1 a command failed under set -e (a crash).
EXIT_FINDINGS=10

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# tenant_domain through the layered reader (it lives in a config.d layer), sourced only when asked.
_tenant() { [ -f "$REPO_ROOT/tools/lib/config-lookup.sh" ] && . "$REPO_ROOT/tools/lib/config-lookup.sh" && nos_config tenant_domain || true; }
cd "$REPO_ROOT"

BRANCHES=("$@")
[ "${#BRANCHES[@]}" -gt 0 ] || BRANCHES=(dev master)

# Refuse if origin isn't GitHub — the sync pulls FROM the public trunk.
ORIGIN_URL="$(git remote get-url origin 2>/dev/null || echo '')"
case "$ORIGIN_URL" in
  *github.com*) : ;;
  *) echo "[sync] origin is not a github.com remote (${ORIGIN_URL:-none}) — refusing"; exit 2 ;;
esac

# ── Gitea config discovery (mirrors tools/nos-push + recipe-pr.sh) ────────────
yaml_lookup() {
  local key="$1"; shift; local v
  for f in "$@"; do
    [ -f "$f" ] || continue
    v=$(grep -h -E "^${key}:" "$f" 2>/dev/null \
        | sed -n -E 's/^[^:]+:[[:space:]]*"?([^"#]*[^"#[:space:]])"?[[:space:]]*(#.*)?$/\1/p' \
        | grep -vE '\{\{' | head -1 || true)
    [ -n "${v:-}" ] && { printf '%s' "$v"; return 0; }
  done
  return 0
}

# Only meaningful when Gitea is INSTALLED and in AGENT-FORGE mode. In
# pull-mirror mode Gitea auto-pulls GitHub on its own interval, and a push-sync
# would be REJECTED (Gitea refuses pushes to a mirror) — so this is a clean
# no-op there. That makes the tool safe to schedule as a Pulse job and to call
# from nos-push regardless of mode. GitLab-as-replacement (install_gitea false)
# is the same no-op, not a red job.
INSTALL_GT="$(yaml_lookup install_gitea config.yml default.config.yml)"
if [ "$INSTALL_GT" = "false" ]; then
  echo "[sync] install_gitea is false — Gitea is not the installed forge; nothing to push (no-op)."
  exit 0
fi
AGENT_FORGE="$(yaml_lookup gitea_agent_forge config.yml default.config.yml roles/pazny.gitea/defaults/main.yml)"
if [ "$AGENT_FORGE" != "true" ]; then
  echo "[sync] gitea_agent_forge is not true — Gitea pull-mirrors GitHub itself; nothing to push (no-op)."
  exit 0
fi

# The runner hands the token (Pulse: secret:gitea_api_token; nos-push exports it). Run by
# hand, the shared resolver fetches it, so this script never opens the store itself.
if [ -z "${GITEA_TOKEN:-}" ]; then
  . "$REPO_ROOT/tools/lib/pulse-env.sh"
  eval "$(printf '{"GITEA_TOKEN":"secret:gitea_api_token"}' | resolve_pulse_env_json --exports)"
fi
TOKEN="${GITEA_TOKEN:-}"
DOMAIN="${GITEA_DOMAIN:-}"
[ -n "$DOMAIN" ] || DOMAIN="$(yaml_lookup gitea_domain config.yml)"
if [ -z "$DOMAIN" ]; then
  TENANT="$(_tenant)"
  [ -n "$TENANT" ] && DOMAIN="git.${TENANT}"
fi
OWNER="$(yaml_lookup gitea_nos_repo_owner config.yml default.config.yml roles/pazny.gitea/defaults/main.yml)"
[ -n "$OWNER" ] || OWNER="${USER:-$(whoami)}"
NAME="$(yaml_lookup gitea_nos_repo_name config.yml default.config.yml roles/pazny.gitea/defaults/main.yml)"
[ -n "$NAME" ] || NAME="nOS"

if [ -z "$TOKEN" ] || [ -z "$DOMAIN" ]; then
  echo "[sync] no GITEA_TOKEN (env or gitea_api_token in the store) or gitea_domain — is the forge provisioned? (T32 #35)"; exit 2
fi
GITEA_URL="https://${DOMAIN}/${OWNER}/${NAME}.git"
# The token rides the environment as a header, never argv (`ps` showed it, 2026-12-27). No
# credential helper: osxkeychain waits on a macOS dialog nobody sees when a job runs this.
export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=2 \
  GIT_CONFIG_KEY_0=credential.helper GIT_CONFIG_VALUE_0= \
  GIT_CONFIG_KEY_1="http.https://${DOMAIN}/.extraheader" \
  GIT_CONFIG_VALUE_1="Authorization: Basic $(printf 'oauth2:%s' "$TOKEN" | base64 | tr -d '\n')"

echo "[sync] fetching GitHub origin: ${BRANCHES[*]}"
git fetch -q origin "${BRANCHES[@]}"

rc=0
for b in "${BRANCHES[@]}"; do
  echo "[sync] $b → Gitea ${OWNER}/${NAME} (fast-forward only)"
  # Push the freshly-fetched GitHub ref into the Gitea branch. No --force:
  # a non-FF (Gitea trunk ahead via an un-promoted agent merge) fails loudly
  # and is left for the operator to promote + reconcile.
  if ! out="$(git push "$GITEA_URL" "refs/remotes/origin/${b}:refs/heads/${b}" 2>&1)"; then
    # Only a rejected fast-forward is the finding; auth/network is a crash.
    case "$out" in
      *"[rejected]"*|*non-fast-forward*|*"fetch first"*) : ;;
      *) echo "[sync]   $b push FAILED: ${out//$TOKEN/***}" >&2; exit 1 ;;
    esac
    echo "[sync]   $b NOT fast-forward — Gitea is ahead (un-promoted agent merge?); promote it first, then re-sync"
    rc=$EXIT_FINDINGS
  fi
done
exit "$rc"

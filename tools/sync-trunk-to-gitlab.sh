#!/usr/bin/env bash
# tools/sync-trunk-to-gitlab.sh — keep the GitLab agent forge's trunk
# (dev/master) fresh from GitHub. OPERATOR-HOST only — this host is the only
# bridge between GitHub (origin) and GitLab (the MR review surface, T32.2).
# The forge project is a normal writable repo (created EMPTY by pazny.gitlab
# post-forge.yml), so trunk sync is an explicit fetch-from-GitHub →
# push-to-GitLab here. Run after a GitHub trunk update, or on a cron/Pulse
# cadence. Twin of tools/sync-trunk-to-gitea.sh.
#
# FAST-FORWARD ONLY — it never force-pushes, so it can never clobber agent
# branches or a GitLab `dev` that's ahead (Model A: when an agent merge has
# landed in GitLab but not yet on GitHub, the GitLab trunk leads; promote it to
# GitHub first — tools/promote-public.sh — then this sync FF-converges).
#
#   tools/sync-trunk-to-gitlab.sh            # sync dev + master
#   tools/sync-trunk-to-gitlab.sh dev        # just dev
#
# `set -eu` only — NO pipefail (grep|sed|head config chains return 1 on no-match).
set -eu

# Exit: 0 synced or no-op · 10 GitLab's trunk is AHEAD (a finding: promote it)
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

# ── GitLab config discovery (mirrors tools/recipe-pr.sh) ──────────────────────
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

# Only meaningful when GitLab is INSTALLED and the agent forge. GitLab is the
# OPTIONAL heavier alternative to Gitea (forge-topology doctrine) — absent, or
# not the agent forge, this is a clean no-op, so the tool is safe to schedule
# and to call from nos-push regardless.
INSTALL_GL="$(yaml_lookup install_gitlab config.yml default.config.yml)"
if [ "$INSTALL_GL" = "false" ]; then
  echo "[sync] install_gitlab is false — GitLab is not the installed forge; nothing to push (no-op)."
  exit 0
fi
AGENT_FORGE="$(yaml_lookup gitlab_agent_forge config.yml default.config.yml roles/pazny.gitlab/defaults/main.yml)"
if [ "$AGENT_FORGE" != "true" ]; then
  echo "[sync] gitlab_agent_forge is not true — GitLab is not the installed agent forge; nothing to push (no-op)."
  exit 0
fi

# The runner hands the token (Pulse: secret:gitlab_api_token; nos-push exports it). Run by
# hand, the shared resolver fetches it, so this script never opens the store itself.
if [ -z "${GITLAB_TOKEN:-}" ]; then
  . "$REPO_ROOT/tools/lib/pulse-env.sh"
  eval "$(printf '{"GITLAB_TOKEN":"secret:gitlab_api_token"}' | resolve_pulse_env_json --exports)"
fi
TOKEN="${GITLAB_TOKEN:-}"
DOMAIN="${GITLAB_DOMAIN:-}"
[ -n "$DOMAIN" ] || DOMAIN="$(yaml_lookup gitlab_domain config.yml)"
if [ -z "$DOMAIN" ]; then
  TENANT="$(_tenant)"
  [ -n "$TENANT" ] && DOMAIN="gitlab.${TENANT}"
fi
OWNER="$(yaml_lookup gitlab_nos_repo_owner config.yml default.config.yml roles/pazny.gitlab/defaults/main.yml)"
[ -n "$OWNER" ] || OWNER="root"
NAME="$(yaml_lookup gitlab_nos_repo_name config.yml default.config.yml roles/pazny.gitlab/defaults/main.yml)"
[ -n "$NAME" ] || NAME="nOS"

if [ -z "$TOKEN" ] || [ -z "$DOMAIN" ]; then
  echo "[sync] no GITLAB_TOKEN (env or gitlab_api_token in the store) or gitlab_domain — is the forge provisioned? (gitlab_agent_forge=true)"; exit 2
fi
GITLAB_URL="https://${DOMAIN}/${OWNER}/${NAME}.git"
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
  echo "[sync] $b → GitLab ${OWNER}/${NAME} (fast-forward only)"
  # Push the freshly-fetched GitHub ref into the GitLab branch. No --force:
  # a non-FF (GitLab trunk ahead via an un-promoted agent merge) fails loudly
  # and is left for the operator to promote + reconcile.
  if ! out="$(git push "$GITLAB_URL" "refs/remotes/origin/${b}:refs/heads/${b}" 2>&1)"; then
    # Only a rejected fast-forward is the finding; auth/network is a crash.
    case "$out" in
      *"[rejected]"*|*non-fast-forward*|*"fetch first"*) : ;;
      *) echo "[sync]   $b push FAILED: ${out//$TOKEN/***}" >&2; exit 1 ;;
    esac
    echo "[sync]   $b NOT fast-forward — GitLab is ahead (un-promoted agent merge?); promote it first, then re-sync"
    rc=$EXIT_FINDINGS
  fi
done
exit "$rc"

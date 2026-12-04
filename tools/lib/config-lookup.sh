#!/usr/bin/env bash
# config-lookup.sh — one resolved config value for a shell tool (row config-d-tenant-head).
#
# A script that greps `config.yml default.config.yml` for a key reads nothing once the key moves into a
# config.d layer. This asks THE layered reader, nos_identity.resolved(): role defaults, the default
# layers, then THIS checkout's config.yml (as the scripts' other lookups read it, so a tenant and the
# forge flags never come from two files). It names no default layer by name.
#
# Usage (after `source tools/lib/config-lookup.sh`):
#   TENANT="$(nos_config tenant_domain)"    # empty when unset, unrenderable or unreadable; exit 0

nos_config() {
  local tools
  tools="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  PYTHONPATH="$tools${PYTHONPATH:+:$PYTHONPATH}" python3 -c '
import sys, nos_identity as ni
own = ni.REPO / "config.yml"
paths = [p for p in ni.layer_paths() if p.name != "config.yml"] + ([own] if own.is_file() else [])
v = ni.resolved([sys.argv[1]], paths)[sys.argv[1]]
print("" if v is None else v)' "$1" 2>/dev/null || true
}

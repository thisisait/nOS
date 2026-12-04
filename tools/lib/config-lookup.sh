#!/usr/bin/env bash
# config-lookup.sh — one resolved config value for a shell tool (row config-d-tenant-head).
#
# A script that greps `config.yml default.config.yml` for a key reads nothing once the key moves into a
# config.d layer. This asks THE layered reader, nos_identity.resolved(): role defaults, the default
# layers, then config.yml, Jinja rendered against the same layers. It names no config file.
#
# Usage (after `source tools/lib/config-lookup.sh`):
#   TENANT="$(nos_config tenant_domain)"    # empty when unset or unrenderable

nos_config() {
  local tools
  tools="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  PYTHONPATH="$tools${PYTHONPATH:+:$PYTHONPATH}" python3 -c '
import sys, nos_identity
v = nos_identity.resolved([sys.argv[1]])[sys.argv[1]]
print("" if v is None else v)' "$1" 2>/dev/null
}

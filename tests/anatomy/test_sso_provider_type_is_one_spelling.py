"""Anatomy gate — `provider_type` is held to sso.md §2 too, not hidden behind `mode`.

Doctrine: ssot/doctrine/sso.md §2: "`mode` and `provider_type` take one of the four
values ... Anything else (`oauth2`, `proxy_auth`, ...) is refused." test_sso_doctrine.py
reads `mode or provider_type`, so a block with a canonical `mode` never had its
`provider_type` read: five plugins carried `provider_type: oauth2` past it (2026-12-23).
This reads every spelling present, and refuses two spellings that disagree.
"""
from __future__ import annotations

import pathlib

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CANONICAL_MODES = {"native_oidc", "header_oidc", "forward_auth", "none"}


def _blocks():
    for p in [*sorted((REPO / "files/anatomy/plugins").glob("*/plugin.yml")),
              *sorted((REPO / "apps").glob("[!_]*.yml"))]:
        a = (yaml.safe_load(p.read_text()) or {}).get("authentik")
        if isinstance(a, dict):
            yield p.relative_to(REPO), a


def test_every_spelling_of_the_mode_is_canonical_and_one():
    bad = []
    for path, a in _blocks():
        said = {k: a[k] for k in ("mode", "provider_type") if a.get(k) is not None}
        bad += [f"{path}: {k}: {v}" for k, v in said.items() if v not in CANONICAL_MODES]
        if len(set(said.values())) > 1:
            bad.append(f"{path}: mode {said['mode']} != provider_type {said['provider_type']}")
    assert not bad, f"sso.md §2, one spelling from {sorted(CANONICAL_MODES)}: {bad}"

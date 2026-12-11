"""Anatomy CI gate — a declared toggle must gate something.

MEASURED 2026-09-01: 2 of 93 install_*/configure_* flags had no consumer.
`install_cask_apps` was rendered as a toggle in the (since-deleted legacy)
docs/index.html while the cask
loop ran unconditionally; `install_engineering_apps` named three CAD apps that
had no cask list. Both closed — the first `when:`-gated, the second deleted.

A consumer is any mention outside default.config.yml, config.yml, docs/ and
tests/. Those four are excluded because a doc that ADVERTISES a flag and a
fixture that SETS it are what made these two look alive.
"""

from __future__ import annotations

import collections
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import nos_identity as ni  # noqa: E402
from _repo_walk import repo_files  # noqa: E402

SKIP_DIRS = {".git", "node_modules", "docs", "tests", ".ci-venv", "dist", "config.d",
             "vendor", ".svelte-kit", ".pytest_cache", "__pycache__"}
SKIP_FILES = {"default.config.yml", "config.yml"}
READ_SUFFIXES = {".yml", ".yaml", ".j2", ".py", ".sh", ".php", ".ts", ".js",
                 ".json", ".html", ".md", ""}


def _flags() -> list[str]:
    txt = ni.default_config_text()
    return sorted(set(re.findall(r"^(install_[a-z0-9_]+|configure_[a-z0-9_]+):",
                                 txt, re.M)))


def _consumers() -> collections.Counter:
    flags = _flags()
    seen = collections.Counter()
    for p in repo_files(REPO, skip=SKIP_DIRS):
        if p.suffix not in READ_SUFFIXES or p.name in SKIP_FILES:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for f in flags:
            if f in text:
                seen[f] += 1
    # GATE CHANGE (operator ruling 2026-12-11): a list entry `flag: install_x` in config.d is read by the
    # role that loops the list (symbiont-casks.yml: lookup('vars', item.flag)); the dir skip hid that use.
    for p in sorted((REPO / "config.d").glob("*.yml")):
        for f in re.findall(r"\bflag:\s*((?:install|configure)_[a-z0-9_]+)\b", p.read_text(encoding="utf-8")):
            seen[f] += 1
    return seen


def test_the_sweep_reads_the_config_and_the_tree():
    """Positive control. An empty flag list or an empty walk makes the gate
    below vacuous, which is the failure mode of every scanner in this estate."""
    flags = _flags()
    assert len(flags) > 50, (
        f"only {len(flags)} toggles parsed from default.config.yml; the regex "
        "has stopped matching and this gate is blind")
    seen = _consumers()
    assert sum(seen.values()) > 200, (
        f"the tree walk found only {sum(seen.values())} references across "
        f"{len(flags)} flags; the walk is not reaching the roles")


def test_no_toggle_is_a_promise_with_nothing_behind_it():
    seen = _consumers()
    dead = [f for f in _flags() if seen[f] == 0]
    assert not dead, (
        f"{len(dead)} toggle(s) in default.config.yml gate nothing. Setting "
        f"one changes no behaviour, while the config "
        f"presents it as a choice:\n  " + "\n  ".join(dead)
        + "\n\nEither gate something on it (a `when:` is usually enough) or "
          "delete it. install_cask_apps was the first kind, "
          "install_engineering_apps the second.")

"""`nos molt --confirm` removes only what the storage genome's rules shed, on a fake HOME.

WHY. tools/nos-molt.py deletes trees outside the estate. Operator 2026-12-06: it sheds only build
caches and one-way copies, and keeps the newest copy of each <service>-<version> (the last copy from
before a one-way migration). Job scratch (worktrees, authored docs), the exit audit, a held-open or
symlinked path, anything under nos_data_root, or a kind it could not fully read is never removed.
The fake HOME and estate config keep every path under tmp; the dry run is checked first.
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import time

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
TOOL = REPO / "tools" / "nos-molt.py"
OLD = time.time() - 120 * 86400


def mk(path: pathlib.Path, old: bool = False) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x" * 4096)
    if old:
        for p in (path, path.parent):
            os.utime(p, (OLD, OLD))
    return path


def molt(home, *args):
    env = {**os.environ, "HOME": str(home), "NOS_ESTATE_DIR": str(home / "estate")}
    r = subprocess.run([sys.executable, str(TOOL), "--json", *args], env=env, capture_output=True, text=True)
    return r.returncode, json.loads(r.stdout), r.stderr + r.stdout


def estate(h, config):
    (h / "estate" / ".git").mkdir(parents=True)
    (h / "estate" / "config.yml").write_text(config)


def test_molt_sheds_by_rule_and_keeps_the_rest(tmp_path):
    h, ow = tmp_path / "home", "backups/pre-upgrade/"
    estate(h, f"nos_data_root: {h}/.cache/nos-cargo-data\nrestic_repo: rest:https://u:pw@host/r\n")
    gone = [mk(h / ".cache/nos-cargo-target/b", True),
            mk(h / (ow + "jellyfin-10.1-20250101T000000Z.tar.gz"), True)]  # a newer 10.1 copy exists
    kept = [mk(h / ".claude/jobs/old/tmp/a", True), mk(h / ".claude/jobs/old/state.json", True),  # report only
            mk(h / "nos-exit-audit/drill/c", True),  # report only
            mk(h / ".claude/projects/p/s.jsonl", True), mk(h / ".claude/projects/p/memory/m.md", True),
            mk(h / ".cache/nos-cargo/b"), mk(h / ".cache/huggingface/b", True),
            mk(h / ".cache/nos-cargo-data/svc", True),  # nos_data_root
            mk(h / (ow + "jellyfin-10.1-20250115T000000Z.tar.gz"), True),  # last copy before the migration
            mk(h / (ow + "jellyfin-10.2-20250201T000000Z.tar.gz"), True),  # newest jellyfin
            mk(h / (ow + "rustfs-1.0-20250101T000000Z.tar.gz"), True),  # only rustfs
            mk(h / (ow + "spacetimedb-unknown-20250101T000000Z.tar.gz"), True),  # version unknown
            mk(h / (ow + "spacetimedb-unknown-20250201T000000Z.tar.gz"), True),
            mk(h / (ow + "nobody-1.0-20250101T000000Z.tar.gz"), True),  # no such service
            mk(h / (ow + "n8n-1.0-20250101T000000Z.tar.gz.part"), True),
            mk(h / ".cache/nos-cargo-held/f", True), mk(tmp_path / "outside/f", True)]
    (h / ".cache/nos-cargo-link").symlink_to(tmp_path / "outside")
    holder = open(h / ".cache/nos-cargo-held/f")  # noqa: SIM115 — held open across the run

    try:
        rc, plan, out = molt(h)
        assert rc == 0, out
        assert "u:pw" not in out and plan["protected"]["restic_repo"].startswith("rest:")
        assert sorted(plan["shed"]) == sorted(str(p.parent) if "cargo" in str(p) else str(p) for p in gone), plan["shed"]
        rc, _, out = molt(h, "--confirm")
        assert rc == 0, out
    finally:
        holder.close()
    assert not any(p.exists() for p in gone), [str(p) for p in gone if p.exists()]
    assert all(p.exists() for p in kept), [str(p) for p in kept if not p.exists()]
    record = [json.loads(ln) for ln in (h / ".nos/events/molt.jsonl").read_text().splitlines()]
    assert sorted(r["path"] for r in record) == sorted(plan["shed"]) and all(r["bytes"] > 0 for r in record)


@pytest.mark.parametrize("var", ["nos_data_root", "restic_repo"])
def test_an_unresolved_protected_path_refuses_confirm(tmp_path, var):
    h = tmp_path / "home"
    estate(h, f'{var}: "{{{{ nope }}}}"\n')
    old = mk(h / ".cache/nos-cargo-target/b", True)
    rc, plan, _ = molt(h, "--confirm")
    assert rc == 2 and var in plan["unknown"] and old.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 dir")
def test_a_kind_read_in_part_sheds_nothing(tmp_path):
    mod = _reader()
    mk(tmp_path / "c/old/f", True)
    (tmp_path / "c/old/sub").mkdir()
    (tmp_path / "c/old/sub").chmod(0)  # its fresh files cannot be seen: the age is a guess
    try:
        row = mod.plan_kind("k", {"root": str(tmp_path / "c"), "entries": ["*"], "budget_gb": 1,
                                  "molt": {"age_days": 14}}, {}, "/h", {}, time.time() + 200 * 86400)
    finally:
        (tmp_path / "c/old/sub").chmod(0o700)
    assert row["status"] == "UNKNOWN" and row["entries"] and not any(e["shed"] for e in row["entries"])


def _reader():
    spec = importlib.util.spec_from_file_location("storage_status", REPO / "tools" / "storage-status.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_an_unrenderable_root_is_unknown_never_a_path():
    mod = _reader()
    assert mod.render("{{ no_such_var }}/x", {}, "/h") is None
    assert mod.render("{{ x | bool }}", {"x": "true"}, "/h") is None  # an Ansible filter we lack
    row = mod.plan_kind("k", {"root": "{{ no_such_var }}", "entries": ["*"], "budget_gb": 1,
                              "molt": {"age_days": 1}}, {}, "/h", {}, time.time())
    assert row["status"] == "UNKNOWN" and row["entries"] == []


def test_a_config_that_does_not_parse_never_prints_its_restic_credential(tmp_path):
    h = tmp_path / "home"
    estate(h, 'restic_repo: "rest:https://u:pw@host/r\nfoo: [1,\n')  # PyYAML's error text quotes this line
    rc, plan, out = molt(h, "--confirm")
    assert rc == 2 and plan["unknown"] and "u:pw" not in out, out


def test_an_unknown_molt_rule_refuses_confirm(tmp_path, monkeypatch):
    h, genome = tmp_path / "home", tmp_path / "storage.yml"
    estate(h, "x: 1\n")
    old = mk(h / ".cache/nos-cargo-target/b", True)
    genome.write_text("kinds:\n  build-caches:\n    root: \"{{ ansible_facts['env']['HOME'] }}/.cache\"\n"
                      "    entries: [\"nos-cargo*\"]\n    budget_gb: 1\n    molt: { age_days: 14, keep_newst_per: version }\n")
    spec = importlib.util.spec_from_file_location("nos_molt", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.reader.GENOME = genome  # a typo in a rule key must never fall through to the age rule
    for k, v in {"HOME": str(h), "NOS_ESTATE_DIR": str(h / "estate")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sys, "argv", ["nos-molt", "--confirm"])
    assert mod.main() == 2 and old.exists()


def test_a_proposal_is_listed_and_never_removed(tmp_path, monkeypatch):
    """A rule awaiting the operator's ruling (row storage-leaks-molt-misses) names what it would shed;
    --confirm removes none of it, and a proposal without `proposed: true` refuses --confirm."""
    h, ow = tmp_path / "home", "backups/pre-upgrade/"
    estate(h, "x: 1\n")
    files = [mk(h / ".claude/jobs/j/tmp/a", True), mk(h / "backups/pre-blank/20250101T000000Z/d", True),
             mk(h / "backups/hold/x", True), mk(h / ".cache/trivy/db", True),
             mk(h / (ow + "jellyfin-10.1-20250101T000000Z.tar.gz"), True),
             mk(h / "backups/pre-blank/20250201T000000Z/d"),  # the newest pre-blank copy
             mk(h / (ow + "jellyfin-10.2-20250201T000000Z.tar.gz"), True)]  # the newest jellyfin copy
    want = [h / ".claude/jobs/j/tmp", h / "backups/pre-blank/20250101T000000Z", h / "backups/hold/x",
            h / ".cache/trivy", h / (ow + "jellyfin-10.1-20250101T000000Z.tar.gz")]
    rc, plan, out = molt(h, "--confirm")
    assert rc == 0 and plan["shed"] == [], out
    assert sorted(plan["proposed"]) == sorted(map(str, want)), plan["proposed"]
    assert all(p.exists() for p in files)
    genome = tmp_path / "storage.yml"
    genome.write_text("kinds:\n  hold:\n    root: \"{{ ansible_facts['env']['HOME'] }}/backups/hold\"\n"
                      "    entries: [\"*\"]\n    budget_gb: 1\n    molt: { by: owner }\n    proposal: { age_days: 1 }\n")
    spec = importlib.util.spec_from_file_location("nos_molt", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.reader.GENOME = genome
    for k, v in {"HOME": str(h), "NOS_ESTATE_DIR": str(h / "estate")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sys, "argv", ["nos-molt", "--confirm"])
    assert mod.main() == 2 and all(p.exists() for p in files)



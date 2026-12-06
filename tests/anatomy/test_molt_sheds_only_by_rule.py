"""`nos molt --confirm` removes only what the storage genome's rules shed, on a fake HOME.

WHY. tools/nos-molt.py deletes trees outside the estate (job scratch, build caches, one-way
copies). Removing the newest one-way copy of a service, a job a session still writes, a
symlinked or held-open path, or anything under nos_data_root loses data nobody can regrow.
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
    return r.returncode, json.loads(r.stdout), r.stderr


def test_molt_sheds_by_rule_and_keeps_the_rest(tmp_path):
    h = tmp_path / "home"
    (h / "estate" / ".git").mkdir(parents=True)
    (h / "estate" / "config.yml").write_text(f"nos_data_root: {h}/.cache/nos-cargo-data\n")
    gone = [mk(h / ".claude/jobs/old/tmp/a", True), mk(h / ".cache/nos-cargo-target/b", True),
            mk(h / "backups/pre-upgrade/jellyfin-10.1-20250101T000000Z.tar.gz", True),
            mk(h / "nos-exit-audit/drill/c", True)]
    mk(h / ".claude/jobs/old/state.json", True)
    os.utime(h / ".claude/jobs/old/tmp/a", (OLD, OLD))
    kept = [mk(h / ".claude/jobs/live/tmp/a", True), mk(h / ".claude/jobs/live/state.json"),  # parent fresh
            mk(h / ".claude/projects/p/s.jsonl", True), mk(h / ".claude/projects/p/memory/m.md", True),
            mk(h / ".cache/nos-cargo/b"), mk(h / ".cache/huggingface/b", True),
            mk(h / ".cache/nos-cargo-data/svc", True),  # nos_data_root
            mk(h / "backups/pre-upgrade/jellyfin-10.2-20250201T000000Z.tar.gz", True),  # newest jellyfin
            mk(h / "backups/pre-upgrade/rustfs-1.0-20250101T000000Z.tar.gz", True),  # only rustfs
            mk(h / "backups/pre-upgrade/nobody-1.0-20250101T000000Z.tar.gz", True),  # no such service
            mk(h / "backups/pre-upgrade/n8n-1.0-20250101T000000Z.tar.gz.part", True),
            mk(h / ".cache/nos-cargo-held/f", True), mk(tmp_path / "outside/f", True)]
    (h / ".cache/nos-cargo-link").symlink_to(tmp_path / "outside")
    holder = open(h / ".cache/nos-cargo-held/f")  # noqa: SIM115 — held open across the run

    try:
        rc, plan, err = molt(h)
        assert rc == 0, err
        assert all(p.startswith(str(tmp_path)) for p in plan["shed"]), plan["shed"]
        assert sorted(plan["shed"]) == sorted(str(p.parent) if "nos-exit-audit" in str(p) or "jobs" in str(p)
                                              or "cargo" in str(p) else str(p) for p in gone), plan["shed"]
        rc, _, err = molt(h, "--confirm")
        assert rc == 0, err
    finally:
        holder.close()
    assert not any(p.exists() for p in gone), [str(p) for p in gone if p.exists()]
    assert (h / ".claude/jobs/old/tmp").is_dir() and (h / ".claude/jobs/old/state.json").exists()
    assert all(p.exists() for p in kept), [str(p) for p in kept if not p.exists()]


def test_an_unresolved_protected_path_refuses_confirm(tmp_path):
    h = tmp_path / "home"
    (h / "estate" / ".git").mkdir(parents=True)
    (h / "estate" / "config.yml").write_text('nos_data_root: "{{ nope }}"\n')
    old = mk(h / ".cache/nos-cargo-target/b", True)
    rc, plan, _ = molt(h, "--confirm")
    assert rc == 2 and "nos_data_root" in plan["unknown"] and old.exists()


def test_an_unrenderable_root_is_unknown_never_a_path():
    spec = importlib.util.spec_from_file_location("storage_status", REPO / "tools" / "storage-status.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.render("{{ no_such_var }}/x", {}, "/h") is None
    assert mod.render("{{ x | bool }}", {"x": "true"}, "/h") is None  # an Ansible filter we lack
    row = mod.plan_kind("k", {"root": "{{ no_such_var }}", "entries": ["*"], "budget_gb": 1,
                              "molt": {"age_days": 1}}, {}, "/h", {}, time.time())
    assert row["status"] == "UNKNOWN" and row["entries"] == []

#!/usr/bin/env python3
"""`nos molt`: shed what grows outside the estate, by the storage genome's rules (row storage-genome-molt).

Dry run by default: the plan tools/storage-status.py computes from state/genome/storage.yml (the same
code; the plan also keeps any entry a running process holds open: lsof through tools/nos_host.py,
/proc on Linux). Only build caches and one-way copies are shed (operator 2026-12-06); what a kind's
`proposal` would shed is listed as awaiting a ruling and never removed. `--confirm`
re-checks each entry (not a symlink, inside its kind's root, clear of nos_data_root, stacks_dir,
restic_repo and ~/.nos), removes it and appends {time, kind, path, bytes, result} to
~/.nos/events/molt.jsonl. A protected path that does not render, a molt rule the reader does not
know, no open-file answer or an unwritable record is UNKNOWN: --confirm exits 2 and removes nothing.
Exit 1 when a removal failed, or when its record line did not write (it stops there).

    Usage: tools/nos-molt.py [--json] [--confirm]
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import shutil
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import nos_host  # noqa: E402

_spec = importlib.util.spec_from_file_location("storage_status", TOOLS / "storage-status.py")
reader = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reader)


def open_paths() -> set[str] | None:
    """Every path a process of ours holds open (files and cwds); None when the host does not say."""
    out = nos_host.lsof("-n", "-P", "-Fn", "-w")
    if out is not None:
        return {ln[1:] for ln in out.splitlines() if ln.startswith("n/")}
    if not os.path.isdir("/proc/self/fd"):
        return None
    held = set()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        for link in [f"/proc/{pid}/cwd", *(f"/proc/{pid}/fd/{fd}" for fd in _ls(f"/proc/{pid}/fd"))]:
            try:
                held.add(os.readlink(link))
            except OSError:
                pass
    return held


def _ls(d: str) -> list[str]:
    try:
        return os.listdir(d)
    except OSError:
        return []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--confirm", action="store_true")
    a = ap.parse_args()

    rep = reader.survey()
    held = open_paths()
    for k in rep["kinds"]:
        for e in k["entries"]:
            # lsof and /proc name resolved paths: compare against the entry's realpath
            if (e["shed"] or e.get("proposed")) and held and any(reader._within(h, os.path.realpath(e["path"])) for h in held):
                e.update(shed=False, proposed=False, why="held open by a running process")
    shed = [(k, e) for k in rep["kinds"] for e in k["entries"] if e["shed"]]
    proposed = [(k, e) for k in rep["kinds"] for e in k["entries"] if e.get("proposed")]  # listed, never removed
    unknown = [g for g, p in rep["protected"].items() if not p] + ([] if held is not None else ["open files"])
    unknown += [f"{k['kind']} {k['rule_error']}" for k in rep["kinds"] if k.get("rule_error")]
    if rep["status"] == "UNKNOWN" and not rep["kinds"]:
        unknown.append(rep.get("why", "no kinds"))
    record, log = os.path.join(os.path.expanduser("~"), ".nos", "events", "molt.jsonl"), None
    if a.confirm and not unknown:
        try:  # ~/.nos holds runtime logs, never persistent data (the filesystem doctrine, One root)
            os.makedirs(os.path.dirname(record), exist_ok=True)
            log = open(record, "a", encoding="utf-8")  # noqa: SIM115 — held across the removals
        except OSError as err:
            unknown.append(f"record {record} unwritable ({err.strerror})")

    if a.json:
        print(json.dumps({**rep, "unknown": unknown, "shed": [e["path"] for _, e in shed],
                          "proposed": [e["path"] for _, e in proposed]}, indent=2))
    else:
        for k, e in shed:
            print(f"{k['kind']:25} {reader.gb(e['kb']):>7}  {e['path']}  ({e['why']})")
        for k, e in proposed:
            print(f"{k['kind']:25} {reader.gb(e['kb']):>7}  {e['path']}  (would shed after a ruling: {e['proposed_why']})")
        if unknown:
            print(f"UNKNOWN: {'; '.join(unknown)}: --confirm removes nothing")
        verb = "removing" if a.confirm and not unknown else "would remove (dry run; --confirm to act)"
        print(f"{verb}: {len(shed)} entr(ies), {reader.gb(sum(e['kb'] for _, e in shed))}")
        if proposed:
            print(f"awaiting a ruling (never removed): {len(proposed)} entr(ies), "
                  f"{reader.gb(sum(e['kb'] for _, e in proposed))}")

    if not a.confirm:
        return 0
    if unknown:
        return 2
    guard = reader.guard_paths(rep["protected"])
    rc = 0
    for k, e in shed:
        p, root = e["path"], os.path.realpath(k["root"])
        rp = os.path.realpath(p)
        if (os.path.islink(p) or not reader._within(rp, root) or rp == root
                or any(reader._within(rp, g) or reader._within(g, rp) for g in guard)):
            print(f"kept {p}: changed since the plan (symlink, outside its root or protected)", file=sys.stderr)
            rc = 1
            continue
        isdir, result = os.path.isdir(p), "removed"
        try:
            if isdir:
                shutil.rmtree(p)
            else:
                os.remove(p)
        except OSError as err:  # rmtree stops mid-tree: what it took before the error is gone
            result = "partly removed" if isdir else "kept"
            print(f"{result} {p}: {err}", file=sys.stderr)
            rc = 1
        if result != "kept":
            try:
                log.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "kind": k["kind"],
                                      "path": p, "bytes": e["kb"] * 1024 if result == "removed" else None,
                                      "result": result}) + "\n")
                log.flush()
            except OSError as err:  # a full home volume is why molt runs: stop, never remove unrecorded
                print(f"{result} but not recorded: {p} ({err.strerror}); stopped, the rest kept", file=sys.stderr)
                rc = 1
                break
    with contextlib.suppress(OSError):  # a failed write leaves its line buffered: close flushes it again
        log.close()
    return rc


if __name__ == "__main__":
    sys.exit(main())

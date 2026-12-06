#!/usr/bin/env python3
"""`nos molt`: shed what grows outside the estate, by the storage genome's rules (row storage-genome-molt).

Dry run by default: the plan tools/storage-status.py computes from state/genome/storage.yml (the same
code, so the reader and the plan cannot disagree), minus any entry a running process holds open
(lsof through tools/nos_host.py, /proc on Linux). `--confirm` removes the listed entries: each is
re-checked first (not a symlink, inside its kind's root, clear of nos_data_root, stacks_dir,
restic_repo and ~/.nos). A protected path that does not render, or no open-file answer, is UNKNOWN:
--confirm exits 2 and removes nothing. Exit 1 when a removal failed.

    Usage: tools/nos-molt.py [--json] [--confirm]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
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
            if e["shed"] and held and any(reader._within(h, os.path.realpath(e["path"])) for h in held):
                e.update(shed=False, why="held open by a running process")
    shed = [(k, e) for k in rep["kinds"] for e in k["entries"] if e["shed"]]
    unknown = [g for g, p in rep["protected"].items() if not p] + ([] if held is not None else ["open files"])
    if rep["status"] == "UNKNOWN" and not rep["kinds"]:
        unknown.append(rep.get("why", "no kinds"))

    if a.json:
        print(json.dumps({**rep, "unknown": unknown, "shed": [e["path"] for _, e in shed]}, indent=2))
    else:
        for k, e in shed:
            print(f"{k['kind']:16} {reader.gb(e['kb']):>7}  {e['path']}  ({e['why']})")
        if unknown:
            print(f"UNKNOWN: {', '.join(unknown)} did not resolve; --confirm removes nothing")
        verb = "removing" if a.confirm and not unknown else "would remove (dry run; --confirm to act)"
        print(f"{verb}: {len(shed)} entr(ies), {reader.gb(sum(e['kb'] for _, e in shed))}")

    if not a.confirm:
        return 0
    if unknown:
        return 2
    guard = [os.path.realpath(p) for p in rep["protected"].values()]
    rc = 0
    for k, e in shed:
        p, root = e["path"], os.path.realpath(k["root"])
        rp = os.path.realpath(p)
        if (os.path.islink(p) or not reader._within(rp, root) or rp == root
                or any(reader._within(rp, g) or reader._within(g, rp) for g in guard)):
            print(f"kept {p}: changed since the plan (symlink, outside its root or protected)", file=sys.stderr)
            rc = 1
            continue
        try:
            if os.path.isdir(p):
                shutil.rmtree(p)
                if (k["molt"] or {}).get("age_of") == "parent":
                    os.mkdir(p, 0o700)  # the job keeps an empty scratch dir to resume into
            else:
                os.remove(p)
        except OSError as err:
            print(f"kept {p}: {err}", file=sys.stderr)
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())

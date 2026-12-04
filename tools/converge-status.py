#!/usr/bin/env python3
"""How the last converges ended: one line per PLAY RECAP in ~/.nos/ansible.log (row converge-recap-reader).

The hand ledger (docs/nos-converge-watch.md) copied these lines by hand. This reads the log
(ANSIBLE_LOG_PATH, else ~/.nos/ansible.log, plus rotated .1/.2/… and .gz siblings) and keeps only
the recap numbers: never another log line, a host name or a user. A playbook pid whose lines end
with no recap is `no recap (killed or still running)`. Unreadable = UNKNOWN. Reads only; exit 0.

Usage:
    tools/converge-status.py [--last N] [--json]
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import pathlib
import re
from datetime import datetime

LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ p=(\d+) u=\S+ n=ansible \w+\| (.*)$")
HOST = re.compile(r"^\S+\s*: ok=(\d+)\s+changed=(\d+)\s+unreachable=(\d+)\s+failed=(\d+)\s+skipped=(\d+)")
FIELDS = ("ok", "changed", "unreachable", "failed", "skipped")


def _logs() -> list[pathlib.Path]:
    base = pathlib.Path(os.environ.get("ANSIBLE_LOG_PATH") or pathlib.Path.home() / ".nos" / "ansible.log")
    rotated = [p for p in base.parent.glob(base.name + ".*") if re.fullmatch(r"\.\d+(\.gz)?", p.name[len(base.name):])]
    rotated.sort(key=lambda p: -int(p.name[len(base.name):].split(".")[1]))  # oldest first
    return rotated + ([base] if base.exists() else [])


def _lines(path: pathlib.Path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        yield from fh


def collect() -> dict:
    logs = _logs()
    if not logs:
        return {"unknown": "no ansible log (ANSIBLE_LOG_PATH or ~/.nos/ansible.log)", "runs": []}
    runs, open_runs, in_recap, matched = [], {}, {}, False
    try:
        for path in logs:
            for raw in _lines(path):
                m = LINE.match(raw.rstrip("\n"))
                if not m:
                    continue
                matched = True
                at, pid, msg = m[1], m[2], m[3]
                run = open_runs.setdefault(pid, {"pid": int(pid), "started": at})
                if msg.startswith(("PLAY [", "TASK [")):
                    run["played"] = True
                if msg.startswith("PLAY RECAP"):
                    run.update(ended=at, **{k: 0 for k in FIELDS})
                    in_recap[pid] = run
                    continue
                h = HOST.match(msg)
                if h and pid in in_recap:
                    for k, v in zip(FIELDS, h.groups()):
                        run[k] += int(v)
                    continue
                if pid in in_recap:  # the recap block ended: close this run, the pid may come back
                    runs.append(open_runs.pop(pid))  # a recap implies plays ran
                    del in_recap[pid]
                    open_runs.setdefault(pid, {"pid": int(pid), "started": at})
    except OSError as e:
        return {"unknown": f"cannot read the ansible log: {e.strerror}", "runs": []}
    if not matched:  # a log in a shape this reader does not know is not "no converges"
        return {"unknown": "no ansible line in the log matched `<date> p=<pid> u=<user> n=ansible LEVEL| …`", "runs": []}
    # with a recap (the log ended inside it) or none; a pid that ran no play (syntax-check, lint) is no converge
    runs += [r for r in open_runs.values() if r.get("played") or "ended" in r]
    for r in runs:
        r.pop("played", None)
        r["recap"] = "ended" in r
        if r["recap"]:
            fmt = "%Y-%m-%d %H:%M:%S"
            r["duration_s"] = int((datetime.strptime(r["ended"], fmt) - datetime.strptime(r["started"], fmt)).total_seconds())
    runs.sort(key=lambda r: r.get("ended", r["started"]), reverse=True)
    return {"runs": runs}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--last", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    rep = collect()
    rep["runs"] = rep["runs"][: a.last]
    if a.json:
        print(json.dumps(rep, indent=2))
    elif "unknown" in rep:
        print(f"UNKNOWN: {rep['unknown']}")
    else:
        for r in rep["runs"]:
            if r["recap"]:
                d = r["duration_s"]
                nums = "  ".join(f"{k}={r[k]}" for k in FIELDS)
                print(f"{r['ended'][:16]}  p={r['pid']:<6} {nums}  {d // 60}m{d % 60:02d}s")
            else:
                print(f"{r['started'][:16]}  p={r['pid']:<6} no recap (killed or still running)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

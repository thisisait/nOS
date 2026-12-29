#!/usr/bin/env python3
"""chronos → KEAP DataTables chronos-pivot and chronos-story: a mirror, so Iris can read the timeline.

The consumer's half of the contract files/anatomy/contracts/chronos-keap.yml. Asks the chronos container for its rows
(`node server/digest.ts`, in the container: the app's API needs an identity from Traefik), reads the tables through
KEAP's human door as efferent.py does, writes the rows that differ and deletes the rows chronos no longer has (erased,
regrouped under another story, older than three years). No cursor: the whole set each run, about 6 MB. Stdlib.

  tools/chronos-dtt.py              # dry run: what would be written and deleted
  tools/chronos-dtt.py --absorb     # do it
  tools/chronos-dtt.py --self-check
  tools/chronos-dtt.py --watch      # exit 1 when chronos reports a lasting problem (Wing then says "job failing")

Idle (exit 0) when there is no chronos container; --watch reports one that exists but does not run.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

CONTAINER = os.environ.get("CHRONOS_CONTAINER", "chronos")
# pivots are written before the stories that point at them, and deleted after
TABLES = (("chronos-pivot", "pivots"), ("chronos-story", "stories"))
CONTRACT_VERSION = 1  # files/anatomy/contracts/chronos-keap.yml; held equal by its gate


def plan(want: list[dict], have: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """Rows to write (new, or any column differs) and slugs to delete (in KEAP, no longer in chronos)."""
    writes = [r for r in want if {k: have.get(r["slug"], {}).get(k) for k in r} != r]
    return writes, sorted(set(have) - {r["slug"] for r in want})


def running() -> bool | None:
    """True, False (there but stopped), or None (no such container)."""
    up = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER], capture_output=True, text=True)
    return None if up.returncode else up.stdout.strip() == "true"


def watch() -> int:
    """chronos's own account of what has been wrong for hours (server/watch.ts), passed on with its exit code."""
    state = running()
    if state is None:
        print(f"no {CONTAINER} container — nothing to watch")
        return 0
    if not state:
        print(f"{CONTAINER} is not running")
        return 1
    out = subprocess.run(["docker", "exec", CONTAINER, "node", "server/watch.ts"], capture_output=True, text=True, timeout=120)
    print((out.stdout + out.stderr).strip())
    return out.returncode


def chronos_rows() -> dict | None:
    if not running():
        return None
    out = subprocess.run(["docker", "exec", CONTAINER, "node", "server/digest.ts"], capture_output=True, text=True, timeout=300, check=True)
    return json.loads(out.stdout)


def _req(method: str, path: str, body=None):
    import keap_api  # type: ignore  # the live door: imported only when used, so --self-check needs nothing
    r = urllib.request.Request(f"{keap_api.human_base()}{path}", data=json.dumps(body).encode() if body is not None else None,
                               headers={**keap_api.human_headers(), "content-type": "application/json"}, method=method)
    with urllib.request.urlopen(r, timeout=30) as x:
        return json.loads(x.read() or b"{}")


def keap_rows(table: str) -> dict[str, dict]:
    import keap_api  # type: ignore
    got = keap_api.paged(lambda p: _req("GET", p), f"/api/tables/{urllib.parse.quote(table, safe='')}/rows")
    return {r["id"]: r.get("values") or {} for r in got["data"]["rows"]}


def self_check() -> None:
    a = {"slug": "a", "title": "A", "causes": [{"slug": "b"}]}
    b = {"slug": "b", "title": "B", "causes": []}
    assert plan([a, b], {"a": dict(a), "b": dict(b)}) == ([], [])
    assert plan([a, b], {"a": {**a, "title": "old"}, "b": dict(b)}) == ([a], [])
    assert plan([a, b], {"a": dict(a)}) == ([b], [])
    assert plan([a], {"a": dict(a), "b": dict(b), "c": {}}) == ([], ["b", "c"])
    print("self-check ok")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--absorb", action="store_true", help="write and delete in live KEAP (otherwise a dry run)")
    p.add_argument("--self-check", action="store_true")
    p.add_argument("--watch", action="store_true", help="report chronos's lasting problems (exit 1), write nothing")
    p.add_argument("--force", action="store_true", help="with --absorb: delete even more than a fifth of a table")
    args = p.parse_args(argv)
    if args.watch:
        return watch()
    if args.self_check:
        self_check()
        return 0
    data = chronos_rows()
    if data is None:
        print(f"{CONTAINER} is not running — nothing to mirror", file=sys.stderr)
        return 0
    # chronos emits its contract_version since 0.17.4; an older one says nothing and is refused too
    if data.get("contract_version") != CONTRACT_VERSION:
        print(f"{CONTAINER} speaks contract {data.get('contract_version')}, this mirror {CONTRACT_VERSION}: refused", file=sys.stderr)
        return 1
    import keap_api  # type: ignore
    have = {t: keap_rows(t) for t, _ in TABLES}
    plans = {t: plan(data[k], have[t]) for t, k in TABLES}
    for t, (writes, deletes) in plans.items():
        print(f"{t}: {len(writes)} to write, {len(deletes)} to delete{'' if args.absorb else '  (DRY)'}", file=sys.stderr)
    if not args.absorb:
        return 0
    # An empty or truncated digest (a fresh chronos volume before a restore) would erase the mirror: refuse a run
    # that deletes more than a fifth of a table unless --force says the operator means it (review 2026-12-11).
    for t, (_, deletes) in plans.items():
        held = len(have[t])
        if deletes and len(deletes) > max(20, held // 5) and not args.force:
            print(f"{t}: {len(deletes)} of {held} rows would be deleted; refused without --force", file=sys.stderr)
            return 1
    # one refused row must not keep the rest, above all the deletes (erasures), from KEAP: go on, exit 1 at the end
    failed = 0
    def attempt(what: str, fn) -> None:
        nonlocal failed
        try:
            fn()
        except Exception as e:  # noqa: BLE001  HTTP error, timeout: reported and counted, the run goes on
            failed += 1
            print(f"{what}: {e}", file=sys.stderr)
    for t, (writes, _) in plans.items():
        for row in writes:
            attempt(f"write {t}/{row['slug']}", lambda t=t, row=row: _req("POST", f"/api/tables/{urllib.parse.quote(t, safe='')}/rows", {"id": row["slug"], "values": row}))
    for t, (_, deletes) in reversed(plans.items()):
        for slug in deletes:
            attempt(f"delete {t}/{slug}", lambda t=t, slug=slug: keap_api.delete_row(t, slug))
    if failed:
        print(f"{failed} rows failed", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

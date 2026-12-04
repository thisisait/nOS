#!/usr/bin/env python3
"""What the last estate e2e run (tests/e2e/estate) said, read back from its record.

The suite's conftest appends one JSON line per probe to ~/.nos/e2e/results.jsonl
(NOS_E2E_RESULTS overrides the path). This reader summarises the LAST run_id in
that file: counts per outcome, the failing nodeids, how old it is. Red: any
failure, or a last run older than 7 days. No file = UNKNOWN, never green.

Reads only. Exit 0 always.

--rows: per roadmap row a test proves (the "proves" key), the verdict that may ship it — the
newest FINISHED (e2e_end line) FULL attended run whose last finished converge (state.yml last_run, stamped in post_tasks)
started after the estate clone moved (its e2e_run header):
passed only if every bound test passed there, every runtime it runs (its `runs`, else the whole
roster) ran a ref that contains the row's commit (header `deployed`, tools/nos_deployed.py;
operator 2026-12-03), and no later run failed one; one fail = failed; a skip, no line or a
runtime on an older ref = not run, with the `nos --tags` that is missing.
The commit: --contains <sha> (the integrator's batch head), else both the newest commit that touched
the journey's file and the newest whose message names the row, at the run's ref.
Beside it the newest run of any kind ("last"), so a later regression shows.

Usage:
    tools/e2e-status.py            # table
    tools/e2e-status.py --json
    tools/e2e-status.py --rows [--json] [--contains <sha>]
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

STALE_DAYS = 7
REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import nos_deployed  # noqa: E402


def _path() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOS_E2E_RESULTS")
                        or pathlib.Path.home() / ".nos" / "e2e" / "results.jsonl")


def collect(now: datetime | None = None) -> dict:
    now = now or datetime.now(tz=timezone.utc)
    path = _path()
    report: dict = {"sources_missing": [], "path": str(path)}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        report["sources_missing"].append(f"{path} ({exc.strerror or exc})")
        return report
    rows = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("type") == "e2e_result" and r.get("run_id"):
            rows.append(r)
    if not rows:
        report["sources_missing"].append(f"{path} (no e2e_result rows)")
        return report
    run_id = rows[-1]["run_id"]
    last = [r for r in rows if r["run_id"] == run_id]
    ts = max(r.get("ts") or "" for r in last)
    try:
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        when = None
    report.update({
        "run_id": run_id, "ts": ts, "total": len(last),
        "counts": dict(Counter(r.get("outcome", "?") for r in last)),
        "failed": [r["nodeid"] for r in last if r.get("outcome") == "failed"],
        "age_days": (now - when).days if when else None,
        "stale": when is None or when < now - timedelta(days=STALE_DAYS),
    })
    return report


def _when(ts: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


def _verdict(lines: list[dict]) -> dict:
    fails = [r for r in lines if r.get("outcome") == "failed"]
    if fails:
        return {"verdict": "failed", "why": [f"{r['nodeid']}: {r.get('reason', '')}" for r in fails]}
    if lines and all(r.get("outcome") == "passed" for r in lines):
        return {"verdict": "passed", "why": []}
    return {"verdict": "not run",
            "why": [f"{r['nodeid']}: {r.get('reason', '')}" for r in lines if r.get("outcome") != "passed"]}


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=30)


def _is_ancestor(commit: str, ref: str) -> bool | None:
    """True / False, or None when this checkout does not hold one of them."""
    rc = _git("merge-base", "--is-ancestor", commit, ref).returncode
    return {0: True, 1: False}.get(rc)


def _journey_commit(nodeid: str, ref: str) -> str | None:
    f = "tests/e2e/" + nodeid.split("::")[0].removeprefix("playwright/")
    out = _git("log", "-1", "--format=%H", ref, "--", f).stdout.strip()
    return out or None


def _row_commit(slug: str, ref: str) -> str | None:
    """The newest commit at the run's ref whose message names the row: its fix, when the journey is older."""
    out = _git("log", "-1", "--format=%H", "--fixed-strings", f"--grep={slug}", ref, "--").stdout.strip()
    return out or None


def _stale(head: dict, lines: list[dict], contains: str | None, slug: str) -> list[str]:
    """Why a pass does not ship: a runtime it ran is not on a ref holding the commit. [] = it ships."""
    dep = head.get("deployed")
    if not isinstance(dep, dict):
        return [f"run {head.get('run_id')} predates the deployed stamp: run `nos journeys` again"]
    why = []
    for ln in lines:
        journey = _journey_commit(ln["nodeid"], head.get("ref", ""))
        if not (contains or journey):
            why.append(f"{ln['nodeid']}: no commit for it in this checkout")
            continue
        # Without --contains, the journey's file AND the newest commit whose message names this row: a journey
        # older than a fix that names its row would otherwise ship without it (review 2026-12-03). A fix that
        # names no row is not found this way; --contains is the batch-head proof.
        row = _row_commit(slug, head.get("ref", "")) if not contains else None
        commits = [contains] if contains else [journey] + ([row] if row else [])
        for rt in ["(clone)"] + (ln["runs"] if "runs" in ln else list(nos_deployed.ROSTER)):
            ref = head.get("ref") if rt == "(clone)" else nos_deployed.ref_for(dep, rt)
            have = nos_deployed.commit_of(ref) if rt != "(clone)" else ref
            if not have:
                why.append(f"{rt} reports no deployed ref ({ref or 'none'}): nos --tags {rt}")
                continue
            for commit in commits:
                if not _is_ancestor(commit, have):
                    why.append(f"{rt} at {str(ref)[:24]} lacks {commit[:9]}"
                               + (": nos update" if rt == "(clone)" else f": nos --tags {rt}"))
    return sorted(set(why))


def rows_report(contains: str | None = None) -> dict:
    path = _path()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return {"sources_missing": [f"{path} ({exc.strerror or exc})"], "rows": {}}
    heads, ends, order, bound = {}, set(), [], {}   # run_id → header; finished runs; order; slug → run_id → lines
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        rid = r.get("run_id")
        if not rid:
            continue
        if rid not in order:
            order.append(rid)
        if r.get("type") == "e2e_run":
            heads[rid] = r
        elif r.get("type") == "e2e_end":
            ends.add(rid)
        elif r.get("type") == "e2e_result":
            for slug in r.get("proves") or ():
                bound.setdefault(slug, {}).setdefault(rid, []).append(r)

    def ships(rid: str) -> bool:
        h = heads.get(rid) or {}
        conv, since = _when(h.get("converged_at")), _when(h.get("ref_since"))
        return bool(h.get("full") and h.get("trigger") == "attended" and rid in ends
                    and conv and since and conv.tzinfo and since.tzinfo and conv > since)

    # The newest eligible run OVERALL: one without this row's lines is "not run", never a
    # fall-back to an older pass.
    eligible = [rid for rid in order if ships(rid)]
    out = {}
    for slug, runs in sorted(bound.items()):
        held = [rid for rid in order if rid in runs]
        row = {"last": {"run_id": held[-1], "trigger": (heads.get(held[-1]) or {}).get("trigger", "?"),
                        **_verdict(runs[held[-1]])}}
        if eligible:
            rid = eligible[-1]
            row.update({"run_id": rid, "ref": heads[rid].get("ref", ""), **_verdict(runs.get(rid, []))})
            if rid not in runs:
                row["why"] = [f"the newest full run {rid} holds no line for it"]
            elif row["verdict"] == "passed":
                stale = _stale(heads[rid], runs[rid], contains, slug)
                if stale:
                    row.update({"verdict": "not run", "why": stale})
            # Any LATER run (filtered or nightly too) that failed it demotes the pass.
            later = [r for r in held if order.index(r) > order.index(rid)]
            failed_later = [r for r in later if _verdict(runs[r])["verdict"] == "failed"]
            if row["verdict"] == "passed" and failed_later:
                row.update({"verdict": "failed",
                            "why": [f"a later run {failed_later[-1]} failed it"] + _verdict(runs[failed_later[-1]])["why"]})
        else:
            row.update({"run_id": None, "ref": "", "verdict": "not run",
                        "why": ["no full attended run after a converge holds it"]})
        out[slug] = row
    return {"sources_missing": [], "path": str(path), "rows": out}


def print_rows(report: dict) -> None:
    if report["sources_missing"]:
        for m in report["sources_missing"]:
            print(f"e2e rows: UNKNOWN — {m} unreadable, not green")
        return
    if not report["rows"]:
        print("e2e rows: no test in the record proves a roadmap row")
    for slug, r in report["rows"].items():
        last = r["last"]
        print(f"{slug:44} {r['verdict']:8} {r['run_id'] or '-'}  ref {r['ref'][:9] or '-'}"
              f"  · last: {last['verdict']} ({last['trigger']})")
        for why in r["why"][:3]:
            print(f"    {why[:200]}")


def summary(report: dict) -> list[str]:
    """One phrase per red — red-status joins them into its line."""
    out = []
    if report.get("failed"):
        out.append(f"last e2e run {report['run_id']} had {len(report['failed'])} failure(s): "
                   + ", ".join(report["failed"][:5]) + (" …" if len(report["failed"]) > 5 else ""))
    if report.get("run_id") and report.get("stale"):
        out.append(f"last e2e run {report['run_id']} is older than {STALE_DAYS} days ({report['ts']})")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--rows", action="store_true", help="per roadmap row: the verdict that may ship it")
    ap.add_argument("--contains", help="--rows: the commit each runtime must hold (the batch head)")
    args = ap.parse_args()
    if args.rows:
        rep = rows_report(args.contains)
        if args.json:
            json.dump(rep, sys.stdout, indent=2, sort_keys=True)
            sys.stdout.write("\n")
        else:
            print_rows(rep)
        return 0
    report = collect()
    if args.json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    if report["sources_missing"]:
        for m in report["sources_missing"]:
            print(f"e2e: UNKNOWN — {m} unreadable, not green")
        return 0
    counts = ", ".join(f"{n} {k}" for k, n in sorted(report["counts"].items()))
    print(f"e2e: last run {report['run_id']} at {report['ts']} ({report['age_days']}d ago): "
          f"{report['total']} probes — {counts}")
    for n in report["failed"]:
        print(f"  FAIL  {n}")
    for line in summary(report):
        print(f"  red   {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

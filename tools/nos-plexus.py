#!/usr/bin/env python3
"""Plexus: where the batch's branches join — how did one CI run end, red by red.

`verdict` (the only verb so far; row ganglion-plexus) reads one CI run (read-only
`gh`) and classifies each job by its own conclusion, never the run's:
  green          the job succeeded
  known          it failed, and the same job failed the same way in an earlier run
                 (7 days before this run, not on the batch's branches, dev first)
  baseline_green it failed, and no earlier run matched but one passed: likely ours
  UNKNOWN        no earlier run to compare, or gh/git unreadable — never green
  not_run        cancelled
Skipped jobs (CI's own `if:`) are listed apart, not classified. Signature = failing
step + last TASK before the first fatal not followed by `...ignoring` + that fatal
line; a pytest job's signature is its set of FAILED nodeids (known = a subset).
Missed lanes = tools/test-tiers.py select() over `git diff base...head` minus the
`Bonus (<lane>)` jobs that ran. `needs_judgement` is the boolean to branch on.

Reads only. Exit 0 always.

Usage:
    tools/nos-plexus.py verdict --run 48124725875 --base 07ba006fc [--json]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
from datetime import datetime, timedelta

REPO = pathlib.Path(__file__).resolve().parents[1]
WINDOW_DAYS = 7
ANSI = re.compile(r"(?:\x1b|\^\[)\[[0-9;]*m")
STAMP = re.compile(r"^﻿?\d{4}-\d\d-\d\dT[\d:.]+Z ?")
FAILED_NODE = re.compile(r"^FAILED (\S+::\S+)")


def _gh(*args: str, raw: bool = False):
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=180, cwd=REPO)
        if r.returncode != 0:
            return None
        return r.stdout if raw else json.loads(r.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _git(*args: str) -> str | None:
    r = subprocess.run(["git", *args], capture_output=True, text=True, cwd=REPO)
    return r.stdout if r.returncode == 0 else None


def _select(changed: list[str]) -> list[str]:
    spec = importlib.util.spec_from_file_location("_nos_test_tiers", REPO / "tools" / "test-tiers.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return [e["stack"] for e in mod.select(changed)]


def signature(log: str, step: str) -> dict:
    """The job's failure, from its --log-failed text (`job<TAB>step<TAB>stamp line`)."""
    lines = [ANSI.sub("", STAMP.sub("", ln.split("\t", 2)[-1])).rstrip() for ln in log.splitlines()]
    nodes = sorted({m.group(1) for ln in lines if (m := FAILED_NODE.match(ln))})
    if nodes:
        return {"kind": "pytest", "step": step, "task": None, "nodes": nodes, "fatal": [],
                "signature": "pytest:" + " ".join(nodes)}
    task, first_task, fatal = None, None, []
    nxt = [ln for ln in lines if ln.strip()]
    for i, ln in enumerate(nxt):
        if ln.startswith("TASK ["):
            task = ln[len("TASK ["):ln.rfind("]")]
        elif ln.startswith(("fatal: [", "failed: [")) and not (i + 1 < len(nxt) and "...ignoring" in nxt[i + 1]):
            if not fatal:
                first_task = task
            if len(fatal) < 5:
                fatal.append(ln)
    kind = "ansible" if fatal else "bare"
    if not fatal:
        fatal = [ln for ln in nxt if ln.startswith("##[error]")][:1]
    return {"kind": kind, "step": step, "task": first_task, "nodes": [], "fatal": fatal,
            "signature": f"{step} | {first_task} | {fatal[0] if fatal else ''}"}


def _same(cur: dict, old: dict) -> bool:
    if cur["kind"] == "pytest":
        return old["kind"] == "pytest" and set(cur["nodes"]) <= set(old["nodes"])
    return cur["signature"] == old["signature"]


class Reader:
    """gh reads, cached: a run's jobs and a job's failure signature are read once."""

    def __init__(self):
        self.jobs, self.sigs = {}, {}

    def run_jobs(self, run_id) -> list | None:
        if run_id not in self.jobs:
            v = _gh("run", "view", str(run_id), "--json", "jobs")
            self.jobs[run_id] = None if v is None else v.get("jobs", [])
        return self.jobs[run_id]

    def sig(self, job: dict) -> dict | None:
        jid = job.get("databaseId")
        if jid not in self.sigs:
            log = _gh("run", "view", "--job", str(jid), "--log-failed", raw=True)
            step = next((s["name"] for s in job.get("steps", []) if s.get("conclusion") == "failure"), None)
            self.sigs[jid] = None if log is None else signature(log, step)
        return self.sigs[jid]


def _in_batch(cand_sha: str, base: str, head: str) -> bool | None:
    """True when every commit cand adds over base is patch-equivalent inside base..head; None = cannot tell."""
    if cand_sha == head:
        return True
    if _git("cat-file", "-e", f"{cand_sha}^{{commit}}") is None:
        return None
    ahead = _git("rev-list", f"{base}..{cand_sha}")
    if ahead is None:
        return None
    if not ahead.strip():
        return False
    rest = _git("rev-list", "--cherry-pick", "--right-only", "--no-merges", f"{head}...{cand_sha}")
    return None if rest is None else not rest.strip()


def _candidates(run: dict, base: str) -> tuple[list[dict], int]:
    """Earlier runs to compare with: dev first, then newest; a run whose batch membership is undecidable is skipped."""
    created = datetime.fromisoformat(run["createdAt"].replace("Z", "+00:00"))
    since = (created - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    runs = _gh("run", "list", "--workflow", "ci.yml", "--created", f"{since}..{created:%Y-%m-%d}",
               "--limit", "300", "--json", "databaseId,headBranch,headSha,createdAt")
    if runs is None:
        return [], -1
    runs = [r for r in runs if r["createdAt"] < run["createdAt"]]
    batch, undecided, verdicts = {run["headBranch"]}, 0, {}
    for r in runs:
        verdicts[r["databaseId"]] = m = _in_batch(r["headSha"], base, run["headSha"])
        if m:
            batch.add(r["headBranch"])  # one member run marks the whole branch, earlier heads too
    out = []
    for r in runs:
        if r["headBranch"] in batch:
            continue
        if verdicts[r["databaseId"]] is None:
            undecided += 1
        else:
            out.append(r)
    out.sort(key=lambda r: r["createdAt"], reverse=True)
    out.sort(key=lambda r: r["headBranch"] != "dev")
    return out, undecided


def classify(job: dict, reader: Reader, cands: list[dict]) -> dict:
    row = {"name": job["name"], "conclusion": job.get("conclusion"), "step": None, "task": None,
           "signature": None, "fatal": [], "class": "UNKNOWN", "baseline": None}
    concl = job.get("conclusion")
    if concl == "success":
        row["class"] = "green"
        return row
    if concl == "cancelled":
        row["class"] = "not_run"
        return row
    cur = reader.sig(job)
    if cur is None:
        row["detail"] = "job log unreadable"
        return row
    row.update(step=cur["step"], task=cur["task"], signature=cur["signature"], fatal=cur["fatal"])
    if cur["kind"] == "bare":
        # No fatal and no FAILED nodeid: `step | exit code N` would match any other red of that step.
        row["detail"] = "no fatal line or FAILED nodeid in the log; not compared"
        return row
    passed = None
    for c in cands:
        old_job = next((j for j in reader.run_jobs(c["databaseId"]) or [] if j["name"] == job["name"]), None)
        if old_job is None:
            continue
        if old_job.get("conclusion") == "success":
            passed = passed or c
        elif old_job.get("conclusion") == "failure":
            old = reader.sig(old_job)
            if old is not None and _same(cur, old):
                row.update({"class": "known", "baseline": {"run_id": c["databaseId"], "ref": c["headBranch"]}})
                return row
    if passed:
        row.update({"class": "baseline_green", "baseline": {"run_id": passed["databaseId"], "ref": passed["headBranch"]}})
    return row


def verdict(run_id: str, base: str) -> dict:
    out = {"state": "failed", "run_id": run_id, "base": base, "branch": None, "head": None,
           "jobs": [], "skipped": [], "lanes": {"expected": None, "ran": [], "missed": None},
           "needs_judgement": True, "judgements": []}
    run = _gh("run", "view", str(run_id), "--json", "headBranch,headSha,createdAt,status,jobs")
    if run is None:
        out["judgements"].append({"kind": "UNKNOWN", "ref": str(run_id), "detail": "gh run view unreadable"})
        return out
    out.update(state="completed" if run.get("status") == "completed" else "dispatched",
               branch=run["headBranch"], head=run["headSha"])
    reader = Reader()
    reader.jobs[run_id] = run.get("jobs", [])
    needs_cands = any(j.get("conclusion") not in ("success", "cancelled", "skipped") for j in run["jobs"])
    cands, undecided = _candidates(run, base) if needs_cands else ([], 0)
    if undecided < 0:
        out["judgements"].append({"kind": "UNKNOWN", "ref": "baseline", "detail": "gh run list unreadable"})
    elif undecided:
        out["baseline_skipped_runs"] = undecided
    for job in sorted(run["jobs"], key=lambda j: j["name"]):
        if job.get("conclusion") == "skipped":
            out["skipped"].append(job["name"])
            continue
        row = classify(job, reader, cands)
        out["jobs"].append(row)
        if row["class"] in ("UNKNOWN", "baseline_green", "not_run"):
            out["judgements"].append({"kind": row["class"], "ref": row["name"],
                                      "detail": row.get("detail") or row["signature"] or row["conclusion"]})
    out["lanes"]["ran"] = sorted(j["name"][len("Bonus ("):-1] for j in run["jobs"]
                                 if j["name"].startswith("Bonus (") and j.get("conclusion") in ("success", "failure"))
    diff = _git("diff", "--name-only", f"{base}...{run['headSha']}")
    if diff is None:
        out["judgements"].append({"kind": "UNKNOWN", "ref": "lanes", "detail": f"git diff {base}...head unreadable (fetch the head?)"})
    else:
        expected = _select(diff.splitlines())
        out["lanes"].update(expected=expected, missed=sorted(set(expected) - set(out["lanes"]["ran"])))
        out["judgements"] += [{"kind": "missed_lane", "ref": n, "detail": "selected by the diff, no Bonus job ran"}
                              for n in out["lanes"]["missed"]]
    out["needs_judgement"] = bool(out["judgements"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    v = sub.add_parser("verdict", help="classify one CI run's jobs and missed lanes (read-only)")
    v.add_argument("--run", required=True)
    v.add_argument("--base", required=True, help="the ref the batch was assembled on")
    v.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        rep = verdict(a.run, a.base)
    except Exception as e:  # a reader exits 0 with UNKNOWN, never a traceback
        rep = {"state": "failed", "run_id": a.run, "base": a.base, "branch": None, "head": None, "jobs": [],
               "skipped": [], "lanes": {"expected": None, "ran": [], "missed": None}, "needs_judgement": True,
               "judgements": [{"kind": "UNKNOWN", "ref": str(a.run), "detail": f"{type(e).__name__}: {e}"}]}
    if a.json:
        print(json.dumps(rep, indent=1))
        return 0
    print(f"run {rep['run_id']} on {rep['branch']} ({rep['state']}); base {rep['base']}")
    for j in rep["jobs"]:
        b = f"  via {j['baseline']['run_id']} ({j['baseline']['ref']})" if j["baseline"] else ""
        print(f"  {j['class']:<15} {j['name']}{b}")
        if j["class"] not in ("green", "not_run") and j["task"]:
            print(f"  {'':<15}   task: {j['task']}")
    if rep["skipped"]:
        print(f"  skipped: {', '.join(rep['skipped'])}")
    ln = rep["lanes"]
    print(f"lanes expected {ln['expected']}  ran {ln['ran']}  missed {ln['missed']}")
    print(f"needs_judgement: {rep['needs_judgement']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

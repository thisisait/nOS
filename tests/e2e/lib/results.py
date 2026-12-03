"""The e2e record: one JSON line per verdict in ~/.nos/e2e/results.jsonl.

tools/e2e-status.py reads it back. Shared by the estate probes, the pytest journeys and the
Playwright lane (tools/run-journeys.sh imports its JSON here), so one run has one run id.
A test bound to a roadmap row (`@pytest.mark.proves("<slug>")`, Playwright tag
`@proves:<slug>`) adds "proves", "runs" when declared (`proves(slug, runs=("face",))`, tag
`@runs:face`: the runtimes it exercises) and, when it did not pass, "reason" — an unbound line
keeps the shape tests/anatomy/test_e2e_results_persist.py pins.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

RUN_ID = os.environ.get("NOS_E2E_RUN_ID") or (
    "e2e_" + datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
PROVES_TAG = "proves:"          # Playwright's JSON report drops the tag's "@"
RUNS_TAG = "runs:"


def _now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def results_path() -> Path | None:
    p = os.environ.get("NOS_E2E_RESULTS")
    if p == "":
        return None
    return Path(p) if p else Path.home() / ".nos" / "e2e" / "results.jsonl"


def append(row: dict) -> None:
    path = results_path()
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def line(nodeid: str, outcome: str, duration_ms: int, service, proves=(), reason: str = "",
         runs=None) -> dict:
    row = {"ts": _now(), "run_id": RUN_ID, "type": "e2e_result", "nodeid": nodeid,
           "outcome": outcome, "duration_ms": duration_ms, "service": service}
    if proves:
        row["proves"] = sorted(set(proves))
        if runs is not None:                # declared, even empty: undeclared = the whole roster
            row["runs"] = sorted(set(runs))
        if outcome != "passed":
            lines = (reason or "").strip().splitlines()
            row["reason"] = lines[0][:200] if lines else ""
    return row


def record(report, service=None) -> None:
    """pytest_runtest_logreport body: the call verdict, plus a setup/teardown that did not pass."""
    if report.when != "call" and report.outcome == "passed":
        return
    props = getattr(report, "user_properties", ())
    proves = [v for k, v in props if k == "proves"]
    runs = [rt for k, v in props if k == "runs" for rt in v] if any(k == "runs" for k, _ in props) else None
    reason = ""
    if proves and report.outcome != "passed":
        lr = getattr(report, "longrepr", None)
        crash = getattr(lr, "reprcrash", None)
        reason = lr[2] if isinstance(lr, tuple) else (crash.message if crash else str(lr or ""))
    append(line(report.nodeid, report.outcome, int(report.duration * 1000), service, proves, reason, runs))


def header(trigger: str, full: bool, ref: str, ref_since: str, converged_at: str, deployed: dict) -> None:
    """`deployed`: tools/nos_deployed.py at the start of the run, what each runtime runs."""
    append({"ts": _now(), "run_id": RUN_ID, "type": "e2e_run", "trigger": trigger, "full": full,
            "ref": ref, "ref_since": ref_since, "converged_at": converged_at, "deployed": deployed})


def end(browser_rc: str, pytest_rc: str) -> None:
    """The last line of a finished run; a run killed before it is never ship-eligible."""
    append({"ts": _now(), "run_id": RUN_ID, "type": "e2e_end",
            "browser_rc": browser_rc, "pytest_rc": pytest_rc})


def import_playwright(path: Path) -> int:
    """Copy a Playwright JSON report into the record. No report = nothing ran; returns lines written."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    n = 0

    def walk(suite):
        nonlocal n
        for spec in suite.get("specs", []):
            tags = [t.lstrip("@") for t in spec.get("tags", [])]
            proves = [t[len(PROVES_TAG):] for t in tags if t.startswith(PROVES_TAG)]
            runs = [t[len(RUNS_TAG):] for t in tags if t.startswith(RUNS_TAG)] or None
            for test in spec.get("tests", []):
                res = (test.get("results") or [{}])[-1]
                status = res.get("status", "skipped")       # failed, timedOut, interrupted → failed
                outcome = status if status in ("passed", "skipped") else "failed"
                err = (res.get("error") or {}).get("message", "")
                append(line(f"playwright/{spec.get('file', '?')}::{spec.get('title', '?')}", outcome,
                            int(res.get("duration", 0)), None, proves, err, runs))
                n += 1
        for child in suite.get("suites", []):
            walk(child)

    for s in data.get("suites", []):
        walk(s)
    return n


if __name__ == "__main__":                              # tools/run-journeys.sh calls these two
    if sys.argv[1] == "header":
        trigger, full, ref, since, conv, dep = sys.argv[2:8]
        header(trigger, full == "1", ref, since, conv, json.loads(dep or "{}"))
    elif sys.argv[1] == "end":
        end(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "playwright":
        print(import_playwright(Path(sys.argv[2])))

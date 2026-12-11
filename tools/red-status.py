#!/usr/bin/env python3
"""What is red on this estate right now.

WHY THIS EXISTS. On 2026-08-18 it took six ad-hoc SQL queries to establish
that two nightly jobs had been failing for two days. Nothing was broken about
the detection: both failures notified correctly, on the inbox AND on ntfy, the
first night. Then they went silent — by design, because the repeat-failure rule
that keeps a per-minute job from flooding the inbox also keeps a nightly job
from repeating news that still holds. The inbox meanwhile held **138 unread
rows, 68 of them CRITICAL or HIGH, the oldest 24 days old** — a number I got
wrong by a factor of eight on the first pass, by querying only the last three
days and then quoting the result as the backlog.

So the gap is not detection and it is not delivery. It is that a notification
is an EVENT and red is a STATE, and this estate had no cheap way to ask for the
state. That question has a shape the estate already uses — `estate-status.py`,
`rem-status.py`, `roadmap-status.py` — ask, do not hand-derive. This is the
same shape pointed at operational health.

WHAT IT IS NOT. It does not fix, retry, restart, stamp, or clear anything, and
it never will: half the defects this estate has paid for were a success marker
written by the code that attempted the work. A reader that could also repair
would eventually be asked to certify its own repair. Repair belongs to the
playbook and to the operator.

Every source is a file or a local SQLite read, EXCEPT the two GitHub ones
(`gh` CLI, added 2026-08-28): CI conclusions and Dependabot alerts. They earned
the exception — CI on `dev` was red for two days and the Linux wet-test had been
failing at preflight for four weeks, and both surfaced only when a human opened
a PR. Off the network they are not a state anybody can ask for. If a source is
missing it says so rather than treating absence as health, because "no data" and
"no problem" are the two readings this estate has most often confused.

Usage:
    tools/red-status.py           # every red, grouped by source
    tools/red-status.py --json    # for a caller; verdict OK/RED/UNKNOWN + why + counts on top
    tools/red-status.py --quiet   # only the count line

Exit 0 always, including when everything is red. Reporting IS its job, and it
can do that; a reader that exited non-zero on bad news would be a gate, and a
gate wired to a calendar goes red on the day upstream publishes, not on a
defect. If you want a hook, read the JSON and decide there.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))  # nos_identity, imported lazily
WING_DB = pathlib.Path.home() / "wing" / "app" / "data" / "wing.db"
#: The runtime sentinel `nos loops pause` writes. Its presence is a HOLD, not a
#: red and not a green — an operator paused the SERE agent loops on purpose.
#: Its path, and the halt's, by the one rule every reader shares (set_point_file).
# ponytail: fixed though nos_system_home is configurable; upgrade = render the path into /etc/nos.
SETTINGS_DIR = "/var/lib/nos/settings"
_SET_POINTS = {"NOS_HALT_FILE": "halt", "NOS_LOOPS_PAUSED_FILE": "loops-paused"}


def _settings_claimed() -> bool:
    up = os.path.dirname(SETTINGS_DIR)
    return os.path.isdir(SETTINGS_DIR) or os.path.isdir(up) and not os.access(up, os.X_OK)


def set_point_file(var: str) -> pathlib.Path:
    """One rule in every reader (test_set_points_resolve_one_path.py): the env var
    wins; else SETTINGS_DIR/<name> when that dir exists, or its parent bars us (a locked dir
    is not absent, test_set_point_stray_file.py); else ~/.nos/<name>."""
    base = pathlib.Path(SETTINGS_DIR) if _settings_claimed() else pathlib.Path.home() / ".nos"
    return pathlib.Path(os.environ.get(var) or base / _SET_POINTS[var])


def stray_set_points() -> list[str]:
    """A halt or pause in the path the rule did not take holds nothing anyone reads;
    a settings dir this user cannot enter made the rule fall back unseen (mini, 11-02)."""
    out, parent = [], os.path.dirname(SETTINGS_DIR)
    if os.path.isdir(parent) and not os.access(parent, os.X_OK) or \
            os.path.isdir(SETTINGS_DIR) and not os.access(SETTINGS_DIR, os.R_OK | os.X_OK):
        out.append(f"cannot reach the set-points at {SETTINGS_DIR} — a halt or loops pause there is invisible to this user")
    for var, name in _SET_POINTS.items():
        taken = set_point_file(var)
        for cand in (pathlib.Path(SETTINGS_DIR) / name, pathlib.Path.home() / ".nos" / name):
            try:
                stray = cand != taken and cand.is_file()
            except OSError:
                continue
            if stray:
                out.append(f"stray set-point {cand} — nothing reads it; the rule reads {taken} (move or remove it)")
    return out


LOOPS_PAUSED_FILE = set_point_file("NOS_LOOPS_PAUSED_FILE")
#: The exit code agent-run-lock.sh returns when the loops are paused; a pulse
#: run recorded with it is a hold, never a failure.
PAUSED_EXIT = 3
#: The exit code of a run tools/job_readiness.py HELD: the job lacks a need
#: (backend, claude CLI, tier model) and did not run. Mirrors its HOLD_EXIT.
HOLD_EXIT = 78
#: The scanner's LIVE notebook — scan-runner.sh's own target, and the only file
#: that answers "did the scan run". The git copy below is the last PROMOTION of
#: it. On 2026-09-23 they were 16 days and 9 cycles apart, and reading the git
#: one made red-status report a stopped scanner that was running that morning.
SCAN_STATE = pathlib.Path(
    os.environ.get("NOS_SECURITY_DIR", str(pathlib.Path.home() / ".nos" / "security"))
) / "scan-state.json"
#: What a fresh checkout would believe. Its lag is a real fact and a DIFFERENT
#: one — reported separately, never as the scanner's age.
SCAN_STATE_PROMOTED = REPO / "docs/llm/security/scan-state.json"
BACKUP_STATUS = pathlib.Path.home() / ".nos" / "backup-status.json"
#: Written by backup-run.sh when copy #1 is off (restic takes the dumps directly).
BACKUP_RESTIC_STATUS = pathlib.Path.home() / ".nos" / "backup-restic-status.json"
STACKS_DIR = pathlib.Path(os.environ.get("NOS_STACKS_DIR", str(pathlib.Path.home() / "stacks")))

# Backup freshness only. Job lateness is measured against each job's own
# schedule instead — see `overdue_jobs` for why a flat threshold is wrong.
STALE_AFTER = timedelta(days=2)
SCAN_STALE_AFTER = timedelta(days=3)
#: The nightly advisory patrol's report (tools/advisory-patrol.py); one day plus slack.
ADVISORY_SNAPSHOT = pathlib.Path(os.environ.get("NOS_ADVISORY_SNAPSHOT")
                                 or pathlib.Path.home() / ".nos" / "advisory" / "last.json")
ADVISORY_STALE_AFTER = timedelta(hours=36)
#: Sanctions in force (tools/nos-sanction.py); shown as holds.
SANCTIONS = pathlib.Path(os.environ.get("NOS_SANCTIONS_FILE") or pathlib.Path.home() / ".nos" / "sanctions.yml")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _age(when: datetime | None) -> str:
    if when is None:
        return "unknown age"
    delta = _now() - when
    hours = delta.total_seconds() / 3600
    if hours < 1:
        return f"{int(delta.total_seconds() / 60)} min ago"
    if hours < 48:
        return f"{hours:.0f} h ago"
    return f"{delta.days} d ago"


#: Filled by `_connect` when the ledger could only be read as a snapshot, so
#: `collect()` can say which kind of read it got instead of implying the normal
#: one. Empty string = the normal read-only path.
LEDGER_READ_NOTE = ""


def _connect() -> sqlite3.Connection | None:
    """Read-only, and None rather than an exception when that is impossible.

    Still `mode=ro` first — this tool must not be able to write even by
    accident. What changed on 2026-08-20 is the failure path: `wing.db` is WAL,
    a WAL reader needs the `-shm` index, a read-only connection may not create
    it, and Wing does not hold the database between requests. So after every
    converge this raised `unable to open database file` as an uncaught
    traceback — in the one tool whose docstring promises that a missing source
    "says so rather than treating absence as health".
    """
    global LEDGER_READ_NOTE
    import importlib.util  # noqa: PLC0415 — sibling helper, not a package

    spec = importlib.util.spec_from_file_location(
        "_ledger_open", REPO / "tools" / "_ledger_open.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conn, how = mod.open_ledger_ro(WING_DB)
    LEDGER_READ_NOTE = how
    return conn


def failing_jobs(conn: sqlite3.Connection) -> list[dict]:
    """Jobs whose MOST RECENT run failed.

    Deliberately last-run rather than any-run-this-week: a job that failed on
    Tuesday and has passed since is history, and history belongs in the
    devlog. What this answers is "is it broken now".
    """
    # A NON-ZERO EXIT IS NOT ALWAYS A FAILURE. A job may DECLARE which codes
    # mean "I found something" — `pulse_jobs.findings_exit_codes`, honoured by
    # the plugin manifests and by `bin/reconcile-inbox.php`. This reader did not
    # know the column existed, so on 2026-08-20 it called
    # `discovery:contradiction-scan` failing for exiting 1 after doing exactly
    # its job ("filed 1 new roadmap row(s)"). Two readers disagreeing about one
    # fact is worse than either being wrong alone, and a reader that cries wolf
    # is one the operator learns to discount — which is the whole thing this
    # file was written to prevent.
    held = {r["job"] for r in paused_runs(conn)}  # the latest run said PAUSED:
    rows = conn.execute(
        """
        SELECT r.*,
               j.findings_exit_codes
          FROM pulse_runs r
          JOIN (SELECT job_id, MAX(fired_at) AS latest
                  FROM pulse_runs GROUP BY job_id) m
            ON r.job_id = m.job_id AND r.fired_at = m.latest
          LEFT JOIN pulse_jobs j ON j.id = r.job_id
         WHERE r.exit_code IS NOT NULL AND r.exit_code <> 0
           -- a retired job's last failure is history, not state (ares-verify, 2026-10-03)
           AND j.id IS NOT NULL AND j.removed_at IS NULL
         ORDER BY r.fired_at DESC
        """
    ).fetchall()
    out = []
    # ONE ROW PER JOB. Wing's PulseRepository::latestVerdicts() breaks a fired_at
    # tie (GROUP BY … HAVING MAX(run_id)); this query did not, so two runs
    # stamped the same second made the two readers of one column disagree by
    # exactly one job. `ORDER BY fired_at DESC` above puts the newest first.
    seen: set[str] = set()
    for row in rows:
        if row["job_id"] in seen:
            continue
        seen.add(row["job_id"])
        # Exit 3 is the maintenance-pause hold only when the run says PAUSED: (see
        # _PAUSE_MARK); otherwise it is the job's own code and goes through findings.
        if row["exit_code"] == HOLD_EXIT or (row["exit_code"] == PAUSED_EXIT and row["job_id"] in held):
            continue  # held_needs() / paused_runs() say these
        # Declared findings code → the job worked. Unparseable declaration is
        # NOT read as "no codes declared": that would silently restore the old
        # behaviour, so it falls through to reporting the job, which is the
        # safe direction for a reader whose job is bad news.
        declared = row["findings_exit_codes"]
        if declared:
            try:
                if int(row["exit_code"]) in {int(c) for c in json.loads(declared)}:
                    continue
            except (TypeError, ValueError):
                pass
        # stdout, then stderr: keap-lint and the IOC scan say why on stderr only, and the line read "— " (12-04).
        # r.*: stderr_tail is in Wing's schema, not in every older or hand-made wing.db (absent = empty).
        err = row["stderr_tail"] if "stderr_tail" in row.keys() else ""
        tail = [ln.strip() for ln in f"{row['stdout_tail'] or ''}\n{err or ''}".splitlines() if ln.strip()]
        # Prefer a line that says WHY over the closing banner. The banner is
        # identical every night ("=== FAILED ==="), which is exactly the line a
        # naive "last line" heuristic picks and exactly the line that carries
        # nothing — the vulnerability scan's real reason ("OAuth session
        # expired") sits two lines above it.
        reason = next(
            (ln for ln in reversed(tail)
             if any(word in ln for word in ("ERROR", "Failed", "failed:", "error:"))
             and not ln.rstrip("= ").endswith("FAILED")),
            tail[-1] if tail else "",
        )
        out.append(
            {
                "job": row["job_id"],
                "fired_at": row["fired_at"],
                "age": _age(_parse_iso(row["fired_at"])),
                "exit_code": row["exit_code"],
                "duration_ms": row["duration_ms"],
                "last_line": reason[:160],
            }
        )
    return out


#: Exit 3 is BOTH the maintenance-pause hold and some loops' findings code (vision-bench:
#: accuracy below floor, repo-check: a gate step). Measured 2026-10-25: a vision-bench
#: regression (net/payable/vat 0.000) read "loops paused" with no pause in force. A held
#: run says so in stderr ("PAUSED: ..." — pulse daemon, agent-run-lock, pulse-run-agent).
#: A table without stderr_tail (old fixtures) keeps the old reading: every 3 is a pause.
def _has_stderr(conn: sqlite3.Connection) -> bool:
    return any(c[1] == "stderr_tail" for c in conn.execute("PRAGMA table_info(pulse_runs)"))


def paused_runs(conn: sqlite3.Connection) -> list[dict]:
    """Loop runs whose most recent run was skipped by the maintenance pause.

    A HOLD, not a red: the run did not happen and that was intentional
    (agent-run-lock.sh returns PAUSED_EXIT, the runner carries it out). Kept apart
    from `failing_jobs` so a pause never reads as breakage.
    """
    if _has_stderr(conn):
        rows = conn.execute(
            """
            SELECT r.job_id, r.fired_at, r.exit_code, r.stderr_tail AS marker
              FROM pulse_runs r
              JOIN (SELECT job_id, MAX(fired_at) AS latest
                      FROM pulse_runs GROUP BY job_id) m
                ON r.job_id = m.job_id AND r.fired_at = m.latest
             WHERE r.exit_code = 3
             ORDER BY r.fired_at DESC
            """
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT r.job_id, r.fired_at, r.exit_code, 'PAUSED:' AS marker
              FROM pulse_runs r
              JOIN (SELECT job_id, MAX(fired_at) AS latest
                      FROM pulse_runs GROUP BY job_id) m
                ON r.job_id = m.job_id AND r.fired_at = m.latest
             WHERE r.exit_code = 3
             ORDER BY r.fired_at DESC
            """
        ).fetchall()
    rows = [r for r in rows if "PAUSED:" in (r["marker"] or "")]
    seen: set[str] = set()
    out = []
    for row in rows:
        if row["job_id"] in seen:
            continue
        seen.add(row["job_id"])
        out.append({
            "job": row["job_id"],
            "fired_at": row["fired_at"],
            "age": _age(_parse_iso(row["fired_at"])),
            "why": "emergency halt" if "emergency halt" in (row["marker"] or "") else "loops paused (maintenance)",
        })
    return out


def held_needs(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """need -> the jobs whose most recent run was HELD for it (exit HOLD_EXIT).

    One missing need holds many jobs; grouping by the judge's own `HELD:` line
    makes it one line to act on instead of N failures (client deploy 2026-10-09:
    eight failing jobs, three needs). A held run without a HELD line is still
    reported, under a need that says so.
    """
    rows = conn.execute(
        """
        SELECT r.job_id, r.stdout_tail
          FROM pulse_runs r
          JOIN (SELECT job_id, MAX(fired_at) AS latest
                  FROM pulse_runs GROUP BY job_id) m
            ON r.job_id = m.job_id AND r.fired_at = m.latest
          LEFT JOIN pulse_jobs j ON j.id = r.job_id
         WHERE r.exit_code = ? AND j.id IS NOT NULL AND j.removed_at IS NULL
         ORDER BY r.job_id
        """, (HOLD_EXIT,)).fetchall()
    out: dict[str, list[str]] = {}
    seen: set[str] = set()
    for row in rows:
        if row["job_id"] in seen:
            continue
        seen.add(row["job_id"])
        needs = [ln.strip()[len("HELD: "):] for ln in (row["stdout_tail"] or "").splitlines()
                 if ln.strip().startswith("HELD: ")] or ["held, need not recorded"]
        for need in dict.fromkeys(needs):
            out.setdefault(need, []).append(row["job_id"])
    return out


def loops_paused() -> dict | None:
    """The maintenance-pause sentinel, or None when the loops are running.

    None is the healthy default here, NOT an unreadable source — so collect()
    stores it directly and never files it under sources_missing. The sentinel is
    a few `key: value` lines written by `nos loops pause` (since + optional
    reason).
    """
    if not LOOPS_PAUSED_FILE.is_file():
        return None
    raw = LOOPS_PAUSED_FILE.read_text(encoding="utf-8", errors="replace")
    reason, since = "", None
    for line in raw.splitlines():
        if line.startswith("reason:"):
            reason = line[len("reason:"):].strip()
        elif line.startswith("since:"):
            since = line[len("since:"):].strip()
    return {"paused": True, "reason": reason, "since": since,
            "age": _age(_parse_iso(since))}


def overdue_jobs(conn: sqlite3.Connection) -> list[dict]:
    """Jobs that were due and did not fire.

    This is the failure mode a red list would otherwise miss entirely: nothing
    failed, because nothing ran.

    MEASURED THE HARD WAY, 2026-08-18. The first version of this asked "has it
    fired in the last two days" and duly reported `conductor:self-test-001` and
    `backup:backup-restore-drill` as red. Both are WEEKLY (`0 4 * * 0`), both
    fired on Sunday exactly as scheduled, and neither was due again for five
    days. A flat threshold cannot tell a stopped job from a job with a longer
    period, and a red list that cries twice a week about healthy jobs is a red
    list nobody finishes reading — which is the very failure this tool exists
    to fix, reintroduced by the tool.

    So the question is asked against the schedule the estate itself computed:
    `next_fire_at` in the past means it was due and did not go. Paused jobs are
    excluded — parked is not red, and the pause carries an operator's reason.
    """
    rows = conn.execute(
        """
        SELECT id, schedule, next_fire_at, last_fired_at, paused_reason
          FROM pulse_jobs
         WHERE paused = 0 AND next_fire_at IS NOT NULL
        """
    ).fetchall()
    now = _now()
    out = []
    for row in rows:
        due = _parse_iso(row["next_fire_at"])
        # a small grace: the daemon fires on a tick, and jobs carry jitter
        if due is None or due > now - timedelta(minutes=90):
            continue
        out.append(
            {
                "job": row["id"],
                "schedule": row["schedule"],
                "due_at": row["next_fire_at"],
                "overdue_by": _age(due).replace(" ago", ""),
                "last_fired": row["last_fired_at"],
            }
        )
    return sorted(out, key=lambda item: item["due_at"])


REGISTRY = REPO / "state" / "immune" / "indicators.yml"


def heartbeats(path: pathlib.Path = REGISTRY) -> dict[str, dict] | None:
    """{cell: {every_hours, last_report}} from the immune registry; None (UNKNOWN) if unreadable or malformed."""
    import yaml  # noqa: PLC0415

    try:
        cells = yaml.safe_load(path.read_text(encoding="utf-8"))["indicators"]
        beats = {k: v["heartbeat"] for k, v in cells.items() if isinstance(v["heartbeat"], dict)}
        if not all(int(hb["every_hours"]) > 0 and hb["last_report"].startswith("pulse:") for hb in beats.values()):
            return None
        return beats
    except Exception:  # noqa: BLE001 — absent or malformed is the same answer: cannot ask
        return None


def silent_cells(conn: sqlite3.Connection, beats: dict[str, dict]) -> list[dict]:
    """Immune cells whose last Pulse run is older than their heartbeat (ssot/doctrine/immune-system.md §4.1).
    Not installed (no job, or one soft-deleted by plugin removal) is absent, not silent;
    a paused one is held_cells()'s line, not hidden."""
    jobs = {r["id"]: r["created_at"] for r in conn.execute(
        "SELECT id, created_at FROM pulse_jobs WHERE paused = 0 AND removed_at IS NULL")}
    out = []
    for cell, hb in sorted(beats.items()):
        job = hb["last_report"].removeprefix("pulse:")
        if job not in jobs:
            continue
        last = conn.execute("SELECT MAX(fired_at) FROM pulse_runs WHERE job_id = ?", (job,)).fetchone()[0]
        since = _parse_iso(last) or _parse_iso(jobs[job])  # never ran: count from its birth
        if since is None or since < _now() - timedelta(hours=int(hb["every_hours"])):
            out.append({"cell": cell, "job": job, "every_hours": int(hb["every_hours"]), "last_report": last,
                        "age": _age(_parse_iso(last)) if last else "never"})
    return out


def held_cells(conn: sqlite3.Connection, beats: dict[str, dict]) -> list[dict]:
    """Immune cells whose Pulse job is paused: a stopped cell, named with the pause's reason."""
    jobs = {r["id"]: r["paused_reason"] for r in conn.execute(
        "SELECT id, paused_reason FROM pulse_jobs WHERE paused != 0 AND removed_at IS NULL")}
    return [{"cell": cell, "reason": jobs[hb["last_report"].removeprefix("pulse:")] or "no reason given"}
            for cell, hb in sorted(beats.items()) if hb["last_report"].removeprefix("pulse:") in jobs]


#: The two pulse.run holders provision-token.php allows: the Python daemon's bearer and the medulla's.
SCHEDULERS = ("ansible-provisioned", "medulla")


def schedulers(conn: sqlite3.Connection) -> dict | None:
    """Who fired each job in the last 24 h, from pulse_runs.actor_id (the spec's two_schedulers()).
    `both` is red: pulse_medulla_jobs splits the jobs, so one fired by each was fired twice.
    None when pulse_runs has no actor_id column (UNKNOWN, not calm)."""
    if not any(c[1] == "actor_id" for c in conn.execute("PRAGMA table_info(pulse_runs)")):
        return None
    since = (_now() - timedelta(hours=24)).isoformat(timespec="seconds")
    runs: dict[str, dict[str, list[str]]] = {}
    for job, actor, at in conn.execute(
            "SELECT job_id, actor_id, fired_at FROM pulse_runs WHERE fired_at >= ? AND actor_id IN (?, ?, ?, ?)",
            (since, *SCHEDULERS, *(f"organ:{s}" for s in SCHEDULERS))):  # the daemon's row records its principal
        runs.setdefault(job, {}).setdefault(actor.removeprefix("organ:"), []).append(at)
    # A handover (Python, then the split moves the job, then the medulla) is not twice; a Python run
    # after the medulla's first one is (live 2026-10-25: 16:22 Python, 20:20 medulla read as "both").
    both, handed = [], []
    for job, by in runs.items():
        if "medulla" in by and "ansible-provisioned" in by:
            (both if max(by["ansible-provisioned"]) > min(by["medulla"]) else handed).append(job)
    return {"both": sorted(both), "handed": sorted(handed),
            "medulla": sorted(j for j, by in runs.items() if "medulla" in by)}


def judge_pulse(res: tuple[int, str] | None, src: str) -> dict:
    """(rc, stdout) of the service-manager probe -> running True/False/None (UNKNOWN)."""
    if res is None:
        return {"running": None, "how": f"{src} unavailable"}
    rc, out = res
    if rc != 0:
        return {"running": False, "how": f"{src}: not loaded (rc {rc})"}
    if "pid =" not in out and "active" not in out.split():
        return {"running": False, "how": f"{src}: loaded, no process"}
    return {"running": True, "how": src}


def pulse_daemon() -> dict:
    """Is the Pulse daemon loaded? Its label is the manifest row's launchd_label."""
    try:
        import nos_identity  # noqa: PLC0415
        label = next(r["launchd_label"] for r in nos_identity.services() if r["id"] == "pulse")
    except Exception:  # noqa: BLE001
        return judge_pulse(None, "state/manifest.yml pulse row")
    # launchd or systemd --user, by platform fact: tools/nos_host.py asks.
    import nos_host  # noqa: PLC0415
    st = nos_host.service_state(label)
    if st is None:
        return judge_pulse(None, f"service manager ({nos_host.SYSTEM}) for {label}")
    if not st["loaded"]:
        return {"running": False, "how": f"{st['source']}: {st['detail']}"}
    if not st["running"]:
        return {"running": False, "how": f"{st['source']}: loaded, no process ({st['detail']})"}
    return {"running": True, "how": st["source"]}


def medulla_scheduler() -> dict | None:
    """The medulla's half of the split (the pulse row's launchd_helpers): {label, loaded, running, detail}; None =
    UNKNOWN. Not loaded is calm (medulla-pulse.yml removes it with an empty set); loaded with no process is the
    2026-11-27 failure (launchd exit 78 for 14 h, seen only as overdue jobs)."""
    try:
        import nos_identity  # noqa: PLC0415
        label = next(r for r in nos_identity.services() if r["id"] == "pulse")["launchd_helpers"][0]
    except Exception:  # noqa: BLE001
        return None
    import nos_host  # noqa: PLC0415
    st = nos_host.service_state(label)
    if st is None:
        return None
    try:  # not loaded is calm only while nothing is declared for it (review 11-28b #4)
        declared = len(nos_identity.resolved(["pulse_medulla_jobs"]).get("pulse_medulla_jobs") or [])
    except Exception:  # noqa: BLE001 — unreadable: stay calm as before
        declared = 0
    return {"label": label, "declared": declared, "refused": _due_feed_refused(),
            **{k: st[k] for k in ("loaded", "running", "detail")}}


def _due_feed_refused(now: float | None = None) -> bool:
    """Wing answers 401 to the medulla's due feed NOW: the log's last line says so and it was written in the
    last 5 min (it ticks every 30 s; the lines carry no time). 2026-11-15..18: a stale token row after a
    blank silenced its jobs for 3 days, seen only as overdue (row medulla-token-stale-after-blank).
    macOS only: the Linux unit logs to the journal, so there this reads calm (no file), never red."""
    log = pathlib.Path.home() / "pulse" / "log" / "medulla-pulse.err.log"   # pulse_log_dir = ~/pulse/log (pazny.pulse)
    try:
        age = (now or datetime.now().timestamp()) - log.stat().st_mtime
        last = log.read_bytes()[-4096:].decode("utf-8", "replace").strip().splitlines()[-1:]
    except (OSError, IndexError):
        return False
    return age < 300 and bool(last) and "answered 401 to the due feed" in last[0]


def _queue_pending() -> dict[str, int] | None:
    """Pending counts by severity, read to re-decide a `security-drift` claim (`_still_holds`): the LIVE
    notebook joined with dispositions.json (nos_security.load_queue_items), the queue rem-status shows.
    The git copy without the join counted 5 critical / 27 high against 0 / 10 (2026-11-22). None if unreadable."""
    import importlib.util  # noqa: PLC0415 — sibling module, not a package

    try:
        spec = importlib.util.spec_from_file_location("_nos_security", REPO / "tools" / "nos_security.py")
        sec = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sec)
        items = sec.load_queue_items()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if items is None:
        return None
    counts: dict[str, int] = {}
    for item in items:
        if item.get("status") == "pending":
            sev = str(item.get("severity", "")).lower()
            counts[sev] = counts.get(sev, 0) + 1
    return counts


def _still_holds(row: sqlite3.Row, conn: sqlite3.Connection | None = None) -> bool | None:
    """Does this notification's own claim still hold?

    A notification is an EVENT and red is a STATE — the sentence this whole
    file exists for. The inbox is where that distinction was never applied:
    every one of the four unread CRITICAL security-drift rows was TRUE when
    sent (on 2026-08-22 there really were 11 pending HIGH; they were closed
    that afternoon) and every one of them is now false. Counting them as red
    makes this reader do the thing it was built to stop — generate a red from
    a stale event.

    Re-evaluation is only possible where the emitter recorded a MEASURABLE
    claim. `security-drift` records `{"pending_critical": "1", ...}`, which is
    a count of rows in a file this reader may open. Where the claim is prose,
    or the source is a daemon this reader must not touch, the honest answer is
    None — unknown, never "cleared".
    """
    origin = (row["origin_plugin"] or row["origin_agent"] or "").strip()
    try:
        meta = json.loads(row["metadata_json"] or "{}")
    except ValueError:
        return None
    if not isinstance(meta, dict) or not meta:
        return None

    if origin == "security-drift":
        now = _queue_pending()
        if now is None:
            return None
        for key, sev in (("pending_critical", "critical"), ("pending_high", "high")):
            try:
                claimed = int(meta[key])
            except (KeyError, TypeError, ValueError):
                continue
            # Still red if the estate has AT LEAST as many as were reported.
            # Fewer means the specific alarm was answered; more is a new
            # problem that will have raised its own notification.
            if claimed and now.get(sev, 0) >= claimed:
                return True
        return False
    # A run failure is decided by its host's later green outcome (same
    # supersede_key; only an unscoped converge sends one). No green row is not
    # proof of red. KEYLESS BACKLOG (pre-key rows name no host): any later
    # keyed green answers them — the one rule that crosses hosts.
    if conn is not None and str(row["title"] or "").startswith("Playbook run failed"):
        key = row["supersede_key"] or ""
        later = conn.execute(
            """
            SELECT 1 FROM notifications
             WHERE origin_plugin = 'playbook-run' AND severity = 'info'
               AND supersede_key LIKE 'playbook-run:%'
               AND (? = '' OR supersede_key = ?)
               AND created_at > ?
             LIMIT 1
            """, (key, key, row["created_at"])).fetchone()
        return False if later else None
    return None


def _notifications_have_supersede(conn: sqlite3.Connection) -> bool:
    """The supersede columns arrive via init-db.php's ALTER sweep, which runs
    on a converge. This reader must work on a host that has not had one yet —
    and must not silently report a DIFFERENT number there without saying so.

    The PRAGMA is spelled as a LITERAL, and the two queries below are written
    out twice rather than built from a fragment, because
    `test_the_red_reader_only_reads.py` requires every executed statement to be
    a visible constant. That rule cost this duplication and is worth it: it is
    what lets a gate prove the reader cannot write."""
    try:
        return any(r[1] == "superseded_at"
                   for r in conn.execute("PRAGMA table_info(notifications)"))
    except sqlite3.Error:
        return False


def unread_inbox(conn: sqlite3.Connection) -> dict:
    # A superseded row is not unread WORK: its successor already said the newer
    # version of the same thing. Excluding it here is the whole point of the
    # column — 60 of 76 unread rows on 2026-08-23 were repeating classes.
    retired = _notifications_have_supersede(conn)
    if retired:
        rows = conn.execute(
            """
            SELECT severity, COUNT(*) AS n, MIN(created_at) AS oldest
              FROM notifications
             WHERE wing_inbox_read_at IS NULL AND superseded_at IS NULL
             GROUP BY severity
            """
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT severity, COUNT(*) AS n, MIN(created_at) AS oldest
              FROM notifications WHERE wing_inbox_read_at IS NULL
             GROUP BY severity
            """
        ).fetchall()
    by_severity = {row["severity"]: row["n"] for row in rows}
    oldest = min((row["oldest"] for row in rows), default=None)
    loud = sum(by_severity.get(sev, 0) for sev in ("critical", "high"))

    # Only the loud ones are re-evaluated: they are what this reader reports,
    # and re-deciding 27 `info` rows would cost more than it tells anyone.
    # NAMING, because the two live one screen apart and mean different things:
    #   superseded  = a SUCCESSOR replaced this row (the DB column, above)
    #   provably_stale = this row's own claim was RE-DECIDED against the
    #                    queue and no longer holds (fee 26, _still_holds)
    provably_stale = 0
    unknown = 0
    loud_rows = conn.execute(
        """
        SELECT origin_plugin, origin_agent, metadata_json, title, created_at,
               supersede_key
          FROM notifications
         WHERE wing_inbox_read_at IS NULL AND superseded_at IS NULL
           AND severity IN ('critical', 'high')
        """
    ).fetchall() if retired else conn.execute(
        """
        SELECT origin_plugin, origin_agent, metadata_json, title, created_at,
               NULL AS supersede_key
          FROM notifications
         WHERE wing_inbox_read_at IS NULL AND severity IN ('critical', 'high')
        """
    ).fetchall()
    for row in loud_rows:
        verdict = _still_holds(row, conn)
        if verdict is False:
            provably_stale += 1
        elif verdict is None:
            unknown += 1

    return {
        "total": sum(by_severity.values()),
        "by_severity": by_severity,
        "critical_or_high": loud,
        "critical_or_high_provably_stale": provably_stale,
        "critical_or_high_unresolvable": unknown,
        "critical_or_high_live": loud - provably_stale,
        "supersede_column_present": retired,
        "oldest": oldest,
        "oldest_age": _age(_parse_iso(oldest)),
    }


#: An agent session opens `running` and is closed by the run that ends. If the
#: run dies between those two writes the row stays `running` for ever, and a row
#: that will never finish is byte-identical to one in progress.
#:
#: WHY THIS READER CARRIES IT, 2026-08-22. `tools/agent-status.py` already
#: flagged surveyor `ae3b3024` — open 77 hours, no process alive, a second
#: session opened 15 seconds after it — with the words "OPEN LONGER THAN THE
#: WALL CLOCK; likely orphaned". It was right and nobody saw it, because
#: CLAUDE.md tells every operator and agent to start with THIS file, and this
#: file did not carry the fact. An orphan is a STATE, and the estate's own
#: doctrine is that state belongs to the state reader; agent-status is the
#: detail view you open once you know to look.
#:
#: The ceiling is deliberately generous. `max_runtime_s` on the agent jobs is
#: 3600, so anything past four hours has outlived every legitimate run by an
#: hour and is not a slow agent.
ORPHAN_AFTER_HOURS = 4


def orphaned_sessions(conn: sqlite3.Connection) -> list[dict] | None:
    try:
        rows = conn.execute(
            """
            SELECT uuid, agent_name, started_at, trigger, model_uri
              FROM agent_sessions
             WHERE status IN ('running', 'pending') AND ended_at IS NULL
             ORDER BY started_at
            """
        ).fetchall()
    except sqlite3.Error:
        # The table is Wing's; an older schema is an UNKNOWN, never a green: None, and collect() says so.
        return None

    out: list[dict] = []
    for row in rows:
        started = _parse_iso(row["started_at"])
        if started is None:
            continue
        hours = (_now() - started).total_seconds() / 3600
        if hours < ORPHAN_AFTER_HOURS:
            continue  # still plausibly working
        out.append({
            "uuid": row["uuid"],
            "agent": row["agent_name"],
            "trigger": row["trigger"],
            "model_uri": row["model_uri"],
            "started_at": row["started_at"],
            "age": _age(started),
            "hours": round(hours, 1),
        })
    return out


def audit_chain(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute(
        """
        SELECT fired_at, exit_code, stdout_tail FROM pulse_runs
         WHERE job_id LIKE '%audit-chain-verify'
         ORDER BY fired_at DESC LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    verdict: dict = {}
    for line in reversed((row["stdout_tail"] or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                verdict = json.loads(line)
            except json.JSONDecodeError:
                pass
            break
    return {
        "checked_at": row["fired_at"],
        "age": _age(_parse_iso(row["fired_at"])),
        "exit_code": row["exit_code"],
        "ok": verdict.get("ok"),
        "unsigned": verdict.get("unsigned"),
        "checked": verdict.get("checked"),
    }


def _install_flags() -> dict | None:
    """This host's resolved install_* flags, or None (UNKNOWN) when unreadable."""
    try:
        import nos_identity  # noqa: PLC0415
        return nos_identity.install_flags()
    except Exception:  # noqa: BLE001 — UNKNOWN, never a traceback
        return None


def security_scan(flags: dict | None | bool = True) -> dict | None:
    """`flags` True = resolve this host's; None = unknown, so nothing is dropped."""
    if not SCAN_STATE.is_file():
        return None
    data = json.loads(SCAN_STATE.read_text(encoding="utf-8"))
    components = data.get("components") or {}
    if isinstance(components, list):
        components = {c.get("name"): c for c in components}
    failed = sorted(
        name for name, comp in components.items()
        if isinstance(comp, dict) and comp.get("status") == "scan_failed"
    )
    # scan_failed for a component this host never installed is not a finding.
    flags = _install_flags() if flags is True else flags
    if flags is not None:
        import nos_identity  # noqa: PLC0415
        failed = nos_identity.installed_names(failed, flags)
    last = _parse_iso(data.get("last_full_scan"))
    out = {
        "last_full_scan": data.get("last_full_scan"),
        "age": _age(last),
        "stale": last is None or last < _now() - SCAN_STALE_AFTER,
        "scan_failed": failed,
        "cycle": data.get("scan_cycle"),
    }
    # The promotion lag, as its own fact. Absent file = never promoted, which is
    # reported rather than skipped.
    if SCAN_STATE_PROMOTED.is_file():
        promoted = json.loads(SCAN_STATE_PROMOTED.read_text(encoding="utf-8"))
        pub = _parse_iso(promoted.get("last_full_scan"))
        out["promoted_cycle"] = promoted.get("scan_cycle")
        out["promoted_age"] = _age(pub)
        out["promotion_behind"] = (
            out["cycle"] is not None and out["promoted_cycle"] is not None
            and out["promoted_cycle"] < out["cycle"]
        )
    return out


def _configure_backup() -> bool | None:
    """configure_backup through the layers (config.yml wins), or None when unreadable."""
    try:
        import nos_identity  # noqa: PLC0415
        seen = nos_identity.resolve_flag("configure_backup")
        return {"true": True, "yes": True, "false": False, "no": False}.get(seen[-1][1].lower()) if seen else None
    except Exception:  # noqa: BLE001 — UNKNOWN, never a traceback
        return None


def backups() -> dict | None:
    # Copy #1 off: its backup-status.json is a leftover, the direct restic run is the truth.
    if (flags := _install_flags()) is not None:
        import nos_identity  # noqa: PLC0415
    copy1 = flags is None or nos_identity.copy1_installed(flags)
    path = BACKUP_STATUS if copy1 else BACKUP_RESTIC_STATUS
    if not copy1:
        # Rulings 2026-10-16: no backup at all is RED, and Backrest (reads copy #1's staging) is unsupported here.
        backrest = bool(flags.get("install_backrest"))
        configure = _configure_backup()
        if backrest or configure is False or (configure and not path.is_file()):
            return {"copy1": False, "absent": "backrest" if backrest else
                    "none" if configure is False else "never-ran", "failed": [], "backed_up_while_off": []}
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    sources = data.get("sources") or []
    if isinstance(sources, dict):
        sources = [{"name": k, **v} for k, v in sources.items() if isinstance(v, dict)]
    failed = [s.get("name") for s in sources if not s.get("success")]
    # A source this host never installed is no finding (an older render listed it);
    # an `off` row is: the run backed up an off service's data on purpose.
    off = {s.get("name") for s in sources if s.get("off")}
    if flags is not None:
        keep = set(nos_identity.backup_sources_installed(failed, flags)) | off
        failed = [n for n in failed if n in keep]
    stamps = [s.get("timestamp") for s in sources if isinstance(s.get("timestamp"), (int, float))]
    when = datetime.fromtimestamp(max(stamps), timezone.utc) if stamps else None
    return {
        "copy1": copy1,
        "sources": len(sources),
        "failed": failed,
        "backed_up_while_off": [s.get("name") for s in sources if s.get("off") and s.get("success")],
        "shrank": [f"{s.get('name')} {s['shrank']}" for s in sources if s.get("shrank")],
        "last_source_at": when.isoformat() if when else None,
        "age": _age(when),
        "stale": when is None or when < _now() - STALE_AFTER,
    }


def restore_drill() -> dict | None:
    """The drill's OWN verdict, which is not the same fact as its last Pulse run.

    MEASURED 2026-08-22, and it cost six days of false red. The Sunday drill
    failed once on 2026-08-16 07:38 — a 346 MB `keap-db` fetch aborted after ten
    seconds while the 74 MB `wing-db` fetch beside it took six and passed, i.e.
    transient. It was re-run BY HAND at 11:07 the same morning and passed
    (`keap-db: OK (1710/5084/365)`), and again on 2026-08-19 (`1711/5084/367`).
    `~/.nos/backup-verify.json` has said `success: true` for both artifacts ever
    since.

    `failing_jobs()` never saw any of that, because a manual run leaves no
    `pulse_runs` row: it reads the last SCHEDULED run, which is still the failure.
    For a weekly job that is up to seven days of reporting a defect that was
    repaired within four hours — and the repair is invisible precisely because
    the operator did it himself.

    The estate's own doctrine is that a success marker must be written by a
    reader rather than by the attempting code, and this file honours it: the
    drill writes its result, this reads it. What was missing is that nothing
    read the artifact at all, so the schedule was standing in for the outcome.

    NOT a replacement for `failing_jobs()`. A drill that has not run in a month
    is still a finding — hence `stale`, checked against the artifact's own
    timestamp rather than against a job row.
    """
    path = pathlib.Path.home() / ".nos" / "backup-verify.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    artifacts = data.get("artifacts") or []
    failed = [a.get("name") for a in artifacts if not a.get("success")]
    stamp = data.get("checked_at")
    when = (datetime.fromtimestamp(stamp, timezone.utc)
            if isinstance(stamp, (int, float)) else None)
    return {
        "backup_date": data.get("backup_date"),
        "artifacts": len(artifacts),
        "failed": failed,
        "checked_at": when.isoformat() if when else None,
        "age": _age(when),
        # A weekly job gets a fortnight before absence is itself the finding.
        "stale": when is None or when < _now() - timedelta(days=14),
    }


def stalled_verdicts() -> dict | None:
    """Passed loop verdicts whose patch never reached the tree.

    Added 2026-08-19, after two proposals passed every judge on 08-16 and sat
    for three days with both queue rows still `pending` and nothing saying so.
    The loop not applying is by design (ssot/doctrine/loop-contract.md
    §7 non-goal 5); the waiting being invisible is not, and invisible waiting is
    exactly the state this file was written to end.

    Delegates to `tools/loop-status.py::awaiting()` rather than re-deriving the
    join — a second implementation of "is this patch in the tree" is a second
    thing to be wrong. Returns None when that reader cannot load, so the caller
    reports UNKNOWN instead of green.
    """
    sys.path.insert(0, str(REPO / "tools"))
    try:
        import importlib.util  # noqa: PLC0415

        spec = importlib.util.spec_from_file_location(
            "_loop_status", REPO / "tools" / "loop-status.py")
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        report = mod.awaiting()
        if report.get("error"):
            return None
        return {
            "unlanded": [
                {"weakness_id": r["weakness_id"], "state": r["state"],
                 "requires_operator": bool(r.get("requires_operator")),
                 "uuid": r["uuid"][:8], "verdict_at": r["verdict_at"]}
                for r in report.get("unlanded", [])
            ],
        }
    except Exception:  # noqa: BLE001 — any failure is the same answer: cannot ask
        return None
    finally:
        sys.path.remove(str(REPO / "tools"))


def _gh(*args: str) -> list | dict | None:
    """`gh` with a short leash. Any failure is None — UNKNOWN, never green."""
    try:
        out = subprocess.run(
            ("gh", *args), capture_output=True, text=True, timeout=30, cwd=REPO)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return None


def _host_role() -> str:
    """nos_host_role as this host resolves it; unreadable reads as maintainer."""
    try:
        import nos_identity  # noqa: PLC0415
        return str(nos_identity.resolved(["nos_host_role"])["nos_host_role"] or "maintainer")
    except Exception:  # noqa: BLE001 — UNKNOWN reads as maintainer, never a traceback
        return "maintainer"


def _maintainer_host() -> bool:
    """nos_host_role is the declared fact (install_loops was not: a client keeps its loops,
    paused). Only an explicit client hides CI, so a red is never hidden on a guess (10-18)."""
    return _host_role() != "client"


def ci_runs() -> dict | None:
    """Newest run per workflow on each long-lived branch, and its conclusion.

    A run is an event; the branch's CI state is the NEWEST run per workflow.
    Older failures under a newer success are history, not red.
    """
    branches: dict[str, list[dict]] = {}
    for branch in ("dev", "master"):
        runs = _gh("run", "list", "--branch", branch, "--limit", "40",
                   "--json", "name,conclusion,status,headSha,createdAt")
        if runs is None:
            return None
        # The newest FINISHED run is the verdict: gh reports conclusion "" (not
        # None) while a run is queued or in progress, which read as red (10-05).
        runs = [r for r in runs if r.get("status") == "completed"]
        newest: dict[str, dict] = {}
        for run in runs:
            if run["name"] not in newest:
                newest[run["name"]] = run
        rows = []
        for name, r in sorted(newest.items()):
            if r["conclusion"] in ("success", "skipped"):
                continue
            # Fee 39: a state without its streak hid 46 days of red — the
            # newest run said "failure" and nothing said "×9 since 07-16".
            # The 40 runs are already fetched; walk them, no extra gh call.
            streak, since = 0, r["createdAt"]
            for older in runs:
                if older["name"] != name:
                    continue
                if older.get("conclusion") == "success":
                    break
                streak += 1
                since = older["createdAt"]
            rows.append({"workflow": name,
                         "conclusion": r["conclusion"] or r["status"],
                         "sha": (r["headSha"] or "")[:8], "at": r["createdAt"],
                         "streak": streak, "red_since": since})
        branches[branch] = rows
    return branches


#: Manifests that are test INPUT, not shipped dependencies. GitHub scans every
#: package.json it finds; state/fixtures/ holds fake repos the importer READS.
#: On 2026-09-23 they carried 33 of 39 open alerts including ALL FOUR HIGH —
#: one naming a SvelteKit bug the shell is already several versions past.
FIXTURE_MANIFEST_PREFIX = "state/fixtures/"


def dependabot() -> dict | None:
    """Open Dependabot alerts by severity — what we SHIP, fixtures counted apart."""
    alerts = _gh("api", "repos/:owner/:repo/dependabot/alerts?state=open&per_page=100",
                 "--jq", '[.[] | {sev: .security_advisory.severity, '
                         'pkg: .dependency.package.name, '
                         'manifest: .dependency.manifest_path}]')
    if alerts is None:
        return None
    ours = [a for a in alerts
            if not (a.get("manifest") or "").startswith(FIXTURE_MANIFEST_PREFIX)]
    counts: dict[str, int] = {}
    for a in ours:
        counts[a["sev"]] = counts.get(a["sev"], 0) + 1
    top = sorted({a["pkg"] for a in ours
                  if a["sev"] in ("critical", "high")})
    return {"counts": counts, "serious_packages": top,
            "fixture_alerts": len(alerts) - len(ours)}


def orphan_extensions() -> list[str] | None:
    """Override fragments whose service no fragment defines — the converge
    leaves them out of `up`; this names them. Same function as the converge."""
    if not STACKS_DIR.is_dir():
        return None
    import importlib.util  # noqa: PLC0415 — sibling helper, not a package

    spec = importlib.util.spec_from_file_location(
        "_nos_prune_guard", REPO / "filter_plugins" / "nos_prune_guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return [p for d in sorted(STACKS_DIR.iterdir()) if (d / "overrides").is_dir()
            for p in mod.stack_orphans(d)]


def advisories() -> dict | None:
    """Unjudged HIGH/CRITICAL/KEV matches from the last patrol, and its age. None = UNKNOWN."""
    import importlib.util  # noqa: PLC0415 — sibling reader, not a package

    try:
        rep = json.loads(ADVISORY_SNAPSHOT.read_text(encoding="utf-8"))
        spec = importlib.util.spec_from_file_location("_advisory", REPO / "tools" / "advisory-status.py")
        adv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adv)
        bad = adv.unjudged(rep, adv.judgements(), _now().date())
    except Exception:  # noqa: BLE001 — absent or unreadable is the same answer: cannot ask
        return None
    at = _parse_iso(rep.get("at"))
    return {"unjudged": bad, "age": _age(at), "stale": at is None or at < _now() - ADVISORY_STALE_AFTER,
            "blind": [n for n, s in rep.get("sources", {}).items() if s.get("state") == "UNKNOWN"]}


PREPUSH_LOG = pathlib.Path.home() / ".nos" / "events" / "prepush-scores.jsonl"
PREPUSH_DEFINITION = {"checker_sha256": "tools/prepush-score.py", "prompt_sha256": "tools/prepush-score.prompt.txt"}
UNREVIEWED_WINDOW = timedelta(hours=26)   # the nightly heartbeat's window


def _committed_sha256(rel: str) -> set[str]:
    """sha256 of the raw bytes of every version of `rel` committed on ANY ref (prepush-score's own _sha
    rule). A version only a deleted branch held is gone: no ref holds it, so nobody can read what ran.
    ponytail: one git show per commit touching the file, O(versions); at a few hundred, cat-file --batch."""
    commits = subprocess.run(["git", "-C", str(REPO), "log", "--all", "--format=%H", "--", rel],
                             capture_output=True, text=True, check=True, timeout=30).stdout.split()
    out = set()
    for c in commits:
        r = subprocess.run(["git", "-C", str(REPO), "show", f"{c}:{rel}"], capture_output=True, timeout=30)
        if r.returncode == 0:   # the path absent at that commit adds nothing
            out.add(hashlib.sha256(r.stdout).hexdigest())
    return out


def unreviewed_cells(log: pathlib.Path = PREPUSH_LOG) -> list[dict] | None:
    """Apoptosis, report only (row immune-apoptosis-regulator, slice 1): prepush-score runs of the last
    26 h whose checker or prompt matches NO committed version. Their scores are not evidence until the
    definition is committed. A run with a MISSING file is UNKNOWN; a malformed record is counted. A log
    never written is absent (nothing pushed here), not red; an unreadable log or no git is None."""
    if not log.exists():
        return []
    try:
        lines = log.read_text(encoding="utf-8").splitlines()
        known = {key: _committed_sha256(rel) for key, rel in PREPUSH_DEFINITION.items()}
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    since, seen, bad, judged = _now() - UNREVIEWED_WINDOW, {}, 0, 0
    for line in reversed(lines):
        try:
            rec = json.loads(line)
            ts = _parse_iso(rec["ts"])
        except (ValueError, KeyError, TypeError):
            bad += 1
            continue
        if ts is None or ts < since:
            break
        judged += 1
        for key, rel in PREPUSH_DEFINITION.items():
            sha = str(rec.get(key) or "MISSING")
            if sha in known[key]:
                continue
            row = seen.setdefault((rel, sha), {"cell": "prepush-score", "file": rel, "sha256": sha,
                                               "state": "UNKNOWN" if sha == "MISSING" else "unreviewed",
                                               "last_ts": rec["ts"], "runs": 0})
            row["runs"] += 1
    if bad and not judged:
        return None   # every recent line unreadable: cannot ask
    return list(seen.values()) + ([{"cell": "prepush-score", "unreadable": bad}] if bad else [])


def regrades() -> list[dict] | None:
    """rem-status's REGRADE rows (row rem-regrade-red-line): a pending finding the advisory report grades
    worse than the queue does. rem-status's own load + regrade, so both readers say the same. None = UNKNOWN."""
    import importlib.util  # noqa: PLC0415 — sibling reader, not a package

    try:
        spec = importlib.util.spec_from_file_location("_rem", REPO / "tools" / "rem-status.py")
        rem = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rem)
        items = rem.load()
        return None if items is None else rem.regrade(items, rem._report())
    except Exception:  # noqa: BLE001 — unreadable is the same answer as absent: cannot ask
        return None


def _digest_report() -> dict:
    import importlib.util  # noqa: PLC0415 — sibling reader, not a package

    spec = importlib.util.spec_from_file_location(
        "_digest_status", REPO / "tools" / "workload-digest-status.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.collect()


def digest_drift() -> dict | None:
    """Images that changed under a container without a converge — the record
    is the converge's, the verdict `tools/workload-digest-status.py`'s. None = UNKNOWN."""
    try:
        report = _digest_report()
    except Exception:  # noqa: BLE001 — any failure is the same answer: cannot ask
        return None
    return None if "unknown" in report else report


def _sibling(name: str) -> dict:
    """Run tools/<name>-status.py; any failure is UNKNOWN, never a traceback."""
    import importlib.util  # noqa: PLC0415 — sibling helper, not a package

    path = REPO / "tools" / f"{name}-status.py"
    try:
        spec = importlib.util.spec_from_file_location(f"_{name}", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        report = mod.collect()
        return {"items": mod.summary(report), "missing": report["sources_missing"]}
    except Exception as exc:  # noqa: BLE001 — any failure is the same answer: cannot ask
        return {"items": [], "missing": [f"{path} ({type(exc).__name__})"]}


def undeclared() -> dict:
    """launchd / ports / cron nOS never declared — tools/undeclared-status.py."""
    return _sibling("undeclared")


def santa() -> dict:
    """Santa exec telemetry vs the declared trees — tools/santa-status.py."""
    return _sibling("santa")


def e2e() -> dict:
    """The last estate e2e run: failures, or older than 7 days — tools/e2e-status.py."""
    return _sibling("e2e")


def doctrine_reviews(root: pathlib.Path = REPO / "ssot" / "doctrine") -> list[dict]:
    """Doctrine whose front matter dates its own review (last_reviewed + review_every_days) and is past it."""
    import re  # noqa: PLC0415

    out = []
    for path in sorted(root.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        head = text.split("---", 2)
        if not text.startswith("---") or len(head) < 3:
            continue
        last = re.search(r"^last_reviewed:\s*(\d{4}-\d{2}-\d{2})", head[1], re.M)
        every = re.search(r"^review_every_days:\s*(\d+)", head[1], re.M)
        if not (last and every):
            continue
        due = datetime.fromisoformat(last.group(1)).replace(tzinfo=timezone.utc) + timedelta(days=int(every.group(1)))
        if _now() > due:
            out.append({"doc": path.name, "last_reviewed": last.group(1), "due": due.date().isoformat()})
    return out


def collect() -> dict:
    report: dict = {"generated_at": _now().isoformat(), "sources_read": [], "sources_missing": [], "info": []}
    conn = _connect()
    if conn is None:
        report["sources_missing"].append(str(WING_DB))
    else:
        try:
            with conn:
                report["failing_jobs"] = failing_jobs(conn)
                report["paused_runs"] = paused_runs(conn)
                report["held_needs"] = held_needs(conn)
                report["overdue_jobs"] = overdue_jobs(conn)
                report["schedulers"] = schedulers(conn)
                report["inbox"] = unread_inbox(conn)
                report["audit_chain"] = audit_chain(conn)
                beats = heartbeats()
                if beats is None:
                    report["sources_missing"].append(f"{REGISTRY} (heartbeats: silent cells UNKNOWN)")
                else:
                    report["silent_cells"] = silent_cells(conn, beats)
                    report["held_cells"] = held_cells(conn, beats)
                orphans = orphaned_sessions(conn)
                report["orphaned_sessions"] = orphans or []
            report["sources_read"].append(str(WING_DB))
            if report["schedulers"] is None:
                report["sources_missing"].append(f"{WING_DB} pulse_runs.actor_id (who fired a job: UNKNOWN)")
            elif report["schedulers"]["medulla"]:
                report["info"].append(f"the medulla fired {len(report['schedulers']['medulla'])} job(s) in 24 h: "
                                      f"{', '.join(report['schedulers']['medulla'])} (actor medulla); declared: "
                                      "tools/estate-status.py --config pulse_medulla_jobs")
            if orphans is None:
                report["sources_missing"].append(f"{WING_DB} agent_sessions (unreadable: orphans UNKNOWN)")
        except sqlite3.Error as exc:
            # A wing.db with no schema (after a blank, before pazny.wing runs)
            # is a source the reader could not read: UNKNOWN, not a traceback.
            report["sources_missing"].append(f"{WING_DB} ({exc})")
        conn.close()

    for label, path, fn in (
        ("security_scan", SCAN_STATE, security_scan),
        ("advisories", ADVISORY_SNAPSHOT, advisories),
        ("regrades", pathlib.Path("tools/rem-status.py (queue x advisory report)"), regrades),
        ("unreviewed_cells", pathlib.Path(f"{PREPUSH_LOG} x git (every ref)"), unreviewed_cells),
        ("backups", pathlib.Path(f"{BACKUP_STATUS} (copy #1) | {BACKUP_RESTIC_STATUS} (direct)"), backups),
        ("orphan_extensions", STACKS_DIR, orphan_extensions),
        ("loop_verdicts", REPO / "tools" / "loop-status.py", stalled_verdicts),
        ("restore_drill", pathlib.Path.home() / ".nos" / "backup-verify.json", restore_drill),
        ("digest_drift", pathlib.Path("tools/workload-digest-status.py (~/.nos/workload-digests.json + docker)"),
         digest_drift),
        ("ci", pathlib.Path("gh run list"), ci_runs),
        ("dependabot", pathlib.Path("gh api dependabot/alerts"), dependabot),
    ):
        if label == "ci" and not _maintainer_host():
            report["info"].append("CI not shown: nos_host_role is client, so "
                                  "the dev/master runs are the maintainer's to act on")
            continue
        value = fn()
        if value is None:
            report["sources_missing"].append(str(path))
        else:
            report["sources_read"].append(str(path))
            report[label] = value

    und = undeclared()
    report["undeclared"] = und["items"]
    report["sources_missing"] += und["missing"]
    sa = santa()
    report["santa"] = sa["items"]
    report["sources_missing"] += sa["missing"]
    ee = e2e()
    report["e2e"] = ee["items"]
    report["sources_missing"] += ee["missing"]
    dp = _sibling("docker-pressure")
    report["docker_pressure"] = dp["items"]
    report["sources_missing"] += dp["missing"]
    cr = _sibling("crypto")  # cleartext beyond loopback, classical key exchange (row pqc-readiness)
    report["crypto"] = cr["items"]
    report["sources_missing"] += cr["missing"]
    cl = _sibling("container")  # a crash loop reads healthy between deaths (Loki, 2026-10-29)
    report["crash_loops"] = cl["items"]
    report["sources_missing"] += cl["missing"]
    hp = _sibling("host-patch")  # a fixed kernel CVE waits on a reboot nobody is told about (2026-11-03)
    report["host_patch"] = hp["items"]
    report["sources_missing"] += hp["missing"]
    report["doctrine_reviews"] = doctrine_reviews()

    report["pulse"] = pulse_daemon()
    if report["pulse"]["running"] is None:
        report["sources_missing"].append(f"Pulse daemon ({report['pulse']['how']})")
    report["medulla_pulse"] = medulla_scheduler()
    if report["medulla_pulse"] is None:
        report["sources_missing"].append("the medulla scheduler (the pulse row's launchd_helpers: state UNKNOWN)")

    # Not a red source: None means "loops running", the healthy default, so it
    # never becomes an UNKNOWN. Its presence is a HOLD, reported by hold_lines().
    report["loops_paused"] = loops_paused()
    report["stray_set_points"] = stray_set_points()
    # The emergency halt (one file, tools/nos halt): a HOLD in plain words, never silence.
    halt = set_point_file("NOS_HALT_FILE")
    try:
        report["halt"] = halt.read_text(encoding="utf-8").strip() if halt.is_file() else None
    except OSError:
        report["sources_missing"].append(str(halt))
    import yaml  # noqa: PLC0415 — only this source is YAML
    try:  # a held sanction is a HOLD like a pause: deliberate, neither red nor silent
        held = yaml.safe_load(SANCTIONS.read_text(encoding="utf-8")) if SANCTIONS.is_file() else None
        report["sanctions"] = (held or {}).get("sanctions") or {}
    except (OSError, yaml.YAMLError, AttributeError):
        report["sources_missing"].append(str(SANCTIONS))
    return report


def _rid(*parts: object) -> str:
    """A red's id part: lower case, a path reduced to its name (no $HOME), anything else to `-`; at most 120."""
    out = []
    for part in parts:
        words = [w.rsplit("/", 1)[-1] for w in str(part).split()]
        out.append(re.sub(r"[^a-z0-9._-]+", "-", "-".join(words).lower()).strip("-"))
    return ":".join(out)[:120]


def reds(report: dict, ids: list[str] | None = None) -> list[str]:
    """One line per red. The order is the order to act in. With `ids`, one id per line in the same order
    (row red-status-red-ids): `<source>[:<subject>]`, never an age, count or free text, the same on every run
    while the same thing is red; a repeated id gets `~<n>`."""
    out: list[str] = []
    seen: dict[str, int] = {}

    def add(rid: str, line: str) -> None:
        n = seen[rid] = seen.get(rid, 0) + 1
        out.append(line)
        if ids is not None:
            ids.append(rid if n == 1 else f"{rid}~{n}")

    # First: a starved VM is the cause of every timeout below it. Sibling readers' lines carry no id of their
    # own, so each takes its source's.
    for line in report.get("docker_pressure") or []:
        add("docker-pressure", line)
    for line in report.get("crash_loops") or []:
        add("crash-loop", line)
    for line in report.get("stray_set_points") or []:
        add("set-point", line)
    for line in report.get("crypto") or []:
        add("crypto", line)
    chain = report.get("audit_chain")
    chain_broken = bool(chain and chain.get("ok") is False)
    if chain_broken:
        add("audit-chain",
            f"audit chain BROKEN — {chain.get('unsigned')} unsigned of "
            f"{chain.get('checked')} (verified {chain['age']})"
        )
    for job in report.get("failing_jobs", []):
        # the verify job's failure IS the chain verdict above; printing both
        # reads as two problems
        if chain_broken and job["job"].endswith("audit-chain-verify"):
            continue
        # A JOB REPAIRED BY HAND LEAVES NO `pulse_runs` ROW. The restore drill
        # failed once on a transient fetch (2026-08-16), was re-run manually the
        # same morning and passed, and passed again on 08-19 — and this reader
        # kept calling it red for six days, because the last SCHEDULED run is
        # still the failure. The drill writes its own verdict; prefer it, and say
        # both facts rather than silently picking one.
        if job["job"].endswith("backup-restore-drill"):
            drill = report.get("restore_drill") or {}
            drill_when = _parse_iso(drill.get("checked_at"))
            job_when = _parse_iso(job.get("fired_at"))
            newer = drill_when and job_when and drill_when > job_when
            if newer and not drill.get("failed") and not drill.get("stale"):
                add(_rid("job", job["job"]),
                    f"{job['job']} last SCHEDULED run failed ({job['age']}) but the "
                    f"drill has passed since — backup-verify.json says "
                    f"{drill['artifacts']}/{drill['artifacts']} ok for backup set "
                    f"{drill.get('backup_date')} ({drill['age']}). Not red; the next "
                    f"scheduled run will clear the row."
                )
                continue
        add(_rid("job", job["job"]),
            f"{job['job']} failing rc={job['exit_code']} ({job['age']}) — {job['last_line']}"
            )
    for job in (report.get("schedulers") or {}).get("both", []):
        add(_rid("scheduler-both", job), f"{job} fired by both schedulers in 24 h (Python Pulse and the medulla) — "
                   "the split (pulse_medulla_jobs) did not hold, or a manual `medulla pulse run` fired it")
    for need, jobs in (report.get("held_needs") or {}).items():
        add(_rid("held", need), f"{len(jobs)} job(s) held: {need} — {', '.join(jobs)} "
                   "(tools/job_readiness.py)")
    scan = report.get("security_scan")
    if scan and scan.get("scan_failed"):
        add("scan-failed",
            f"security scan: {len(scan['scan_failed'])} component(s) scan_failed "
            f"({', '.join(scan['scan_failed'])}); last full scan {scan['age']}"
        )
    elif scan and scan.get("stale"):
        add("security-scan-stale", f"security scan stale — last full scan {scan['age']}")
    if scan and scan.get("promotion_behind"):
        add("security-notebook-unpromoted",
            f"security notebook not promoted — the scanner is at cycle {scan['cycle']} "
            f"({scan['age']}), the committed copy at {scan['promoted_cycle']} "
            f"({scan['promoted_age']}); a fresh checkout reads the older one"
        )
    ad = report.get("advisories")
    if ad and ad["unjudged"]:
        shown = "; ".join(f"{u['subject']} {u['id']} (fixed {u['fixed'] or 'none'})" for u in ad["unjudged"][:6])
        more = f" +{len(ad['unjudged']) - 6}" if len(ad["unjudged"]) > 6 else ""
        add("advisories-unjudged", f"advisories: {len(ad['unjudged'])} unjudged HIGH/CRITICAL/KEV — {shown}{more} "
                   "(tools/advisory-status.py; judge in state/genome/advisory-judgements.yml)")
    if ad and ad["stale"]:
        add("advisory-patrol-stale", f"advisory patrol stale — last run {ad['age']}")
    for c in report.get("unreviewed_cells") or []:
        if "unreadable" in c:
            add(_rid("unreviewed-cell", c["cell"], "unreadable"), f"immune cell {c['cell']}: {c['unreadable']} unreadable record(s) in the last 26 h of prepush-scores.jsonl")
        elif c["state"] == "UNKNOWN":
            add(_rid("unreviewed-cell", c["cell"], "no-file"), f"immune cell {c['cell']} ran without its {c['file']} ({c['runs']} run(s), last {c['last_ts']})")
        else:
            add(_rid("unreviewed-cell", c["cell"], c["sha256"][:7]), f"immune cell {c['cell']} ran an unreviewed {c['file']} (sha256 {c['sha256'][:12]}…, "
                       f"{c['runs']} run(s), last {c['last_ts']}): its scores are not evidence until it is committed")
    rg = report.get("regrades")
    if rg:
        shown = "; ".join(f"{r['id']} {r['from']}->{r['to']} by {r['by']}" for r in rg[:4])
        more = f" +{len(rg) - 4}" if len(rg) > 4 else ""
        add("regrade", f"remediation: {len(rg)} REGRADE — {shown}{more} "
                   "(tools/rem-status.py; a proposal: apply it in the queue)")
    for line in report.get("host_patch") or []:
        add("host-patch", f"host: {line} — tools/host-patch-status.py")
    bk = report.get("backups")
    absent = (bk or {}).get("absent")
    if absent == "backrest":
        add("backup:backrest-without-copy1", "Backrest without copy #1 is unsupported — its nos-dumps plan reads copy #1's staging "
                   "(empty here); set install_backrest: false and use configure_backup")
    elif absent == "none":
        add("backup:none", "no backup at all — copy #1 not installed (no RustFS) and configure_backup is off")
    elif absent == "never-ran":
        add("backup:restic-never-ran", f"no direct restic backup recorded — {BACKUP_RESTIC_STATUS} absent (run a converge with configure_backup)")
    if bk and bk.get("failed"):
        add("backup:failed", f"backup sources failed: {', '.join(str(f) for f in bk['failed'])}")
    elif bk and bk.get("stale"):
        add("backup:stale", f"backup stale — newest source {bk['age']}")
    if bk and bk.get("shrank"):
        add("backup:shrank", f"backup dump shrank to under a tenth (previous kept as <name>.prev): {'; '.join(bk['shrank'])}")
    drift = (report.get("digest_drift") or {}).get("drift") or []
    if drift:
        add("digest-drift",
            f"{len(drift)} container(s) run an image the last converge did not record "
            f"({report['digest_drift'].get('recorded_at')}): "
            + ", ".join(f"{d['container']} {d['recorded_id'][7:19]}→{d['live_id'][7:19]}"
                        for d in drift[:6])
            + " — tools/workload-digest-status.py"
        )
    for frag in report.get("orphan_extensions") or []:
        add(_rid("orphan-extension", frag), f"compose extension without its service, left out of `up`: {frag}")
    if report.get("undeclared"):
        items = report["undeclared"]
        add("undeclared", f"{len(items)} running/persisted on the host and declared nowhere "
                   f"(tools/undeclared-status.py): " + ", ".join(items[:8])
                   + (" …" if len(items) > 8 else ""))
    if report.get("santa"):
        add("santa", "Santa: " + "; ".join(report["santa"]) + " — tools/santa-status.py")
    if report.get("e2e"):
        add("e2e", "e2e: " + "; ".join(report["e2e"]) + " — tools/e2e-status.py")
    for doc in report.get("doctrine_reviews") or []:
        add(_rid("doctrine-review", doc["doc"]), f"doctrine review overdue: ssot/doctrine/{doc['doc']} last reviewed "
                   f"{doc['last_reviewed']}, due {doc['due']} — review it, then move last_reviewed")
    pulse = report.get("pulse") or {}
    overdue = report.get("overdue_jobs") or []
    # A stuck job is overdue at ~25.5 h and silent at 26 h: one cause, one line (measured 2026-11-05).
    silent = [c for c in report.get("silent_cells") or [] if c["job"] not in {j["job"] for j in overdue}]
    med = report.get("medulla_pulse") or {}
    unloaded = med.get("loaded") is False and med.get("declared")
    refused = med.get("running") and med.get("refused")
    if (med.get("loaded") and not med.get("running")) or unloaded or refused:
        # One cause, one line: the jobs it fired in 24 h fold in (after 24 h dead they list again, beside it).
        mine = set((report.get("schedulers") or {}).get("medulla") or [])
        folded = [j for j in overdue if j["job"] in mine]
        overdue = [j for j in overdue if j["job"] not in mine]
        why = (f"not loaded while pulse_medulla_jobs declares {med['declared']} job(s)" if unloaded
               else "runs, but Wing answers 401 to its due feed (its token row is stale)" if refused else med["detail"])
        add("medulla-down", f"the medulla scheduler {med['label']}: {why} — {len(folded)} of its job(s) "
                            "due and not fired; " + ("`nos --tags wing` re-provisions its token row" if refused
                            else "`nos --tags medulla,pulse` builds and re-bootstraps it"))
    if pulse.get("running") is False and (overdue or silent):
        # One cause, one line; the per-job lines return once Pulse runs.
        add("pulse-down", f"Pulse is not running ({pulse['how']}) — {len(overdue)} job(s) due "
                   f"and not fired, {len(silent)} more immune cell(s) silent; each is listed again once it runs")
        overdue, silent = [], []
    for job in overdue:
        add(_rid("overdue", job["job"]),
            f"{job['job']} was due {job['due_at']} and did not fire "
            f"(overdue {job['overdue_by']}, schedule `{job['schedule']}`)"
        )
    loop = report.get("loop_verdicts") or {}
    if loop.get("unlanded"):
        rows = loop["unlanded"]
        # Three different stalls, named apart: a passed proposal waits on an
        # ACT, an unjudged one on a VERDICT, an indeterminate one (listed
        # since the 2026-08-26 one-way-door fix) on a re-judge. Saying
        # "passed the judges" of the other two is a quiet inaccuracy.
        unjudged = [r for r in rows if r["state"] == "unjudged"]
        declined = [r for r in rows if r["state"] == "indeterminate"]
        passed = [r for r in rows
                  if r["state"] not in ("unjudged", "indeterminate")]
        if passed:
            add("loop-unlanded:passed",
                f"{len(passed)} loop proposal(s) passed the judges and never "
                f"reached the tree: "
                + ", ".join(f"{r['weakness_id']} [{r['state']}]" for r in passed[:4])
            )
        if declined:
            add("loop-unlanded:indeterminate",
                f"{len(declined)} loop proposal(s) judged indeterminate on a "
                f"tree that has since moved — the driver's to re-judge: "
                + ", ".join(r["weakness_id"] for r in declined[:4])
            )
        if unjudged:
            add("loop-unlanded:unjudged",
                f"{len(unjudged)} loop proposal(s) filed and never judged: "
                + ", ".join(r["weakness_id"]
                            + (" [operator: the driver holds it]" if r.get("requires_operator") else "")
                            for r in unjudged[:4])
            )
    inbox = report.get("inbox") or {}
    # A notification is an EVENT; this file reports STATE. Where the emitter
    # left a measurable claim it is re-decided against the estate as it is now.
    # Three numbers, and none of them is "still true" unless a probe said so —
    # an unverifiable row is UNKNOWN, which is exactly what this reader refuses
    # to render as either red or calm anywhere else.
    live = inbox.get("critical_or_high_live", inbox.get("critical_or_high", 0))
    if live:
        stale = inbox.get("critical_or_high_provably_stale", 0)
        unknown = inbox.get("critical_or_high_unresolvable", 0)
        confirmed = live - unknown
        parts = []
        if confirmed:
            parts.append(f"{confirmed} re-checked and still true")
        if unknown:
            parts.append(f"{unknown} carry no re-checkable claim (UNKNOWN, not cleared)")
        line = (
            f"{live} unread CRITICAL/HIGH in the Wing inbox: " + ", ".join(parts)
            + f" ({inbox['total']} unread total, oldest {inbox['oldest_age']})"
        )
        if stale:
            line += (
                f". A further {stale} were true when sent and are provably not "
                "now — nothing marks them read, so they will sit here for ever"
            )
        add("inbox-critical-high", line)
    for orphan in report.get("orphaned_sessions", []):
        # Name the model_uri: an orphan on `cli:unrecorded` cannot even say
        # which backend was answering when it stopped, which is a second fact
        # the operator needs and the first one hides.
        add(_rid("orphan-session", orphan["uuid"][:8]),
            f"agent session {orphan['agent']} {orphan['uuid'][:8]} still "
            f"'running' after {orphan['hours']} h ({orphan['age']}) — "
            f"trigger={orphan['trigger']}, model={orphan['model_uri'] or 'unrecorded'}; "
            f"no run can close it now"
        )
    for branch, failures in (report.get("ci") or {}).items():
        for f in failures:
            streak = (f" ×{f['streak']} since {f['red_since'][:10]}"
                      if f.get("streak", 0) > 1 else "")
            add(_rid("ci", branch, f["workflow"]),
                f"CI {f['workflow']} on {branch} is {f['conclusion']}{streak} "
                f"({f['sha']}, {_age(_parse_iso(f['at']))}) — newest run of that "
                "workflow, so this is the branch's state, not one bad run"
            )
    dep = report.get("dependabot")
    if dep and dep["counts"]:
        tally = ", ".join(f"{n} {sev}" for sev, n in sorted(dep["counts"].items()))
        line = f"{sum(dep['counts'].values())} open Dependabot alert(s): {tally}"
        if dep["serious_packages"]:
            line += " — critical/high in " + ", ".join(dep["serious_packages"][:6])
        # Say what was set aside. A number that quietly shrank is the same defect
        # as a number that was quietly wrong.
        if dep.get("fixture_alerts"):
            line += (f" (+{dep['fixture_alerts']} against {FIXTURE_MANIFEST_PREFIX}"
                     "** — test input, not shipped)")
        add("dependabot", line)
    for c in silent:
        add(_rid("silent-cell", c["cell"]), f"immune cell {c['cell']} silent past its {c['every_hours']} h heartbeat "
                   f"(last report {c['age']}) — a killed or rewritten cell reads exactly like this")
    for c in report.get("held_cells", []):
        add(_rid("held-cell", c["cell"]), f"immune cell {c['cell']} is paused ({c['reason']}) — it reports nothing while held")
    for missing in report.get("sources_missing", []):
        add(_rid("source-unreadable", missing.split(" (")[0]), f"source unreadable, so its state is UNKNOWN not green: {missing}")
    return out


def hold_lines(report: dict) -> list[str]:
    """Intentional holds — distinct from red and from healthy. A pause is an
    operator's deliberate act, so it is neither news to act on nor silence."""
    out: list[str] = []
    if report.get("halt") is not None:
        out.append(f"EMERGENCY HALT in force since {report['halt'] or '?'} — every Pulse job is held (lift it from nOS.app)")
    lp = report.get("loops_paused")
    if lp and lp.get("paused"):
        reason = f" — {lp['reason']}" if lp.get("reason") else ""
        since = f", since {lp['age']}" if lp.get("since") else ""
        out.append(f"loops paused (maintenance){reason}{since}")
    for r in report.get("paused_runs", []):
        out.append(
            f"{r['job']} last run skipped — {r.get('why', 'loops paused (maintenance)')} ({r['age']})"
        )
    for sid, s in sorted((report.get("sanctions") or {}).items()):
        out.append(f"{sid} sanctioned ({s.get('level')}) since {s.get('at')} — {s.get('reason', '')} "
                   f"(tools/nos-sanction.py {sid} --lift)")
    if (report.get("backups") or {}).get("copy1") is False:
        out.append("copy #1 not installed (no RustFS) — restic takes the dumps directly")
    if off := (report.get("backups") or {}).get("backed_up_while_off"):
        out.append(f"backed up while off: {', '.join(off)} (service off, its data kept in the set)")
    return out


def verdict(report: dict, lines: list[str]) -> tuple[str, str, dict]:
    """red-status's own one-word judgement (row morning-verdict): RED when a red line is
    not an unreadable source, else UNKNOWN when a source was unreadable, else OK."""
    missing = len(report.get("sources_missing", []))
    red = lines[:len(lines) - missing] if missing else lines
    counts = {"red": len(red), "unreadable": missing, "holds": len(hold_lines(report))}
    if red:
        return "RED", f"{len(red)} red: {red[0]}", counts
    if missing:
        return "UNKNOWN", f"{missing} source(s) unreadable: {report['sources_missing'][0]}", counts
    return "OK", f"nothing red, {len(report.get('sources_read', []))} sources read", counts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true", help="emit the full report")
    ap.add_argument("--quiet", action="store_true", help="only the count line")
    args = ap.parse_args()

    report = collect()
    red_ids: list[str] = []
    lines = reds(report, red_ids)
    holds = hold_lines(report)
    report["red_count"] = len(lines)
    report["reds"] = lines
    report["red_ids"] = red_ids
    report["hold_count"] = len(holds)
    report["holds"] = holds
    report["verdict"], report["why"], report["counts"] = verdict(report, lines)

    if args.json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0

    for line in report["info"]:
        print(f"ℹ {line}")
    if holds:
        print(f"{len(holds)} on hold (intentional):")
        for line in holds:
            print(f"  ⏸ {line}")

    if not lines:
        print("nothing red — every source read and every one green")
        for src in report["sources_read"]:
            print(f"  read {src}")
        return 0

    print(f"{len(lines)} red:")
    if not args.quiet:
        for line in lines:
            print(f"  • {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

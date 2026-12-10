#!/usr/bin/env python3
"""What is waiting for a HUMAN right now, across every source that asks for one.

WHY THIS EXISTS. `red-status.py` answers "what is broken"; this answers a
different question the same operator has to ask several times a day — "what
cannot proceed without me". They are not the same list. A judged proposal that
never landed is not broken; a signed ruling amended after signing is not red;
an agent that stopped to ask a question is working exactly as designed. None of
them move until a person acts, and until 2026-08-29 nothing collected them.

WHAT IT IS NOT. It does not approve, sign, answer, land or clear anything, and
it never will — the same rule the other readers in this directory carry. Half
the defects this estate has paid for were a success marker written by the code
that attempted the work; a reader that could also act would eventually be asked
to certify its own action.

Sources, and where each one is READ from rather than inferred:

  * `agent_questions`   — an agent stopped and asked (`AskOperatorTool`), with
                          the class, topic and law from its context_json
                          (`unclassed` when it gave none).
  * Iris approval cards — asked in the thalamus ledger, never decided.
  * `notifications`     — unread CRITICAL/HIGH in the Wing inbox.
  * loop proposals      — judged and never landed; delegated to
                          `tools/loop-status.py::awaiting()` rather than
                          re-deriving the join, because two implementations of
                          "is this patch in the tree" is two things to be wrong.
  * `files/anatomy/apex/ruling.yml` — a SIGNED allow-list. Its signature is a
    status flag and a name, not a digest over the content, so an amendment
    after signing is invisible: this reader compares the ruled set against the
    digest recorded at signing time and says so when they differ.

Usage:
    tools/awaiting-operator.py            # the list, most urgent first
    tools/awaiting-operator.py --json     # for a caller
    tools/awaiting-operator.py --quiet    # count only
    tools/awaiting-operator.py --ruled <topic|uuid> [--json]
                                          # newest binding ruling (face/medulla
                                          # only), following `supersedes`

Exit 0 always, including when everything is waiting. Reporting IS its job.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import pathlib
import sqlite3
import sys
from datetime import datetime, timezone

REPO = pathlib.Path(__file__).resolve().parents[1]
WING_DB = pathlib.Path.home() / "wing" / "app" / "data" / "wing.db"
RULING = REPO / "files/anatomy/apex/ruling.yml"

#: Rank. The operator reads top-down and stops when they run out of evening.
URGENCY = {"question": 0, "approval": 0, "signature": 1, "inbox": 2, "proposal": 3}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _age(raw: str | None) -> str:
    if not raw:
        return "unknown age"
    try:
        when = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return "unknown age"
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    delta = _now() - when
    hours = delta.total_seconds() / 3600
    if hours < 1:
        return f"{int(delta.total_seconds() / 60)} min"
    if hours < 48:
        return f"{hours:.0f} h"
    return f"{delta.days} d"


def _db() -> tuple[sqlite3.Connection | None, str]:
    # 2026-08-20 measurement, bit again 2026-09-03 (agent-status): a bare
    # mode=ro open dies once Wing checkpoints and drops the WAL sidecars.
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_ledger_open", REPO / "tools" / "_ledger_open.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.open_ledger_ro(WING_DB)


def _asked(raw: str | None) -> dict:
    """context_json {class, topic, law:{file,line,quote}, supersedes?}; anything else is unclassed."""
    try:
        ctx = json.loads(raw or "{}")
    except ValueError:
        ctx = {}
    ctx = ctx if isinstance(ctx, dict) else {}
    law, sup = ctx.get("law"), ctx.get("supersedes")
    return {"class": ctx.get("class") or "unclassed", "topic": ctx.get("topic"),
            "law": law if isinstance(law, dict) else None, "supersedes": sup if isinstance(sup, str) else None}


def questions(conn: sqlite3.Connection) -> list[dict]:
    """An agent suspended itself waiting for an answer. Nothing else it was
    doing proceeds until someone replies."""
    try:
        rows = conn.execute(
            "SELECT uuid, agent_name, severity, prompt, created_at, expires_at, context_json, "
            "       default_on_expiry, answered_by, answered_via "
            "  FROM agent_questions WHERE answered_at IS NULL OR answered_via = 'token'"
            " ORDER BY created_at"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    # A reply-token answer may be the asker's own (the filer holds the token): never a ruling.
    return [{
        "kind": "question",
        **_asked(r["context_json"]),
        "what": f"{r['agent_name']} asked: {(r['prompt'] or '')[:90]}",
        "severity": r["severity"] or "medium",
        "age": _age(r["created_at"]),
        "where": f"/inbox — question {r['uuid'][:8]}",
        # An expiry that defaults to anything but refusal is a decision made by
        # silence, which is the shape this estate refuses everywhere else.
        "note": (f"via=token, answered '{r['answered_by']}' — non-binding, not your ruling"
                 if r["answered_via"] == "token"
                 else f"expires {r['expires_at']}, then {r['default_on_expiry']}"
                 if r["expires_at"] else None),
    } for r in rows]


#: A person answered in the face Inbox or through the medulla relay. A token answer
#: may be the asker's own (the filer holds the token), and api/wing never prove who.
BINDING = ("face", "medulla")


def ruled(conn: sqlite3.Connection, key: str) -> dict:
    """The newest binding answer for a topic or uuid, following `supersedes` forward.
    Raises sqlite3.Error when the table cannot be read — the caller says UNKNOWN."""
    rows = [dict(r) | _asked(r["context_json"]) for r in conn.execute(
        "SELECT uuid, prompt, status, answer, answered_by, answered_via, answered_at, context_json"
        "  FROM agent_questions")]
    seen = {r["uuid"] for r in rows if r["uuid"] == key} or {r["uuid"] for r in rows if r["topic"] == key}
    while more := {r["uuid"] for r in rows if r["supersedes"] in seen} - seen:
        seen |= more  # a set, so a supersede cycle in the data still ends
    reached = [r for r in rows if r["uuid"] in seen]
    binding = [r for r in reached
               if r["status"] == "answered" and r["answered_via"] in BINDING and r["answered_at"]]
    gone = {r["supersedes"] for r in binding}
    # Superseded only by a BINDING answer: a token-answered superseder cannot void a ruling.
    best = max(binding, key=lambda r: (r["uuid"] not in gone, r["answered_at"]), default=None)
    keep = ("uuid", "topic", "class", "prompt", "answer", "answered_by", "answered_via", "answered_at")
    return {
        "query": key,
        "ruling": {k: best[k] for k in keep} if best else None,
        "ignored": [{"uuid": r["uuid"], "via": r["answered_via"], "answered_by": r["answered_by"]}
                    for r in reached if r["answered_at"] and r not in binding],
        "unknown": [],
    }


def inbox(conn: sqlite3.Connection) -> list[dict]:
    try:
        rows = conn.execute(
            "SELECT uuid, severity, title, created_at FROM notifications "
            " WHERE wing_inbox_read_at IS NULL AND superseded_at IS NULL "
            "   AND severity IN ('critical','high') ORDER BY created_at"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [{
        "kind": "inbox",
        "what": (r["title"] or "")[:90],
        "severity": r["severity"],
        "age": _age(r["created_at"]),
        "where": f"/inbox — {r['uuid'][:8]}",
        "note": None,
    } for r in rows]


#: An Iris card asked and never decided, in a session the thalamus can still resume
#: (ledger.rs resume/open_approvals): the turn waits for that person's click.
IRIS_OPEN = """
SELECT r.run_id, s.actor_id, r.ts, json_extract(r.result_json, '$.approval') AS approval,
       COALESCE(substr(r.task, instr(r.task, '/tool:') + 6), '') AS tool
  FROM events r JOIN sessions s ON s.uuid = r.run_id
 WHERE r.type = 'agent_approval_request'
   AND (s.ended_at IS NULL OR s.stop_reason IN ('connection_closed', 'switched'))
   AND NOT EXISTS (SELECT 1 FROM events d WHERE d.run_id = r.run_id AND d.type = 'agent_approval_decision'
                   AND json_extract(d.result_json, '$.approval') = json_extract(r.result_json, '$.approval'))
 ORDER BY r.id"""


def iris_approvals() -> tuple[list[dict] | None, str]:
    """Open Iris cards from the thalamus ledger. Until 2026-11-08 this reader read
    wing.db only, so a card waiting in ledger.db was in nobody's list."""
    spec = importlib.util.spec_from_file_location("_thalamus_status", REPO / "tools" / "thalamus-status.py")
    try:
        th = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(th)
        db, why = th.locate_ledger()
    except Exception as exc:  # noqa: BLE001 — cannot ask is one answer
        return None, f"tools/thalamus-status.py could not load ({type(exc).__name__})"
    if db is None:
        return ([], "") if not why else (None, why)
    conn, how = th._open_ro(db)
    if conn is None:
        return None, f"{db} — {how}"
    try:
        rows = conn.execute(IRIS_OPEN).fetchall()
    except sqlite3.Error as exc:
        return None, f"{db} — unreadable: {exc}"
    finally:
        conn.close()
    return [{
        "kind": "approval",
        "what": f"Iris asks {r['actor_id']} to approve {r['tool'] or 'a tool call'}",
        "severity": "high",
        "age": _age(r["ts"]),
        "where": f"Iris — session {r['run_id'][:8]}, card {(r['approval'] or '')[:8]}",
        "note": None,
    } for r in rows], ""


def proposals() -> list[dict] | None:
    """Delegated to loop-status, which already owns the join. None when that
    reader cannot load — UNKNOWN, not an empty queue."""
    spec = importlib.util.spec_from_file_location(
        "_loop_status", REPO / "tools" / "loop-status.py")
    if spec is None or spec.loader is None:
        return None
    try:
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        report = mod.awaiting()
    except Exception:  # noqa: BLE001 — any failure is the same answer: cannot ask
        return None
    if report.get("error"):
        return None
    return [{
        "kind": "proposal",
        "what": f"{r['weakness_id']} judged {r['state']}, never landed",
        "severity": "medium",
        "age": _age(r.get("verdict_at")),
        "where": f"loop proposal {r['uuid'][:8]}",
        "note": None,
    } for r in report.get("unlanded", [])]


def ruling() -> list[dict] | None:
    """A signature that is a flag, not a digest.

    `status: SIGNED` plus `signed_by:` says someone once signed something. It
    does not say they signed THIS. Amended 2026-08-29 by a session that added
    two withheld nodes; nothing noticed, and nothing could have. Until the
    ruling records a digest of what was signed, this reader compares against
    `signed_digest:` if present and reports the absence of one honestly.
    """
    if not RULING.is_file():
        return None
    text = RULING.read_text(encoding="utf-8")
    signed = "status: SIGNED" in text
    recorded = None
    for line in text.splitlines():
        if line.startswith("signed_digest:"):
            recorded = line.split(":", 1)[1].strip().strip('"')
            break
    if not signed:
        return [{
            "kind": "signature", "severity": "high",
            "what": "the apex ruling is not SIGNED — the public build is preview-only",
            "age": "-", "where": str(RULING.relative_to(REPO)), "note": None,
        }]
    if recorded is None:
        return [{
            "kind": "signature", "severity": "medium",
            "what": "the apex ruling is SIGNED with no digest of what was signed",
            "age": "-", "where": str(RULING.relative_to(REPO)),
            "note": "an amendment after signing is invisible; add signed_digest:",
        }]
    actual = hashlib.sha256(
        "".join(l for l in text.splitlines(keepends=True)
                if not l.startswith("signed_digest:")).encode()
    ).hexdigest()
    if actual != recorded:
        return [{
            "kind": "signature", "severity": "high",
            "what": "the apex ruling was AMENDED after it was signed",
            "age": "-", "where": str(RULING.relative_to(REPO)),
            "note": "read the change and re-sign, or revert it",
        }]
    return []


def collect() -> dict:
    items: list[dict] = []
    unknown: list[str] = []

    conn, how = _db()
    if conn is None:
        unknown.append(f"{WING_DB} — {how}; questions and inbox are UNKNOWN")
    else:
        with conn:
            items += questions(conn)
            items += inbox(conn)
        conn.close()

    a, why = iris_approvals()
    if a is None:
        unknown.append(f"thalamus ledger — {why}; open Iris approvals are UNKNOWN")
    else:
        items += a

    p = proposals()
    if p is None:
        unknown.append("tools/loop-status.py — could not load; unlanded proposals UNKNOWN")
    else:
        items += p

    r = ruling()
    if r is None:
        unknown.append(f"{RULING} — missing; the signature state is UNKNOWN")
    else:
        items += r

    items.sort(key=lambda i: (URGENCY.get(i["kind"], 9), i["severity"] != "critical"))
    return {"generated_at": _now().isoformat(), "items": items, "unknown": unknown}


def show_ruled(key: str, as_json: bool) -> int:
    report = {"query": key, "ruling": None, "ignored": [], "unknown": []}
    conn, how = _db()
    if conn is None:
        report["unknown"].append(f"{WING_DB} — {how}; whether a ruling exists is UNKNOWN")
    else:
        try:
            report = ruled(conn, key)
        except sqlite3.Error as exc:
            report["unknown"].append(f"{WING_DB} — agent_questions unreadable: {exc}; UNKNOWN")
        finally:
            conn.close()
    if as_json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    r = report["ruling"]
    if r:
        print(f"ruled {r['uuid']} ({r['topic'] or 'no topic'}): {r['answer']}")
        print(f"  by {r['answered_by']} via {r['answered_via']} at {r['answered_at']}")
    elif not report["unknown"]:
        print(f"no binding ruling for {key}")
    for i in report["ignored"]:
        print(f"  ignored {i['uuid']}: answered '{i['answered_by']}' via {i['via']} — non-binding")
    for u in report["unknown"]:
        print(f"  ? {u}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true", help="the count line only")
    ap.add_argument("--ruled", metavar="TOPIC|UUID",
                    help="the newest binding ruling (answered via face or medulla) for a topic or question uuid")
    args = ap.parse_args()

    if args.ruled is not None:
        return show_ruled(args.ruled, args.json)

    report = collect()
    items, unknown = report["items"], report["unknown"]

    if args.json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0

    if not items and not unknown:
        print("nothing awaits you — every source read, none asking")
        return 0

    print(f"{len(items)} awaiting you:")
    if not args.quiet:
        for i in items:
            sev = i["severity"].upper()[:4]
            print(f"  {i['kind']:9} {sev:5} {i['age']:>7}  {i['what']}")
            print(f"  {'':9} {'':5} {'':>7}  {i['where']}"
                  + (f" · {i['note']}" if i.get("note") else ""))
            if i["kind"] == "question":
                law = i["law"]
                print(f"  {'':23}  {i['class']} · {i['topic'] or 'no topic'} · "
                      + (f"{law.get('file')}:{law.get('line')} \"{str(law.get('quote') or '')[:80]}\""
                         if law else "no law quoted"))
    for u in unknown:
        print(f"  ? source unreadable, so its state is UNKNOWN not empty: {u}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

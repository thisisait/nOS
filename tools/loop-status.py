#!/usr/bin/env python3
"""Which weakness sources actually produce proposals, and what came of them.

WHY THIS EXISTS. `docs/hidden_fees/15` filed a lineage whose first link did not
join: `loop_proposals.weakness_id` held `w1` and `w2`, placeholders that matched
nothing in the weakness registry, so the loop's central claim — *a weakness was
detected, a proposal was raised against it, judges ruled, a verdict was sealed*
— stopped one step in. The write half closed on 2026-08-16, sideways: §4's retry
ceiling had to look the evidence sha UP rather than accept it, which made an
unresolvable `weakness_id` impossible to file. Proposals now cite `rem:REM-159`
and friends.

The half that entry named LAST is the one still open, and it is the reason for
this file:

    "Which weakness sources actually produce proposals?" is the question that
    tells you whether a detector earns its run. It is unanswerable today, so a
    source that has never once led anywhere looks exactly like one that leads
    everywhere.

Now that the ids resolve, it is answerable — but only if something reads the
join. That is this. It reports per SOURCE (the prefix of a weakness id:
`rem:`, `fee:`, `scan:`, `git:`, `corpus:`, `alert:`), because the source is the
unit a detector is judged as.

WHY A READER AND NOT A GATE. Entry 15 said it itself — "a gate belongs on the
join once real rows exist, not before" — and now that they do, a gate is still
the wrong tool for the remaining half. There is nothing to refuse: an
unresolvable id is already refused at write time by the ledger, and a source
producing no proposals is information, not a defect. Wiring that to CI would
turn a *fact about the loop's productivity* into a build failure caused by
nobody's commit. Same reasoning as `tools/rem-status.py`'s header.

WHAT IT WILL NOT DO. It does not propose, judge, seal, forget, or retry. The
ledger's whole design is that those verbs live on separate classes with separate
capabilities (`files/anatomy/bone/ledger.py`, `open_ledger(role)`); a reporter
that could also write would collapse the split its own report depends on.

THE EXIT HALF (`--awaiting`, added 2026-08-19). The paragraphs above are about
what enters the loop. Nothing was reading what leaves it, and the cost was
measured the day this was written:

    Two proposals passed every judge on 2026-08-16 — `rem:REM-204` (wordpress
    7.0.2 → 7.0.4) and `rem:REM-159` (gitlab 18.11.7 → 18.11.9). Three days
    later neither patch was in the tree, both queue rows still read `pending`,
    and no reader said so. `loop-status` reported "1p/7f" and "2p/0f/1i" — both
    true, and both silent about the only fact worth acting on.

Not applying is by DESIGN — ssot/doctrine/loop-contract.md §7 non-goal 5
says application is an operator act or a forge MR, and nothing merges on a green
verdict. What was not designed is that the waiting had no surface. That is `docs/hidden_fees/08` one
storey up: absence reading as success. A green verdict nobody can see is
indistinguishable from no verdict at all.

AND A VERDICT DECAYS. Both were sealed against a tree the repo has since moved
away from — 141 files differ, for the older of the two. The judges ruled on a
base that no longer exists, so applying either patch to HEAD would be an act no
judge has blessed. `--awaiting` reports that as its own state rather than
folding it into "ready": the whole point of the ledger is that a verdict names
the tree it covers, and a reader that drops the tree hands back the claim the
ledger exists to replace. Staleness is measured from the VERDICT's tree, never
the proposal's — see `_base_moved_since` for why that distinction is load-bearing
and was got wrong first.

HOW THE STATE IS DERIVED — git decides, not a regex. Each state comes from
`git apply --check` against the working tree, forward and reversed, which is the
only oracle that cannot disagree with what would actually happen:

    landed     the reverse patch applies    → the change is in the tree
    ready      the patch applies, and the judges' base is still HEAD
    re-judge   the patch applies, but the base moved under it → the verdict is
               about another tree; a judge must rule on THIS one first
    conflict   git parsed it and it fits neither way — the tree moved under it
    unusable   git cannot parse the patch at all (measured: proposal 074dec8a
               is a corrupt hunk the ledger accepted; it drew `indeterminate`,
               correctly, and would have been reported as a mere mismatch by any
               reader that only asked "does it apply?")
    no-diff    the row carries no patch (the 2026-08-02 fixtures)

Usage:
    tools/loop-status.py              # sources, proposals, verdicts
    tools/loop-status.py --unresolved # only ids that no longer join
    tools/loop-status.py --gap        # weaknesses nobody has proposed against
    tools/loop-status.py --awaiting   # passed verdicts and what became of them
    tools/loop-status.py --json       # + verdict OK/RED/UNKNOWN, why, counts (RED = UNRESOLVED)

Exit 0 always. This reports; it does not judge.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sqlite3
import subprocess
import sys

WING_DB = pathlib.Path.home() / "wing" / "app" / "data" / "wing.db"
REPO = pathlib.Path(__file__).resolve().parents[1]
#: Every git call is bounded: Bone serves awaiting() on a web route (GET /api/v1/loop/awaiting).
GIT_TIMEOUT = 10

#: Weakness-id prefixes the reader emits, with what each one watches. Keep in
#: step with `files/anatomy/bone/weaknesses.py` SOURCE_ORDER — a prefix missing
#: here still counts, it just prints without its gloss.
SOURCE_GLOSS = {
    "rem": "remediation queue",
    "fee": "hidden fees",
    "scan": "security scan state",
    "git": "git working tree",
    "corpus": "cortex corpus diff",
    "alert": "prometheus alerts",
    "pulse": "pulse runs",
    "source": "a weakness source that failed to read",
}


def _connect() -> sqlite3.Connection | None:
    """Read-only, via the shared opener — see tools/_ledger_open.py.

    `mode=ro` alone dies with "unable to open database file" whenever no writer
    is holding the WAL sidecars, which after a converge is most of the time.
    """
    import importlib.util  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location(
        "_ledger_open", REPO / "tools" / "_ledger_open.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conn, _how = mod.open_ledger_ro(WING_DB)
    return conn


def _source_of(weakness_id: str) -> str:
    """The prefix, or the whole id when it has none.

    A bare id with no colon is what a placeholder looks like — `w1` is the
    worked example — so keeping it as its own 'source' is what makes residue
    visible rather than bucketing it under something plausible.
    """
    return weakness_id.split(":", 1)[0] if ":" in weakness_id else weakness_id


def _is_placeholder(weakness_id: str) -> bool:
    """A colon-less id is one NO source in `weaknesses.py` SOURCE_ORDER can
    emit — every real detector prefixes (`rem:`, `fee:`, `git:`, …), and the
    ledger's §4 lookup now refuses an id it cannot resolve, so new ones cannot
    be filed. The nine that exist (`w1`/`w2`, written 2026-08-02 by `agent:x`
    while the ledger was being built) are HISTORY, not state: they stay in the
    ledger and in `--json` untouched, but they answer no operator question, and
    until 2026-08-19 they headed every surface that answers "is the loop
    working" — 9 of 13 rows, `1p/7f` of `w1` above the only real work. The
    readers segregate them; nothing deletes or rewrites them (fable review §4:
    out of the way WITHOUT falsifying history)."""
    return ":" not in weakness_id


def live_weaknesses() -> tuple[list[dict], str | None]:
    """Every weakness reported RIGHT NOW, with what it says about itself.

    THE GAP THIS EXISTS TO SHOW. Measured 2026-08-18: seven sources report 67
    weaknesses; `loop_proposals` holds three rows, all against `rem:`. So the
    loop has a reader, a ledger, judges and a verdict chain — and NO STEP THAT
    TURNS A REPORTED WEAKNESS INTO A PROPOSAL. The three real proposals were
    filed by agents that happened to be pointed at remediation work
    (`proposer_id` reads `agent:claude-opus-5`, `agent:librarian`); nothing
    walks the list.

    THE STEP EXISTS NOW, AND THE GAP DOES NOT MEAN WHAT IT MEANT (2026-08-22).
    `loop:propose` shipped 2026-08-19 (`a60516a6`) and runs nightly at 01:30; it
    picks the worst proposable weakness and spawns one model run. So the sentence
    this docstring carried for four days — "no step turns a weakness into a
    proposal" — became false, and it was the THIRD place still saying it, after
    `docs/agentic-night-runbook.md:13` and the roadmap row `loop-driver` (closed
    2026-08-22, shipped 2026-08-19).

    What the number means now is a RATE, not an absence: the entry half takes ONE
    weakness per night, so a gap of 70 is seventy nights at the current cadence,
    minus whatever the operator closes by hand. That is a schedulable fact.
    "Nothing is coming" was not.

    The two things that actually stop a night are worth naming here because they
    are what the count hides: a weakness whose evidence is uncommitted is
    WITHHELD (`[evidence uncommitted]` below), and on 2026-08-22 that was 73 of
    78 rows — the whole queue starved because a nightly scan had written
    `docs/llm/security/*` and nobody had committed it. And rows whose evidence
    lives OUTSIDE the repo (alerts, pulse runs) carry
    `evidence_committable=False` since 2026-09-03, so the remedy line can
    finally branch — before that, the tool told the operator to commit a file
    that had nothing to do with them (§3.3, docs/idea/19-fable-review-2.md;
    gate `test_withheld_reasons_are_satisfiable.py`).
    """
    import sys as _sys

    bone = pathlib.Path(__file__).resolve().parents[1] / "files/anatomy/bone"
    _sys.path.insert(0, str(bone))
    try:
        import weaknesses as _w  # noqa: PLC0415

        out = []
        for report in _w.collect():
            for weakness in report.weaknesses:
                out.append({
                    "id": weakness.weakness_id,
                    "source": report.name,
                    "severity": str(getattr(weakness, "severity", "") or "").lower(),
                    "title": str(getattr(weakness, "title", "") or "")[:96],
                    # False = the ledger WITHHOLDS this id (its evidence file
                    # does not match HEAD), so no proposal can cite it until
                    # someone commits. Reported rather than dropped: a gap row
                    # that silently vanishes is docs/hidden_fees/08 again.
                    "proposable": bool(getattr(weakness, "evidence_committed", True)),
                    # False = no commit can EVER satisfy the rule for this row
                    # (a firing alert, a pulse_runs row — evidence outside the
                    # repo). The remedy line below branches on it; before it
                    # existed, all four live withheld rows were alerts and the
                    # tool told the operator to commit a file that had nothing
                    # to do with them.
                    "commit_unblocks": bool(getattr(weakness, "evidence_committable", True)),
                })
        return out, None
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {exc}"
    finally:
        _sys.path.remove(str(bone))


def _live_weakness_ids() -> tuple[set[str], str | None]:
    """What the reader reports RIGHT NOW, or why we could not ask.

    Imported the way the ledger imports it — lazily, and tolerantly: this tool
    must still report the ledger's contents on a host where Bone's dependencies
    are not installed. It just cannot resolve ids there, and says so instead of
    reporting every id as unresolvable.
    """
    import sys as _sys

    bone = pathlib.Path(__file__).resolve().parents[1] / "files/anatomy/bone"
    _sys.path.insert(0, str(bone))
    try:
        import weaknesses as _w  # noqa: PLC0415 — see the docstring

        return {
            w.weakness_id
            for report in _w.collect()
            for w in report.weaknesses
        }, None
    except Exception as exc:  # noqa: BLE001 — any import/read failure is the same answer
        return set(), f"{type(exc).__name__}: {exc}"
    finally:
        _sys.path.remove(str(bone))


def _git(*argv: str, stdin: str | None = None) -> tuple[int, str]:
    """Run git in the repo and hand back (rc, stderr). Never raises.

    A reader that dies on a host without git would report nothing where it
    should report UNKNOWN, so every failure path here funnels into a returncode
    the caller can classify.
    """
    try:
        done = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["git", *argv], cwd=REPO, input=stdin, text=True,
            capture_output=True, check=False, timeout=GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return 124, f"git {argv[0]} timed out after {GIT_TIMEOUT}s"
    except OSError as exc:
        return 127, f"{type(exc).__name__}: {exc}"
    return done.returncode, done.stderr.strip()


def _apply_state(diff_text: str) -> tuple[str, str]:
    """Ask git whether this patch is in the tree, fits it, or neither.

    Returns (state, detail). The two probes are deliberately BOTH run: a patch
    that neither applies nor reverse-applies is a conflict, and one that git
    refuses to parse (rc 128) is a different defect with a different owner —
    the proposer wrote something malformed, not something stale.
    """
    fwd_rc, fwd_err = _git("apply", "--check", "-", stdin=diff_text)
    if fwd_rc == 127:
        return "unknown", fwd_err
    rev_rc, _ = _git("apply", "--check", "-R", "-", stdin=diff_text)
    if rev_rc == 0:
        return "landed", ""
    if fwd_rc == 0:
        return "applies", ""
    if fwd_rc >= 128:
        return "unusable", fwd_err.splitlines()[0] if fwd_err else "git could not parse the patch"
    return "conflict", fwd_err.splitlines()[0] if fwd_err else ""


def _base_moved_since(verdict_tree: str | None,
                      target_paths: list[str]) -> tuple[list[str], str | None]:
    """Has the tree moved under the judges since they ruled?

    TWO COLUMNS NAMED `tree_sha`, TWO DIFFERENT KINDS OF OBJECT — measured
    2026-08-19 and it is the reason this function exists in this shape.
    `loop_proposals.tree_sha` is a COMMIT (what the proposer had checked out);
    `loop_verdicts.tree_sha` is a git TREE (what the judges actually ruled on,
    which is HEAD-plus-the-patch, built in a sandbox). The first version of this
    reader measured staleness from the PROPOSAL's commit, so a proposal stayed
    "decayed" forever no matter how recently it had been re-judged — the
    proposal's sha never changes, only the verdict's does.

    The operative question is not "has the file changed" but "is the base the
    judges used still HEAD". The verdict tree is base+patch, so every path that
    differs from HEAD other than the patched ones is base drift:

        git diff --name-only <verdict_tree> HEAD   minus   target_paths

    Verified on the two live rows the day it was written: the fresh verdict
    differed from HEAD in exactly `default.config.yml` (the patch itself, so:
    ready), the three-day-old one in 141 files (so: re-judge).
    """
    if not verdict_tree:
        return [], "the verdict records no tree"
    rc, _ = _git("cat-file", "-e", f"{verdict_tree}^{{tree}}")
    if rc != 0:
        return [], f"the judged tree {verdict_tree[:8]} is not in this clone"
    rc, err = _git("diff", "--name-only", verdict_tree, "HEAD")
    if rc != 0:
        return [], f"cannot compare the judged tree: {err or f'git exited {rc}'}"
    lines = _git_lines("diff", "--name-only", verdict_tree, "HEAD")
    if lines is None:
        return [], "cannot list the moved paths (git failed or timed out)"
    return sorted(set(line for line in lines if line) - set(target_paths)), None


def _git_lines(*argv: str) -> list[str] | None:
    """stdout lines; None when git failed or timed out (fail closed: never "nothing moved")."""
    try:
        done = subprocess.run(  # noqa: S603
            ["git", *argv], cwd=REPO, text=True, capture_output=True, check=False,
            timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.splitlines() if done.returncode == 0 else None


def _dirty(paths: list[str]) -> list[str]:
    """Target paths with uncommitted edits — the apply probe ran against these."""
    rc, _ = _git("rev-parse", "--git-dir")
    if rc != 0:
        return []
    out = []
    for path in paths:
        rc, _ = _git("diff", "--quiet", "--", path)
        if rc == 1:
            out.append(path)
    return out


def awaiting() -> dict:
    """Every proposal a judge passed, and what became of it — plus the unjudged
    and, since 2026-08-26, the ones a judge declined to answer.

    A failed proposal waiting for nothing is not a queue, and an
    `indeterminate` one is the loop correctly declining to answer. Neither is an
    item on anybody's desk, and neither is listed — that was this paragraph
    until the morning of 2026-08-25 refuted exactly one half of it.
    `state/judge-sets.yml` carried `min_work: 4060`, arrived at by ARITHMETIC
    (operator collection 4085 minus an assumed −22 gap) where the judge env
    measures 4032, and proposals 18/19/20 were judged indeterminate at 06:17:30
    / 06:23:45 / 06:30:06 for the constant's sake, not their own. Because this
    reader selected pass-or-null only, no scheduled path could ever re-judge
    them: an indeterminate was a ONE-WAY DOOR, and correcting the floor
    (f3f7a39b) could not bring them back. So an indeterminate IS listed now, as
    its own state — `indeterminate` while the tree has moved since the verdict
    (a fresh judge run can answer differently; the driver re-judges it), and
    `indeterminate-held` once it provably has not (see the bound below). The
    `fail` half of the sentence stands: a judge ANSWERED, and a failed proposal
    is still not listed.

    A proposal with NO VERDICT AT ALL is, and it was invisible here until
    2026-08-21. That morning the entry half ran unattended for the first time:
    `loop:propose` filed `813d458b` at 01:38, and `loop:drive` at 06:12 reported
    "no passed proposal is waiting to land" — true, and the reason nothing
    happened. This reader selected only `pass` rows, so a fresh proposal fell
    through the floor between the step that makes one and the step that acts on
    one. It never showed during the attended days because I judged every
    proposal by hand within a minute of filing it, bridging the gap with my own
    hands and never seeing it.
    """
    conn = _connect()
    if conn is None:
        return {"error": f"no ledger at {WING_DB}", "rows": []}

    with conn:
        # requires_operator is the overlay column loop-requires-operator added.
        # A minimal or pre-migration loop_proposals lacks it → read it as 0 (not
        # stamped), the old behaviour. The real wing.db always has it
        # (ledger.ensure_schema). This reader issues ONLY SELECTs (gated by
        # test_the_lineage_reader_admits_what_it_cannot_ask), so the fallback is
        # a second SELECT, never a PRAGMA — try the column, drop to a literal 0.
        def _awaiting_select(ro_expr, gs_expr="p.gate_set"):
            return f"""
            SELECT p.uuid, p.weakness_id, p.intent_class, p.proposer_id,
                   {gs_expr}, p.target_paths, p.diff_text, {ro_expr},
                   v.result AS verdict, v.created_at AS verdict_at,
                   v.tree_sha AS verdict_tree
              FROM loop_proposals p
              LEFT JOIN loop_verdicts v ON v.id = (
                       SELECT id FROM loop_verdicts
                        WHERE proposal_id = p.id
                        ORDER BY id DESC LIMIT 1)
             WHERE v.result IN ('pass', 'indeterminate') OR v.id IS NULL
             ORDER BY COALESCE(v.created_at, p.created_at)
            """
        cols = {d[0] for d in conn.execute("SELECT * FROM loop_proposals LIMIT 0").description}
        rows = [dict(r) for r in conn.execute(_awaiting_select(
            "p.requires_operator" if "requires_operator" in cols else "0 AS requires_operator",
            "p.gate_set" if "gate_set" in cols else "NULL AS gate_set"))]
        # A verdict can be sealed with no proposal attached — `POST /loop/judge`
        # takes an optional `proposal_uuid`, so a bare gate-set run against the
        # working tree seals a real row with `proposal_id IS NULL`. The JOIN
        # above drops those, which is right (there is no patch to apply) and
        # would be dishonest to leave uncounted: a header reading "4 passed"
        # when the chain holds 6 is the same shape of quiet arithmetic this
        # whole file exists to complain about.
        bare = conn.execute(
            "SELECT COUNT(*) FROM loop_verdicts "
            " WHERE result = 'pass' AND proposal_id IS NULL"
        ).fetchone()[0]
    conn.close()

    out = []
    for row in rows:
        try:
            paths = json.loads(row["target_paths"] or "[]")
        except (TypeError, ValueError):
            paths = []
        diff = row["diff_text"]
        if row["verdict"] is None:
            # Filed and never ruled on. Not a failure and not a pass — an item
            # waiting for the one identity allowed to judge it (§3.4: the
            # driver, never the proposer).
            state, detail = "unjudged", "the driver judges it on its next run"
            if row["requires_operator"]:
                # loop-pr.py::land() holds these before judging, so "the
                # driver's to pick up" would be false — name the operator act.
                detail = (f"requires_operator: the driver holds it and never "
                          f"judges it — an operator runs `nos-loop judge "
                          f"--gate-set {row['gate_set']} --proposal "
                          f"{row['uuid']} --wait`")
            moved, drift_error = [], None
        elif not diff:
            state, detail = "no-diff", "the ledger row carries no patch"
            moved, drift_error = [], None
        else:
            state, detail = _apply_state(diff)
            moved, drift_error = _base_moved_since(row["verdict_tree"], paths)
            # Only a patch that still applies can be described as ready or not;
            # for the other states the drift is not the operative fact.
            if state == "applies" and row["verdict"] == "indeterminate":
                # THE BOUND, so an inherently ambiguous proposal does not burn
                # a judge run nightly forever. It is tree identity, not a retry
                # count: when nothing outside the patch's own paths differs
                # between `loop_verdicts.tree_sha` and HEAD, a fresh run's
                # inputs are byte-identical and re-judging is provably
                # pointless. Unmeasurable drift counts as moved — the refusal
                # needs positive proof of sameness, or this recreates the
                # one-way door it exists to remove (see loop-pr.py::land).
                if drift_error is None and not moved:
                    state = "indeterminate-held"
                    detail = (f"judged indeterminate on "
                              f"{(row['verdict_tree'] or '')[:8]} and nothing "
                              f"but the patch's own paths differs from HEAD — "
                              f"re-judging an unchanged tree cannot answer "
                              f"differently; a commit that moves the base "
                              f"unblocks it")
                else:
                    state = "indeterminate"
                    if drift_error:
                        detail = (f"a judge declined to answer, and whether the "
                                  f"tree moved since cannot be measured "
                                  f"({drift_error}) — a fresh verdict is the "
                                  f"honest repair")
                    else:
                        shown = ", ".join(moved[:3])
                        more = f" (+{len(moved) - 3} more)" if len(moved) > 3 else ""
                        detail = (f"moved since the verdict: {shown}{more}")
            elif state == "applies":
                if drift_error:
                    state = "re-judge"
                    detail = drift_error
                elif moved:
                    shown = ", ".join(moved[:3])
                    more = f" (+{len(moved) - 3} more)" if len(moved) > 3 else ""
                    state = "re-judge"
                    detail = (f"the base moved since the judges ruled: "
                              f"{shown}{more}")
                else:
                    state = "ready"
        out.append({
            "uuid": row["uuid"],
            "weakness_id": row["weakness_id"],
            "intent_class": row["intent_class"],
            "proposer_id": row["proposer_id"],
            # §5a / §loop-requires-operator — carried so the DRIVER can honour
            # it. Stamped by the ledger (gate-add, or a major/downgrade/
            # unreadable version-pin-bump); until now only this reader read it.
            "requires_operator": row["requires_operator"],
            # The verdict RESULT rides along because state no longer implies it:
            # a `landed` or `conflict` row may sit on a pass or on an
            # indeterminate, and a renderer that says "passed the judges" of a
            # row a judge declined to answer is lying by one word.
            "verdict": row["verdict"],
            "verdict_at": row["verdict_at"],
            "verdict_tree": row["verdict_tree"],
            "target_paths": paths,
            "state": state,
            "detail": detail,
            "moved_paths": moved,
            "dirty_paths": _dirty(paths),
        })

    head_rc, _ = _git("rev-parse", "HEAD")
    real = [r for r in out if not _is_placeholder(r["weakness_id"])]
    return {
        "rows": real,
        # Not dropped, MOVED: `--json` still carries every row, so history is
        # intact — they just no longer sit above the real work (see
        # `_is_placeholder` for the measurement that forced this).
        "fixture_rows": [r for r in out if _is_placeholder(r["weakness_id"])],
        "head": None if head_rc != 0 else _git_head(),
        # `unjudged` belongs here: red-status renders this list, and a loop that
        # files proposals nobody rules on has stopped moving just as surely as
        # one whose patches never land. `indeterminate` belongs for the same
        # reason since 2026-08-26 — it is the driver's to re-judge.
        # `indeterminate-held` deliberately does NOT: it waits on a commit, not
        # on anybody's act tonight, and its row above says what unblocks it.
        "unlanded": [r for r in real
                     if r["state"] in ("unjudged", "ready", "re-judge",
                                       "indeterminate")],
        "passed_without_proposal": bare,
    }


def _git_head() -> str | None:
    try:
        done = subprocess.run(  # noqa: S603
            ["git", "rev-parse", "HEAD"], cwd=REPO, text=True,
            capture_output=True, check=False, timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() or None


def collect() -> dict:
    conn = _connect()
    if conn is None:
        return {"error": f"no ledger at {WING_DB}", "sources": [], "proposals": 0}

    with conn:
        proposals = [dict(r) for r in conn.execute(
            """
            SELECT p.weakness_id, p.uuid, p.intent_class, p.proposer_id,
                   p.requires_operator, p.attempt_n, p.created_at, p.diff_text,
                   v.result AS verdict, v.created_at AS verdict_at
              FROM loop_proposals p
              LEFT JOIN loop_verdicts v ON v.proposal_id = p.id
             ORDER BY p.created_at
            """
        )]
    conn.close()

    live, resolve_error = _live_weakness_ids()

    by_source: dict[str, dict] = {}
    for row in proposals:
        wid = str(row["weakness_id"])
        src = by_source.setdefault(_source_of(wid), {
            "source": _source_of(wid),
            "gloss": SOURCE_GLOSS.get(_source_of(wid), ""),
            "proposals": 0, "weaknesses": set(),
            "pass": 0, "fail": 0, "indeterminate": 0, "unjudged": 0,
            "unresolved_ids": set(), "awaiting_ids": set(), "settled_ids": set(),
            "first": row["created_at"], "last": row["created_at"],
        })
        src["proposals"] += 1
        src["weaknesses"].add(wid)
        src["last"] = row["created_at"]
        verdict = row["verdict"]
        src[verdict if verdict in ("pass", "fail", "indeterminate") else "unjudged"] += 1
        # Only claim an id is unresolvable when we could actually ask.
        if resolve_error is None and wid not in live:
            src["unresolved_ids"].add(wid)
        # STILL AWAITING A PROPOSAL THAT WORKS — added 2026-08-31.
        #
        # Distinct from `unresolved_ids`, which is about an id that no longer
        # JOINS a live source (dangling lineage). This is about the verdict: a
        # weakness whose proposals have all come back `fail`, `indeterminate`
        # or unjudged has been attempted and not settled, and the loop may
        # legitimately try again — the ledger holds the rules for whether it
        # actually may (`already-failed`, `content-fp-repeat`,
        # `passed-awaiting-act`) and refuses if not.
        #
        # Measured: rem:REM-212, a CRITICAL, was proposed against once with a
        # malformed diff, every judge refused it, and the picker then treated
        # the weakness as spoken for — permanently, because "has a proposal"
        # was the whole test. A pass is the only verdict that means the loop's
        # part is done and an act outside it is what is missing.
        #
        # …and only while the tree still honors it. Measured 2026-09-03:
        # rem:REM-204's pass sat over a patch that fits neither forward nor
        # reversed at HEAD (`--awaiting` state `conflict`), so the act it
        # "awaits" can never happen — settled-by-verdict here plus
        # `passed-awaiting-act` in the ledger double-locked the weakness.
        # Both sides now key on the same referee, git: a pass whose patch
        # conflicts is awaiting a NEW proposal, not an act.
        if verdict == "pass":
            state, _err = _apply_state(row["diff_text"] or "")
            (src["awaiting_ids"] if state == "conflict"
             else src["settled_ids"]).add(wid)
        else:
            src["awaiting_ids"].add(wid)

    for src in by_source.values():
        src["weaknesses"] = sorted(src["weaknesses"])
        src["unresolved_ids"] = sorted(src["unresolved_ids"])
        # A weakness with several proposals counts as settled the moment ONE
        # of them passed, whatever the others did.
        src["awaiting_ids"] = sorted(src["awaiting_ids"] - src["settled_ids"])
        src["settled_ids"] = sorted(src["settled_ids"])

    # A source the reader reports but which has NEVER produced a proposal is
    # the other half of entry 15's question, and it is invisible in the ledger
    # alone — it is an absence there.
    silent = sorted(
        {_source_of(w) for w in live} - set(by_source)
    ) if resolve_error is None else []

    # A source bucket's NAME is always colon-less (`_source_of` strips it), so
    # the placeholder test runs on the ids inside — and a bucket can only ever
    # hold one kind, because placeholders bucket under their own full id.
    real = [s for s in by_source.values()
            if not all(_is_placeholder(w) for w in s["weaknesses"])]
    fixture = [s for s in by_source.values()
               if all(_is_placeholder(w) for w in s["weaknesses"])]
    return {
        "ledger": str(WING_DB),
        # The headline counts REAL work. It read "13 proposal(s)" while 9 were
        # the 2026-08-02 build-time fixtures (`w1`/`w2` by `agent:x`), so the
        # only surface answering "is the loop working" led with rows no source
        # can emit (fable review §4). The fixtures stay in the ledger and in
        # this report — under their own key, below the work.
        "proposals": sum(s["proposals"] for s in real),
        "fixture_proposals": sum(s["proposals"] for s in fixture),
        "sources": sorted(real, key=lambda s: -s["proposals"]),
        "fixture_sources": sorted(fixture, key=lambda s: -s["proposals"]),
        "sources_with_no_proposal": silent,
        "live_weakness_count": len(live),
        "resolve_error": resolve_error,
    }


# ── --loop <id>: one loop's record, one function per source ───────────────
#
# Measured 2026-10-21: install_loops off, 32 baseline verdicts, 0 proposals —
# and nothing said whether a loop had run, failed, been HELD, or was simply not
# scheduled. Each source below is UNKNOWN (with why) when it cannot be read, and
# an unregistered job is `registered: false`, never an empty history.

#: SERE is the ledger loop (plugin loop-base); every other id is a manifest.
SERE_JOBS = ("loop-base:propose", "loop-base:drive", "loop-base:review")
LOOPS_DIR = REPO / "files" / "anatomy" / "loops"
HOLD_EXIT = 78      # tools/job_readiness.py HOLD_EXIT
PAUSED_EXIT = 3     # agent-run-lock.sh: loops paused by the operator


def _unknown(why: str) -> dict:
    return {"status": "UNKNOWN", "why": why}


def _load_tool(name: str):
    import importlib.util  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location(f"_ls_{name}", REPO / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ledger_source(since: str) -> dict:
    """SERE's own record: verdicts by gate_set/result, judge runs that did not
    pass, and the awaiting states (current, so not cut by --since)."""
    conn = _connect()
    if conn is None:
        return _unknown(f"ledger unreadable at {WING_DB}")
    try:
        with conn:
            verdicts: dict[str, dict[str, int]] = {}
            for r in conn.execute(
                    "SELECT gate_set, result, COUNT(*) AS n FROM loop_verdicts "
                    " WHERE created_at >= ? GROUP BY gate_set, result", (since,)):
                verdicts.setdefault(r["gate_set"], {})[r["result"]] = r["n"]
            runs = [dict(r) for r in conn.execute(
                "SELECT gate_set, judge_name, status, outcome, exit_code, reason, started_at "
                "  FROM loop_judge_runs WHERE started_at >= ? "
                "   AND (outcome IS NULL OR outcome <> 'pass') ORDER BY started_at", (since,))]
    except sqlite3.Error as exc:
        return _unknown(f"{type(exc).__name__}: {exc}")
    finally:
        conn.close()
    waiting = awaiting()
    if waiting.get("error"):
        return _unknown(waiting["error"])
    states: dict[str, int] = {}
    for row in waiting["rows"]:
        states[row["state"]] = states.get(row["state"], 0) + 1
    return {"status": "ok", "verdicts": verdicts,
            "judge_runs_not_passed": runs, "awaiting": states}


def _pulse_source(job_ids: list[str], since: str) -> dict:
    """The loop's pulse_runs: count, exit codes, last fired, failures' stderr
    tail, and held runs with their HELD lines. A job that is not registered is
    said, because an empty history would read as 'never ran'."""
    conn = _connect()
    if conn is None:
        return _unknown(f"ledger unreadable at {WING_DB}")
    try:
        with conn:
            jobs = {r["id"]: r["findings_exit_codes"] for r in conn.execute(
                "SELECT id, findings_exit_codes FROM pulse_jobs "
                " WHERE removed_at IS NULL AND id IN (SELECT value FROM json_each(?))",
                (json.dumps(job_ids),))}
            if not jobs:
                return {"registered": False, "said": "no loop job registered (install_loops?)"}
            runs = [dict(r) for r in conn.execute(
                "SELECT job_id, fired_at, exit_code, stdout_tail, stderr_tail FROM pulse_runs "
                " WHERE fired_at >= ? AND job_id IN (SELECT value FROM json_each(?)) "
                " ORDER BY fired_at", (since, json.dumps(list(jobs))))]
    except sqlite3.Error as exc:
        return _unknown(f"{type(exc).__name__}: {exc}")
    finally:
        conn.close()
    calm = {}
    for jid, codes in jobs.items():
        try:
            calm[jid] = {0, HOLD_EXIT, PAUSED_EXIT, *json.loads(codes or "[]")}
        except (TypeError, ValueError):
            calm[jid] = {0, HOLD_EXIT, PAUSED_EXIT}
    codes: dict[str, int] = {}
    for r in runs:
        key = str(r["exit_code"])
        codes[key] = codes.get(key, 0) + 1
    return {
        "registered": True, "jobs": sorted(jobs), "count": len(runs), "exit_codes": codes,
        "last_fired": runs[-1]["fired_at"] if runs else None,
        "failures": [{"job_id": r["job_id"], "fired_at": r["fired_at"],
                      "exit_code": r["exit_code"], "stderr_tail": r["stderr_tail"]}
                     for r in runs if r["exit_code"] is not None
                     and r["exit_code"] not in calm[r["job_id"]]],
        "held": [{"job_id": r["job_id"], "fired_at": r["fired_at"],
                  "needs": [ln.strip()[len("HELD: "):] for ln in (r["stdout_tail"] or "").splitlines()
                            if ln.strip().startswith("HELD: ")] or ["held, need not recorded"]}
                 for r in runs if r["exit_code"] == HOLD_EXIT],
    }


def _readiness(job_ids: list[str], cfg: dict | None = None, host: dict | None = None) -> dict:
    """Would each job be HELD if it fired now? Asked of tools/job_readiness.py,
    the one judge (its catalog keys omit the plugin's `-base`)."""
    try:
        jr = _load_tool("job_readiness")
        catalog = jr.catalog()
        cfg = jr.resolved_config() if cfg is None else cfg
        host = jr.host_facts() if host is None else host
        held = {}
        for jid in job_ids:
            job = catalog.get(jid.replace("-base:", ":", 1))
            needs = [str(n) for n in jr.job_needs(job, cfg, host) if not n.warn] if job else []
            if needs:
                held[jid] = needs
    except Exception as exc:  # noqa: BLE001 — any failure is the same answer: UNKNOWN
        return _unknown(f"{type(exc).__name__}: {exc}")
    return {"status": "ok", "held": held}


def loop_report(loop_id: str, since: str | None) -> dict:
    known = sorted(p.name.removesuffix(".loop.yml") for p in LOOPS_DIR.glob("*.loop.yml"))
    if loop_id != "sere" and loop_id not in known:
        return {"error": f"unknown loop {loop_id!r}", "known": ["sere", *known]}
    since = since or ""
    jobs = list(SERE_JOBS) if loop_id == "sere" else [f"loop:{loop_id}"]
    out = {"loop": loop_id, "since": since or None,
           "pulse": _pulse_source(jobs, since), "readiness": _readiness(jobs)}
    if loop_id == "sere":
        out["ledger"] = _ledger_source(since)
    return out


#: What each state means for the reader, in the words they need to act on. The
#: order is the order to act in — a ready patch is a minute's work, a conflicted
#: one is a re-proposal.
STATE_GLOSS = {
    "unjudged": "filed, and no judge has ruled on it",
    "ready": "applies to HEAD, and no target path moved since the judges ruled",
    "re-judge": "still applies, but the judged tree is gone — no judge has ruled on THIS one",
    "indeterminate": "a judge declined to answer, and the tree moved since — the driver re-judges",
    "indeterminate-held": "a judge declined to answer and the tree has not moved — a re-judge would re-ask the identical question",
    "conflict": "the tree moved under the patch; it fits neither forward nor reversed",
    "unusable": "git cannot parse the patch — the proposer wrote it malformed",
    "landed": "the change is in the tree",
    "no-diff": "the ledger row carries no patch",
    "unknown": "could not ask git, so this is UNKNOWN and not 'landed'",
}
_STATE_ORDER = ["unjudged", "ready", "re-judge", "indeterminate",
                "indeterminate-held", "conflict", "unusable",
                "unknown", "no-diff", "landed"]


def _print_awaiting(report: dict, *, as_json: bool) -> int:
    if as_json:
        json.dump(report, sys.stdout, indent=2, sort_keys=True, default=str)
        sys.stdout.write("\n")
        return 0

    if report.get("error"):
        print(report["error"])
        return 0

    rows = report["rows"]
    fixtures = report.get("fixture_rows") or []
    if not rows:
        print("no proposal has ever been passed by the judges"
              + (f" (excluding {len(fixtures)} build-time fixture row(s); "
                 f"--json shows them)" if fixtures else ""))
        return 0

    pending = report["unlanded"]
    unjudged = [r for r in rows if r["state"] == "unjudged"]
    # Counted apart: a passed proposal waits on an ACT, an unjudged one on a
    # VERDICT, an indeterminate one on a judge who can answer. The header
    # counts by the VERDICT, not the state, because a landed or conflicted
    # row may sit on either result.
    passed = [r for r in rows if r.get("verdict") == "pass"]
    declined = [r for r in rows if r.get("verdict") == "indeterminate"]
    print(f"{len(passed)} passed verdict(s) against a proposal; "
          f"{len([r for r in pending if r['state'] in ('ready', 're-judge')])} "
          f"have not reached the tree")
    if unjudged:
        print(f"  {len(unjudged)} proposal(s) NOT YET JUDGED — nothing downstream "
              f"can see these until a judge rules")
    if declined:
        print(f"  {len(declined)} proposal(s) judged INDETERMINATE — a judge "
              f"declined to answer; each row below says whether a fresh run "
              f"could answer differently")
    bare = report.get("passed_without_proposal") or 0
    if bare:
        print(f"  (+{bare} passed with no proposal attached — bare gate-set runs, "
              f"nothing to apply)")
    if report.get("head"):
        print(f"  measured against HEAD {report['head'][:8]} by `git apply --check`\n")

    rows = sorted(rows, key=lambda r: (_STATE_ORDER.index(r["state"])
                                       if r["state"] in _STATE_ORDER else 99,
                                       str(r["verdict_at"])))
    for row in rows:
        # The verdict rides on every non-pass row: an `unusable` on an
        # indeterminate and an `unusable` on a pass are different stories
        # (2026-09-03: all four "corrupt patch" rows were read as passed —
        # they were all indeterminate, and this line could not say so).
        verdict = row.get("verdict")
        tag = "" if verdict == "pass" else f"  [{verdict or 'unjudged'}]"
        print(f"  {row['state']:<9} {row['weakness_id']:<20} {row['uuid'][:8]}  "
              f"{row['intent_class']}  by {row['proposer_id']}{tag}")
        gloss = STATE_GLOSS.get(row["state"], "")
        print(f"      {gloss}")
        if row["detail"] and row["detail"] != gloss:
            print(f"      {row['detail']}")
        if row["dirty_paths"]:
            print(f"      NOTE uncommitted edits in {', '.join(row['dirty_paths'])} — "
                  f"the probe ran against the tree as it stands")
    if fixtures:
        ids = sorted({r["weakness_id"] for r in fixtures})
        print(f"\n  ({len(fixtures)} build-time fixture row(s) — placeholder ids "
              f"{', '.join(ids)} no source can emit; kept in the ledger and in "
              f"--json, kept out of the tallies above)")
    if pending:
        print("\n  Nothing lands on a green verdict by design: application is an"
              "\n  operator act or a forge MR. This is the list that act works "
              "from."
              "\n  (ssot/doctrine/loop-contract.md §7 non-goal 5)")
    return 0


def verdict(report: dict) -> tuple[str, str, dict]:
    """collect() in one word (row morning-verdict), plain --json only: RED = a real
    proposal id no live source reports (the view's UNRESOLVED); UNKNOWN = no ledger, or
    the weakness reader did not load so nothing can be called resolved; else OK. A
    silent source stays information, never RED (the header's reason)."""
    if report.get("error"):
        return "UNKNOWN", report["error"], {}
    srcs = report["sources"]
    dangling = [w for s in srcs for w in s["unresolved_ids"]]
    counts = {"proposals": report["proposals"], "sources": len(srcs),
              "awaiting": sum(len(s["awaiting_ids"]) for s in srcs), "unresolved": len(dangling),
              "silent_sources": len(report["sources_with_no_proposal"])}
    if dangling:
        return "RED", f"{len(dangling)} proposal id(s) no source reports: {dangling[0]}", counts
    if report["resolve_error"]:
        return "UNKNOWN", f"weakness reader unavailable: {report['resolve_error']}", counts
    return "OK", (f"{counts['proposals']} proposal(s) over {counts['sources']} source(s), "
                  f"every id joins; {counts['awaiting']} awaiting a working proposal"), counts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--unresolved", action="store_true",
                    help="only weakness ids that no longer join to a source")
    ap.add_argument("--gap", action="store_true",
                    help="reported weaknesses that no proposal has ever cited")
    ap.add_argument("--awaiting", action="store_true",
                    help="passed verdicts and whether the patch reached the tree")
    ap.add_argument("--loop", metavar="ID",
                    help="one loop's record: 'sere' (the ledger) or a loops/*.loop.yml id")
    ap.add_argument("--since", metavar="DATE", help="with --loop: only rows on or after DATE")
    args = ap.parse_args()

    if args.loop:
        report = loop_report(args.loop, args.since)
        if args.json:
            json.dump(report, sys.stdout, indent=2, sort_keys=True, default=str)
            sys.stdout.write("\n")
        else:
            for key, val in report.items():
                print(f"{key}: {json.dumps(val, sort_keys=True, default=str)}")
        return 0

    if args.awaiting:
        return _print_awaiting(awaiting(), as_json=args.json)

    report = collect()

    if args.gap:
        live, err = live_weaknesses()
        if err:
            print(f"cannot list weaknesses — the reader did not load: {err}")
            print("  no gap is reported; an empty list here would be a guess.")
            return 0
        proposed = {w for s in report.get("sources", []) for w in s["weaknesses"]}
        gap = [w for w in live if w["id"] not in proposed]
        order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
        gap.sort(key=lambda w: (order.get(w["severity"], 9), w["id"]))

        if args.json:
            json.dump({"reported": len(live), "proposed_against": len(live) - len(gap),
                       "gap": gap}, sys.stdout, indent=2, sort_keys=True)
            sys.stdout.write("\n")
            return 0

        print(f"{len(gap)} of {len(live)} reported weaknesses have never been "
              f"proposed against")
        # A RATE, NOT AN ABSENCE. `loop:propose` has existed since 2026-08-19
        # and takes ONE weakness per night, so this number is a backlog in
        # nights. It read "`loop-driver` is not built" until 2026-08-22, which
        # was four days stale and told the operator nothing was coming.
        commit_held = [w for w in gap
                       if not w.get("proposable", True) and w.get("commit_unblocks", True)]
        live_held = [w for w in gap
                     if not w.get("proposable", True) and not w.get("commit_unblocks", True)]
        print(f"  (loop:propose takes one per night, so this is ~{len(gap)} "
              f"nights at the current cadence.")
        if commit_held or live_held:
            parts = []
            if commit_held:
                parts.append(f"{len(commit_held)} WITHHELD on uncommitted evidence")
            if live_held:
                parts.append(f"{len(live_held)} carry live evidence no commit can satisfy")
            print(f"   {'; '.join(parts)}.)\n")
        else:
            print("   None are withheld — every one is pickable tonight.)\n")
        for w in gap[:25]:
            sev = (w["severity"] or "-")[:8]
            if w.get("proposable", True):
                held = ""
            elif w.get("commit_unblocks", True):
                held = "  [evidence uncommitted]"
            else:
                held = "  [live evidence — clears with its source]"
            print(f"  {sev:<9} {w['id']:<34} {w['title'][:58]}{held}")
        if len(gap) > 25:
            print(f"\n  … and {len(gap) - 25} more")

        # THE COMMITTED-EVIDENCE DEADLOCK (measured 2026-08-19). While the
        # nightly scan's queue file sat uncommitted, the ledger withheld every
        # `rem:` row and the only proposable weaknesses were `fee:` — which
        # close only by writing docs/**, a path every gate set's budget
        # forbids. The loop could propose against nothing it was also allowed
        # to fix, and no surface said so. This is that surface.
        if commit_held:
            print(f"\n  {len(commit_held)} of these are WITHHELD from proposing — their "
                  f"evidence file does not match HEAD.")
            print("  Commit it to unblock — except docs/llm/security/: that notebook is private since "
                  "2026-12-16, so discard it (`git checkout -- docs/llm/security/`), never commit it.")
        if live_held:
            print(f"\n  {len(live_held)} carry evidence that lives outside the repo "
                  f"(a firing alert, a failed pulse run) —")
            print("  no commit unblocks them; they are observable, not proposable, "
                  "and clear when their source clears.")
        withheld = commit_held + live_held
        open_sources = {_source_of(w["id"]) for w in gap if w.get("proposable", True)}
        if withheld and open_sources <= {"fee"}:
            print("\n  DEADLOCK: every proposable weakness is a fee:, and a fee: "
                  "closes only by writing docs/** —")
            print("  a path every budget forbids. Until the evidence commits, the "
                  "loop can propose nothing it may also fix.")
        return 0

    if args.json:
        report["verdict"], report["why"], report["counts"] = verdict(report)
        json.dump(report, sys.stdout, indent=2, sort_keys=True, default=list)
        sys.stdout.write("\n")
        return 0

    if report.get("error"):
        print(report["error"])
        return 0

    if args.unresolved:
        rows = [(s["source"], wid)
                for s in report["sources"] + report.get("fixture_sources", [])
                for wid in s["unresolved_ids"]]
        if report["resolve_error"]:
            print(f"cannot resolve — the weakness reader did not load: {report['resolve_error']}")
            print("  no id is reported as unresolvable; that would be a guess.")
            return 0
        if not rows:
            print("every weakness_id in the ledger joins to a live source")
            return 0
        print(f"{len(rows)} proposal id(s) that no source reports:")
        for src, wid in rows:
            print(f"  • {wid}  (bucketed as {src!r})")
        return 0

    print(f"{report['proposals']} proposal(s) in {report['ledger']}")
    if report.get("fixture_proposals"):
        ids = sorted({w for s in report["fixture_sources"] for w in s["weaknesses"]})
        print(f"  (+{report['fixture_proposals']} build-time fixture row(s) — "
              f"placeholder ids {', '.join(ids)} no source can emit; kept in "
              f"the ledger and in --json, kept out of the tallies)")
    if report["resolve_error"]:
        print(f"  weakness reader unavailable ({report['resolve_error']}) — "
              "join column omitted rather than guessed")
    for s in report["sources"]:
        gloss = f" — {s['gloss']}" if s["gloss"] else ""
        verdicts = f"{s['pass']}p/{s['fail']}f/{s['indeterminate']}i"
        if s["unjudged"]:
            verdicts += f"/{s['unjudged']}unjudged"
        unresolved = f"  UNRESOLVED×{len(s['unresolved_ids'])}" if s["unresolved_ids"] else ""
        print(f"  {s['source']:<8}{gloss:<28} {s['proposals']:>3} proposal(s), "
              f"{len(s['weaknesses']):>2} weakness(es), {verdicts}{unresolved}")
    if report["sources_with_no_proposal"]:
        print(f"\n  reporting weaknesses but never proposed against: "
              f"{', '.join(report['sources_with_no_proposal'])}")
        print("  (information, not a defect — a detector may simply be finding nothing actionable)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

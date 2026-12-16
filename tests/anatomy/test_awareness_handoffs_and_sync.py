"""Gate: a handoff closes on evidence only, and only allow-listed items reach the HQ page.

Rows awareness-handoffs / awareness-noise / awareness-sync (2026-12-16). tools/hq-sync.py writes what
goes to a claude.ai page OUTSIDE the estate: an inbox security finding or a secret there is a leak.
A handoff closed on an agent's word is the success-marker-by-the-actor defect this estate keeps paying.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "tools" / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, parent: str, msg: str) -> str:
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(repo), "commit-tree", f"{parent}^{{tree}}", "-p", parent, "-m", msg],
                          check=True, capture_output=True, text=True, env=env).stdout.strip()


def _add(h, **kw) -> int:
    return h.add(argparse.Namespace(**({"why": None, "cmd": None, "part": None} | kw)))


def test_a_handoff_closes_on_evidence_never_on_a_word(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for msg in ("base", "feature"):
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", msg)
    base, tip = _git(repo, "rev-parse", "HEAD~1"), _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/dev", base)
    _git(repo, "update-ref", "refs/remotes/origin/feat/x", tip)
    _git(repo, "update-ref", "refs/remotes/origin/feat/y", _commit(repo, base, "y"))
    h = _load("_handoff", "handoff.py")
    monkeypatch.setattr(h, "REPO", repo)
    monkeypatch.setenv("NOS_HANDOFFS", str(tmp_path / "handoffs.jsonl"))

    assert _add(h, kind="land", title="x", evidence="landed:feat/x") == 0
    assert _add(h, kind="land", title="y", evidence="landed:feat/y") == 0
    assert _add(h, kind="decide", title="Rozhodni", evidence="manual") == 0
    assert _add(h, kind="land", title="z", cmd="export PASSWORD=hunter2hunter2", evidence="manual") == 2
    assert _add(h, kind="land", title="z", evidence="landed:-rf") == 2
    state = lambda: {r["title"]: r["state"] for r in h.status()[0]}  # noqa: E731
    assert state() == {"x": "open", "y": "open", "Rozhodni": "open"}
    ident = {r["title"]: r["id"] for r in h.status()[0]}
    assert h.mark_done(ident["x"]) == 2, "an evidence entry must not close on a word"

    _git(repo, "update-ref", "refs/remotes/origin/dev", tip)               # x landed
    _git(repo, "update-ref", "-d", "refs/remotes/origin/feat/x")           # and was pruned: the tip at add holds
    assert state()["x"] == "holds"
    assert state()["y"] == "open"
    rebased = _commit(repo, tip, "y")                                       # y rebased onto dev, force-pushed
    _git(repo, "update-ref", "refs/remotes/origin/feat/y", rebased)
    assert state()["y"] == "open"
    _git(repo, "update-ref", "refs/remotes/origin/dev", rebased)           # y landed: the tip now holds
    assert state()["y"] == "holds"
    assert h.mark_done(ident["Rozhodni"]) == 0
    assert state()["Rozhodni"] == "holds"

    _git(repo, "update-ref", "-d", "refs/remotes/origin/dev")
    assert state()["x"] == "unknown", "a missing origin/dev is UNKNOWN, not landed"


def test_expired_iris_cards_are_testers_or_long_closed_sessions():
    aw = _load("_awaiting", "awaiting-operator.py")
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    assert aw.expired({"actor": "user:nos-tester-e2e-1", "ended_at": None}, now, 7)
    assert aw.expired({"actor": "user:pazny", "ended_at": "2026-12-01T10:00:00Z"}, now, 7)
    assert aw.expired({"actor": "user:pazny", "ended_at": "2026-12-11T10:00:00Z"}, now, 7) is None
    assert aw.expired({"actor": "user:pazny", "ended_at": None}, now, 7) is None, "a live session never expires"


REPORT = {
    "generated_at": "2026-12-16T10:00:00+00:00", "unknown": [],
    "items": [
        {"kind": "question", "id": "question-1111", "agent": "conductor", "since": "2026-12-15T09:00:00Z",
         "prompt": "Mám pokračovat? token: TOKEN=abcdefghijkl", "where": "/inbox — question 1111"},
        {"kind": "approval", "id": "approval-card-2222", "tool": "propose_row_edit", "since": "2026-12-11T14:00:00Z",
         "where": "Iris — session deadbeef, card card-222"},
        {"kind": "handoff", "id": "handoff-land-abcd", "title": "Nalanduj feat/a", "why": "", "cmd": "git push",
         "part": "", "handoff_kind": "land", "since": "2026-12-16T08:00:00Z",
         "evidence": {"spec": "landed:feat/a", "state": "open", "detail": ""}},
        {"kind": "inbox", "id": "inbox-3333", "what": "Gitleaks: 1 new secret finding(s)", "since": "x"},
        {"kind": "proposal", "id": "proposal-4444", "what": "rem:REM-260 judged", "since": "x"},
        {"kind": "signature", "id": "signature", "what": "apex ruling", "since": "x"},
        {"kind": "security", "id": "security-5555", "what": "CVE-2026-1 in the notebook", "since": "x"},
    ],
}


def _sync(hq, tmp: Path, report: dict, name: str) -> str:
    (tmp / "in.json").write_text(json.dumps(report))
    out = tmp / name
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("sys.argv", ["hq-sync.py", "--input", str(tmp / "in.json"), "--out", str(out),
                                "--state", str(tmp / "state.json")])
        assert hq.main() == 0
    return out.read_text()


def test_hq_sync_is_deterministic_and_only_allow_listed_items_leave(tmp_path):
    hq = _load("_hq_sync", "hq-sync.py")
    first = _sync(hq, tmp_path, REPORT, "a.json")
    assert _sync(hq, tmp_path, REPORT, "b.json") == first, "two syncs with no change must be identical"

    writes = json.loads(first)["writes"]
    waiting = [w for w in writes if w["collection"] == "waiting"]
    assert len(waiting) == 3 and all(w["op"] == "set" for w in waiting)
    assert all(set(w["data"]) == {"order", "kind", "part", "title", "why", "when", "cmd"} for w in waiting)
    for leak in ("Gitleaks", "REM-260", "apex", "CVE-", "abcdefghijkl", "deadbeef", "card-222"):
        assert leak not in first, f"{leak!r} reached the page"
    assert writes[-1] == {"op": "set", "collection": "meta", "doc_id": "sync",
                          "data": {"at": "2026-12-16T10:00:00+00:00", "source": "tools/awaiting-operator.py"}}

    landed = REPORT | {"items": [i for i in REPORT["items"] if i["kind"] != "handoff"]}
    partial = _sync(hq, tmp_path, landed | {"unknown": ["ledger unreadable"]}, "c.json")
    assert '"delete"' not in partial, "an UNKNOWN source deletes nothing"
    gone = [w for w in json.loads(_sync(hq, tmp_path, landed, "d.json"))["writes"] if w["op"] == "delete"]
    assert [w["doc_id"] for w in gone] == [hq.doc_id("handoff-land-abcd")], "a closed item becomes a delete"

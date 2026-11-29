"""E2E journeys for batch 11-28/28b: the changes a person sees, each bound to its roadmap row.

- wing-inc1-questions-history: the face inbox lists decided questions to Tier 1, projected, and
  refuses Tier 3. Driven on loopback with the edge headers (as test_two_users_cannot_see_each_others_sessions):
  a synthetic identity, no Authentik account, nothing written.
- red-status-red-ids: every red line carries a stable id (tools/red-status.py --json, run twice).
Row iris-panel-overflows-window is batch-1128.spec.ts (layout is the claim). Row iris-stop-ends-the-turn
has no journey yet: the browser cannot tell the plan path from the tool path; it stays the operator's.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
FACE_URL = os.environ.get("FACE_URL", "http://127.0.0.1:5090").rstrip("/")
DECIDED_KEYS = {"uuid", "agent", "prompt", "status", "created", "answeredBy"}

needs_face = pytest.mark.skipif(
    not os.environ.get("FACE_EDGE_TOKEN"),
    reason="FACE_EDGE_TOKEN unset: face not installed, or not resolved from ~/.nos/secrets.yml")


def _person(groups: str) -> dict:
    name = f"nos-tester-e2e-inbox-{uuid.uuid4().hex[:8]}"
    return {"X-Face-Edge-Token": os.environ.get("FACE_EDGE_TOKEN", ""),
            "X-Authentik-Uid": uuid.uuid4().hex, "X-Authentik-Username": name,
            "X-Authentik-Email": f"{name}@e2e.invalid", "X-Authentik-Groups": groups}


def _face(path: str, headers: dict, body: dict | None = None) -> tuple[int, object]:
    data = json.dumps(body).encode() if body is not None else None
    h = {**headers, **({"Content-Type": "application/json", "Origin": FACE_URL} if data else {})}
    req = urllib.request.Request(FACE_URL + path, data=data, headers=h, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, None


@needs_face
@pytest.mark.proves("wing-inc1-questions-history")
def test_tier1_sees_the_decided_questions_projected() -> None:
    code, body = _face("/bff/inbox?view=decided", _person("nos-providers"))
    assert code == 200, f"GET /bff/inbox?view=decided as Tier 1 answered {code}"
    decided = body.get("decided")
    assert isinstance(decided, list), f"no decided list: {sorted(body)}"
    if not decided:
        pytest.skip("no decided question on this estate yet: the projection has nothing to show")
    for q in decided:
        assert set(q) == DECIDED_KEYS, f"the projection leaks or drops a field: {sorted(q)}"
        assert q["status"] != "open", f"an open question in the decided view: {q['uuid']}"


@needs_face
@pytest.mark.proves("wing-inc1-questions-history")
def test_tier3_is_refused_the_inbox_both_ways() -> None:
    user = _person("nos-users")
    assert _face("/bff/inbox?view=decided", user)[0] == 403, "Tier 3 read the decided questions"
    # A refused write: the tier gate stands before any body is read, so nothing reaches Wing.
    assert _face("/bff/inbox", user, {"op": "read", "uuid": "e2e-never-a-notification"})[0] == 403


def _red_ids() -> tuple[list, list]:
    out = subprocess.run([sys.executable, str(REPO / "tools/red-status.py"), "--json"],
                         capture_output=True, text=True, timeout=180, cwd=REPO)
    assert out.returncode == 0, out.stderr[-300:]
    d = json.loads(out.stdout)
    return d["reds"], d["red_ids"]


@pytest.mark.proves("red-status-red-ids")
def test_every_red_line_has_a_stable_id() -> None:
    reds, ids = _red_ids()
    assert len(ids) == len(reds), f"{len(reds)} red lines, {len(ids)} ids"
    assert len(set(ids)) == len(ids), f"an id repeats: {ids}"
    bad = [i for i in ids if not i or i != i.lower() or "/" in i or " " in i]
    assert not bad, f"ids are lower case, no '/', no space: {bad}"
    reds2, ids2 = _red_ids()
    if reds2 != reds:
        pytest.skip("the estate changed between the two reads: stability not judged this run")
    assert ids2 == ids, f"the same reds gave other ids: {ids} vs {ids2}"

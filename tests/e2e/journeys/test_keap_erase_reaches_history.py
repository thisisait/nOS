"""Journey: a deleted row of an erase table leaves one tombstone and no earlier copy (KEAP v2.2.0).

Ruling 2026-12-11 (row keap-revision-1211, N4). The chronos mirror stays paused until this
passes after a converge (row chronos-mirror-blockers; its 500-row projection half is separate).
Every table whose definition declares history.onDelete erase must say so live. Then the journey
writes one probe row into chronos-pivot (rows are projected, so the derived object is exercised
too), edits it, deletes it, and a reader asks KEAP for that row's history: one entry, op delete,
no values. The probe row's delete is registered before the write, so a crash still unwinds.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import pytest
import yaml

from ..lib.residue import ResidueProbe

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools"))
import keap_api  # noqa: E402 — the estate's one KEAP resolver

TABLE = "chronos-pivot"
MARK = "e2e-erase-"


def _url(*parts: str) -> str:
    return "/".join([keap_api.human_base(), "api/tables", *(urllib.parse.quote(p, safe="") for p in parts)])


def _get(url: str):
    with urllib.request.urlopen(urllib.request.Request(url, headers=keap_api.human_headers()), timeout=30) as r:
        return json.loads(r.read())


def _erase_tables() -> list[str]:
    defs = ((p.name[: -len(".table.yml")], yaml.safe_load(p.read_text(encoding="utf-8")))
            for p in (REPO / "state/keap-tables").glob("*.table.yml"))
    return sorted(n for n, d in defs if ((d.get("schema") or {}).get("history") or {}).get("onDelete") == "erase")


def _history(row_id: str) -> list[dict]:
    return _get(_url(TABLE, "rows", row_id, "history"))["data"]


def _marked() -> list[str]:
    """READER: chronos-pivot rows this journey wrote and did not delete."""
    rows = keap_api.paged(_get, _url(TABLE, "rows"))["data"]["rows"]
    return [r["id"] for r in rows if str(r.get("id", "")).startswith(MARK)]


RESIDUE_PROBES = (ResidueProbe("chronos-pivot probe row of the erase journey", _marked),)


def test_every_erase_table_says_so_live():
    absent, keep = [], []
    for slug in _erase_tables():
        try:
            t = _get(_url(slug))["data"]
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            absent.append(slug)   # not on this estate (e.g. party-site without PostGIS): nothing to erase
            continue
        if ((t.get("schema") or {}).get("history") or {}).get("onDelete") != "erase":
            keep.append(slug)
    assert not keep, f"live KEAP keeps deleted-row history on {keep}: converge `nos --tags keap` on v2.2.0"
    assert len(absent) < len(_erase_tables()), "no erase table exists on this estate: UNKNOWN, not green"


def test_a_delete_leaves_one_tombstone(journey):
    with journey("keap_erase_history", residue_probes=RESIDUE_PROBES) as j:
        rid = f"{MARK}{uuid.uuid4().hex[:8]}"
        j.mutates("chronos_pivot_row", rid, lambda: keap_api.delete_row(TABLE, rid))
        row = {"slug": rid, "title": "erase journey probe", "date": 0, "topic": "other"}
        keap_api.write_row(TABLE, row)
        keap_api.write_row(TABLE, {**row, "description": "a second copy in history"})
        assert len(_history(rid)) >= 2, "a live row's history should hold its insert and update"
        keap_api.delete_row(TABLE, rid)
        left = _history(rid)
        assert [(h.get("op"), h.get("values")) for h in left] == [("delete", None)], (
            f"after the delete KEAP still holds {len(left)} history entr(y/ies) for the row: "
            f"{[h.get('op') for h in left]} — erase does not reach history, keep the mirror paused")

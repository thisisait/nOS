"""Personal-data tables erase a deleted row's history, and every creator forwards the setting.

KEAP v2.2.0 keeps a deleted row's earlier copies unless the table says history.onDelete: erase
(ruling 2026-12-11, row keap-revision-1211, N4). A def that declares it reaches nothing if a
seeder drops the key: the view/graph/sharedWith trap, here with Art. 9 text (chronos) and
contact data. Erase is libsql-only, and KEAP 400s any key but onDelete keep|erase.
"""
from __future__ import annotations

import json
import pathlib
import sys

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
TABLES = REPO / "state" / "keap-tables"
SEED = REPO / "roles" / "pazny.keap" / "tasks" / "seed-face-table.yml"
ERASE = ("engram", "chronos-pivot", "chronos-story", "party-contact", "party-site")
FORWARD = '{{ _face_tbl.def.schema.history | default(omit) }}'


def _def(name: str) -> dict:
    return yaml.safe_load((TABLES / f"{name}.table.yml").read_text(encoding="utf-8"))


def test_personal_data_tables_erase_on_delete():
    for name in ERASE:
        d = _def(name)
        assert d["schema"].get("history") == {"onDelete": "erase"}, f"{name}: no history.onDelete erase"
        assert d.get("driver", "libsql") == "libsql", f"{name}: erase needs libsql, KEAP refuses it on rustfs"


def test_every_declared_history_is_one_keap_accepts():
    for p in sorted(TABLES.glob("*.table.yml")):
        h = (yaml.safe_load(p.read_text(encoding="utf-8")).get("schema") or {}).get("history")
        assert h is None or (set(h) == {"onDelete"} and h["onDelete"] in ("keep", "erase")), (
            f"{p.name}: history {h!r} — KEAP 400s it and the converge stops")


def test_the_seeder_forwards_history_in_both_bodies():
    posts = [t for t in yaml.safe_load(SEED.read_text(encoding="utf-8"))
             if (t.get("ansible.builtin.uri") or {}).get("method") == "POST"
             and str(t["ansible.builtin.uri"]["url"]).endswith("/agent/v1/tables")]
    assert len(posts) == 2, f"expected the reconcile and its no-view retry, found {len(posts)}"
    for t in posts:
        assert t["ansible.builtin.uri"]["body"].get("history") == FORWARD, f"{t['name']} drops history"


def test_the_importer_forwards_history(monkeypatch):
    sys.path.insert(0, str(REPO / "tools"))
    import digest_absorb

    sent: list[dict] = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _open(req, *a, **k):
        sent.append(json.loads(req.data))
        return _Resp()

    monkeypatch.setattr(digest_absorb, "_open", _open)
    digest_absorb.ensure_table("party-contact", {})
    assert sent and sent[0].get("history") == {"onDelete": "erase"}, "ensure_table drops history"

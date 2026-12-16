#!/usr/bin/env python3
"""One artifact batch file from tools/awaiting-operator.py: what the HQ page's `waiting` list should hold.

Row awareness-sync (2026-12-16). The operator's interim HQ is a claude.ai artifact backed by a small
document store; the top session applies this file as ONE batch write (ArtifactData action=batch, the
`writes` array as is, adding `if_version` for documents it has read) and touches nothing else. This
tool never writes to the page and never reads the clock: the same input gives a byte-identical file.

What reaches the page is an ALLOW-list: handoffs, agent questions and Iris cards that have not expired.
Inbox notifications, loop proposals, the ruling, the security notebook and any future source never do
— the page is shared state outside the estate. Every string is scrubbed; session and card ids are not
written (a doc_id is a hash of the item id).

    tools/hq-sync.py [--input awaiting.json] [--out FILE] [--state FILE] [--previous FILE]

--input  a saved `awaiting-operator.py --json --full` (default: run it now)
--out    the batch file (default ~/.nos/hq-sync.json)
--state  where the ids written now are kept (default ~/.nos/hq-sync.state.json)
--previous  the ids the page holds from the last sync (default: --state); one gone now is a delete.
A sync whose input says a source was UNKNOWN deletes nothing and keeps the previous ids.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
NOS = pathlib.Path.home() / ".nos"
COLLECTION = "waiting"
ALLOWED = ("handoff", "question", "approval")


def _scrub():
    spec = importlib.util.spec_from_file_location("nos_pulse_redact", REPO / "files/anatomy/pulse/pulse/redact.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.scrub_text


scrub_text = _scrub()


def clean(text: object, limit: int = 300) -> str:
    return "".join(ch if ch.isprintable() else " " for ch in scrub_text(str(text or "")))[:limit].strip()


def doc_id(item_id: str) -> str:
    """Stable per item, and no session/card/uuid on the page: kind + 12 hex of the id's hash."""
    kind = item_id.split("-", 1)[0]
    return f"{kind}-{hashlib.sha256(item_id.encode()).hexdigest()[:12]}"


def card(item: dict) -> dict:
    """The page's fields, in plain Czech; never `where` (it names sessions and cards)."""
    kind = item["kind"]
    if kind == "handoff":
        title, why, cmd, part = item.get("title"), item.get("why"), item.get("cmd"), item.get("part") or item.get("handoff_kind")
        ev = item.get("evidence") or {}
        if ev.get("state") == "unknown":
            why = f"{why} (stav zatím nelze ověřit)" if why else "Stav zatím nelze ověřit."
    elif kind == "question":
        title = f"Agent {item.get('agent') or '?'} čeká na tvou odpověď"
        why, cmd, part = item.get("prompt"), "", "agents"
    else:
        title = f"Iris čeká na tvé schválení: {item.get('tool') or 'akce'}"
        why, cmd, part = "Otevři Iris a kartu schval, nebo odmítni.", "", "iris"
    return {"kind": "act", "part": clean(part, 40), "title": clean(title, 160), "why": clean(why),
            "when": clean(item.get("since"), 10), "cmd": clean(cmd, 200)}


def build(report: dict, previous: list[str]) -> tuple[dict, list[str]]:
    """(batch, ids to remember). Pure: the input decides every byte."""
    docs: dict[str, dict] = {}
    for item in report.get("items") or []:
        if item.get("kind") not in ALLOWED or not item.get("id"):
            continue
        docs.setdefault(doc_id(item["id"]), card(item))
    for order, d in enumerate(docs.values(), 1):
        d["order"] = order
    partial = bool(report.get("unknown"))
    writes = [{"op": "set", "collection": COLLECTION, "doc_id": k, "data": v} for k, v in sorted(docs.items())]
    if not partial:
        writes += [{"op": "delete", "collection": COLLECTION, "doc_id": k} for k in sorted(set(previous) - set(docs))]
    writes.append({"op": "set", "collection": "meta", "doc_id": "sync",
                   "data": {"at": str(report.get("generated_at") or "unknown"),
                            "source": "tools/awaiting-operator.py" + (" (partial: a source was UNKNOWN)" if partial else "")}})
    keep = sorted(set(docs) | (set(previous) if partial else set()))
    return {"writes": writes}, keep


def _load(path: pathlib.Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path, default=NOS / "hq-sync.json")
    ap.add_argument("--state", type=pathlib.Path, default=NOS / "hq-sync.state.json")
    ap.add_argument("--previous", type=pathlib.Path)
    a = ap.parse_args()
    if a.input:
        report = json.loads(a.input.read_text(encoding="utf-8"))
    else:
        out = subprocess.run([sys.executable, str(REPO / "tools/awaiting-operator.py"), "--json", "--full"],
                             capture_output=True, text=True, timeout=180)
        report = json.loads(out.stdout)
    previous = (_load(a.previous or a.state, {}) or {}).get("ids") or []
    batch, keep = build(report, previous)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(batch, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    a.state.parent.mkdir(parents=True, exist_ok=True)
    a.state.write_text(json.dumps({"ids": keep}, indent=1) + "\n", encoding="utf-8")
    sets = sum(w["op"] == "set" for w in batch["writes"]) - 1
    dels = sum(w["op"] == "delete" for w in batch["writes"])
    print(f"{a.out}: {sets} waiting, {dels} deleted, {len(batch['writes'])} writes"
          + (" — more than 50: split the batch" if len(batch["writes"]) > 50 else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

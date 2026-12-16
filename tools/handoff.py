#!/usr/bin/env python3
"""Handoffs: what an agent or workflow leaves for the operator, closed by evidence, never by a word.

Row awareness-handoffs (2026-12-16). A workflow that ends with "land this branch" or "run
nos --tags x" used to say so only in its report; nothing listed it and nothing noticed when
it was done. An entry here is listed by tools/awaiting-operator.py until a reader sees its
effect. Append-only: ~/.nos/handoffs.jsonl (NOS_HANDOFFS overrides it).

Evidence (the only ways an entry closes):
  landed:<branch>          origin/<branch>'s tip at `add` time is an ancestor of origin/dev
                           (refs as they are, no fetch; a missing ref is UNKNOWN)
  deployed:<sha>[@<rt>]    the deployed stamp of runtime <rt> (tools/nos_deployed.py; without
                           @<rt>, the `all` converge stamp) contains <sha>
  tag:<repo>@<tag>         the tag exists in <repo> (`nOS`, a path, or a sibling of this checkout)
  manual                   only the operator closes it: `handoff.py done <id>`

Usage:
    tools/handoff.py add --kind land|converge|tag|release|decide --title <plain Czech>
                         [--why ..] [--cmd ..] [--part ..] --evidence <kind:arg>
    tools/handoff.py list [--json]      # every entry with its evidence state
    tools/handoff.py done <id>          # manual evidence only

An entry never holds a secret: a title, why or cmd the scrubber would change is refused.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
from datetime import datetime, timezone

REPO = pathlib.Path(__file__).resolve().parents[1]
KINDS = ("decide", "land", "converge", "tag", "release")   # most urgent first
HOLDS, OPEN, UNKNOWN = "holds", "open", "unknown"
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/+-]{0,199}")
SHA = re.compile(r"[0-9a-f]{7,40}")


def path() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOS_HANDOFFS") or pathlib.Path.home() / ".nos" / "handoffs.jsonl")


def _scrub():
    spec = importlib.util.spec_from_file_location("nos_pulse_redact", REPO / "files/anatomy/pulse/pulse/redact.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.scrub_text


scrub_text = _scrub()


def _git(repo: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30)


def _rev(repo: pathlib.Path, ref: str) -> str | None:
    p = _git(repo, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None


def _is_ancestor(commit: str, ref: str) -> bool | None:
    """True / False, or None when this checkout does not hold one of them (as e2e-status)."""
    return {0: True, 1: False}.get(_git(REPO, "merge-base", "--is-ancestor", commit, ref).returncode)


def parse_evidence(spec: str) -> tuple[str, str]:
    """(kind, arg) or ValueError: a shape this file cannot check is refused at add, not at read."""
    kind, _, arg = spec.partition(":")
    if kind == "manual" and not arg:
        return kind, ""
    if kind == "landed" and REF.fullmatch(arg):
        return kind, arg
    if kind == "deployed":
        sha, _, rt = arg.partition("@")
        if SHA.fullmatch(sha) and (not rt or REF.fullmatch(rt)):
            return kind, arg
    if kind == "tag":
        repo, _, tag = arg.rpartition("@")
        if repo and REF.fullmatch(tag):
            return kind, arg
    raise ValueError(f"evidence {spec!r}: want landed:<branch> | deployed:<sha>[@<runtime>] | tag:<repo>@<tag> | manual")


def _repo_of(name: str) -> pathlib.Path | None:
    if name == "nOS":
        return REPO
    for cand in (pathlib.Path(name).expanduser(), REPO.parent / name):
        if (cand / ".git").exists() or (cand / "HEAD").exists():
            return cand
    return None


def check(entry: dict, done: set[str], deployed=None) -> tuple[str, str]:
    """(state, detail) for one entry. `deployed` is a zero-arg callable returning nos_deployed.deployed()."""
    try:
        kind, arg = parse_evidence(entry.get("evidence", ""))
    except ValueError as exc:
        return UNKNOWN, str(exc)
    if kind == "manual":
        return (HOLDS, "closed by the operator") if entry["id"] in done else (OPEN, "waits for `handoff.py done`")
    if kind == "landed":
        # The tip at add (survives a pruned branch) OR the tip now (survives a rebase before the land).
        dev = _rev(REPO, "refs/remotes/origin/dev")
        tips = [t for t in dict.fromkeys([entry.get("sha"), _rev(REPO, f"refs/remotes/origin/{arg}")]) if t]
        if not dev or not tips:
            return UNKNOWN, f"{'origin/dev' if not dev else 'origin/' + arg} not in this checkout"
        got = [_is_ancestor(t, dev) for t in tips]
        if True in got:
            return HOLDS, f"{tips[got.index(True)][:9]} in origin/dev"
        return (OPEN if False in got else UNKNOWN), f"{tips[-1][:9]} not yet in origin/dev"
    if kind == "deployed":
        sha, _, rt = arg.partition("@")
        try:
            nd = _nos_deployed()
            have = nd.commit_of(nd.ref_for(deployed(), rt or "all"))
        except Exception as exc:  # noqa: BLE001 — cannot ask is one answer
            return UNKNOWN, f"deployed stamp unreadable ({type(exc).__name__})"
        if not have:
            return UNKNOWN, f"{rt or 'all'} reports no deployed ref"
        got = _is_ancestor(sha, have)
        return {True: HOLDS, False: OPEN}.get(got, UNKNOWN), f"{rt or 'all'} at {have[:9]}"
    repo_name, _, tag = arg.rpartition("@")
    repo = _repo_of(repo_name)
    if repo is None:
        return UNKNOWN, f"repo {repo_name} not found"
    return (HOLDS, f"{tag} exists") if _rev(repo, f"refs/tags/{tag}") else (OPEN, f"{tag} not in {repo.name}")


def _nos_deployed():
    spec = importlib.util.spec_from_file_location("nos_deployed", REPO / "tools" / "nos_deployed.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read() -> tuple[list[dict], set[str], list[str]]:
    """(entries, ids closed by `done`, unreadable lines). A missing file is no handoffs, not UNKNOWN."""
    entries, done, bad = [], set(), []
    try:
        lines = path().read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return [], set(), []
    except OSError as exc:
        return [], set(), [f"{path()} unreadable ({type(exc).__name__})"]
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            if rec.get("done"):
                done.add(rec["id"])
            else:
                entries.append({k: rec[k] for k in ("id", "at", "kind", "title", "evidence")} | rec)
        except (ValueError, KeyError, TypeError, AttributeError):
            bad.append(f"{path()}:{n} not a handoff line")
    return entries, done, bad


def status() -> tuple[list[dict], list[str]]:
    """Every entry with `state` and `detail`, most urgent first; the deployed stamp is asked once, lazily."""
    entries, done, bad = read()
    cache: list = []

    def deployed():
        if not cache:
            cache.append(_nos_deployed().deployed())
        return cache[0]
    out = []
    for e in entries:
        state, detail = check(e, done, deployed)
        out.append(e | {"state": state, "detail": detail})
    out.sort(key=lambda e: (KINDS.index(e["kind"]) if e["kind"] in KINDS else 9, e["at"]))
    return out, bad


def add(a: argparse.Namespace) -> int:
    try:
        ev_kind, arg = parse_evidence(a.evidence)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    fields = {"title": a.title, "why": a.why or "", "cmd": a.cmd or "", "part": a.part or ""}
    for k, v in fields.items():
        if scrub_text(v) != v:
            print(f"refused: --{k} looks like it carries a secret; a handoff never stores one", file=sys.stderr)
            return 2
    if not a.title.strip():
        print("refused: --title is empty", file=sys.stderr)
        return 2
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rec = {"id": f"{a.kind}-{hashlib.sha1(f'{at}{a.title}{a.evidence}'.encode()).hexdigest()[:8]}",
           "at": at, "kind": a.kind, "evidence": a.evidence, **fields}
    if ev_kind == "landed":   # the tip now, so a branch deleted after its land still reads as landed
        rec["sha"] = _rev(REPO, f"refs/remotes/origin/{arg}")
    path().parent.mkdir(parents=True, exist_ok=True)
    with path().open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")
    print(rec["id"])
    return 0


def mark_done(ident: str) -> int:
    entries, done, _ = read()
    entry = next((e for e in entries if e["id"] == ident), None)
    if entry is None:
        print(f"refused: no handoff {ident}", file=sys.stderr)
        return 2
    if entry["evidence"] != "manual":
        print(f"refused: {ident} closes by evidence ({entry['evidence']}), never by a word", file=sys.stderr)
        return 2
    if ident not in done:
        with path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"id": ident, "done": True,
                                 "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n")
    print(f"{ident} closed")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd_name", required=True)
    p = sub.add_parser("add")
    p.add_argument("--kind", required=True, choices=KINDS)
    p.add_argument("--title", required=True)
    p.add_argument("--why")
    p.add_argument("--cmd")
    p.add_argument("--part")
    p.add_argument("--evidence", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--json", action="store_true")
    d = sub.add_parser("done")
    d.add_argument("id")
    a = ap.parse_args()
    if a.cmd_name == "add":
        return add(a)
    if a.cmd_name == "done":
        return mark_done(a.id)
    rows, bad = status()
    if a.json:
        json.dump({"handoffs": rows, "unknown": bad}, sys.stdout, indent=2, sort_keys=True, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    for r in rows:
        print(f"  {r['state']:7} {r['kind']:8} {r['id']}  {r['title']}  [{r['evidence']}: {r['detail']}]")
    for b in bad:
        print(f"  ? {b}")
    if not rows and not bad:
        print("no handoffs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

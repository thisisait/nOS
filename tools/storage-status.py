#!/usr/bin/env python3
"""READER: each storage kind nOS and its agents grow outside the estate, its size against its budget.

The kinds, roots, budgets and molt rules are state/genome/storage.yml (the one list). Per kind: size
(disk blocks, hard links once: what `du -sk` counts), budget, OVER when past it, and what `nos molt`
would shed by the rule with the size that would be left. A `proposal` (a rule awaiting the operator's
ruling) marks entries `proposed`, never `shed`; a file past `file_ceiling_mb` is named and reads OVER.
A root that does not render (a config var
that needs a filter, a relative or $HOME path), a tree it cannot read (the first path named) or a molt
rule it does not know is UNKNOWN, never ok, and an UNKNOWN kind sheds nothing. Protected paths
(nos_data_root, stacks_dir, restic_repo, ~/.nos) are never planned for shedding; a remote restic_repo
prints as its scheme only (a URL may carry user:pass), a relative one does not resolve. A config that
does not parse is named by file and line only (its text may hold a credential).
Exit 0 whatever it finds.

    Usage: tools/storage-status.py [--json]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import stat
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import jinja2
import yaml
from jinja2 import meta

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nos_identity  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
GENOME = REPO / "state" / "genome" / "storage.yml"
REMOTE = re.compile(r"(sftp|rest|s3|azure|gs|swift|b2|rclone):")  # restic reads any other value as a local path
STAMP = re.compile(r"-(\d{8}T\d{6}Z)\.tar\.gz$")  # tasks/one-way-upgrade-guard.yml names its copies so
DAY = 86400


def _layers() -> dict:
    merged: dict = {}
    for p in nos_identity.layer_paths():
        with p.open(encoding="utf-8") as f:  # a stream: the error mark names the file
            doc = yaml.safe_load(f)
        merged.update(doc if isinstance(doc, dict) else {})
    return merged


def render(text: str, merged: dict, home: str) -> str | None:
    """A genome path through the config layers and the HOME fact; None when it does not render."""
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    ctx: dict = {"ansible_facts": {"env": {"HOME": home}}}
    for _ in range(8):
        if "{{" not in text:
            return text.rstrip("/") or None
        try:
            names = meta.find_undeclared_variables(env.parse(text))
            ctx.update({n: merged[n] for n in names if isinstance(merged.get(n), str)})
            text = env.from_string(text).render(ctx)
        except Exception:  # noqa: BLE001 — a filter or fact we lack: unknown, not a crash
            return None
    return None


def protected(merged: dict, home: str) -> dict[str, str | None]:
    """The estate's own homes; None = it did not render (the limb refuses to act)."""
    out = {n: render(str(merged.get(n, "")), merged, home) for n in ("nos_data_root", "stacks_dir")}
    if merged.get("restic_repo"):  # set but unrenderable or relative = None; a remote (s3:, sftp:...) = its scheme
        restic = render(str(merged["restic_repo"]), merged, home)
        if restic and REMOTE.match(restic):
            out["restic_repo"] = restic.split(":", 1)[0] + ": (remote)"
        else:
            local = re.sub(r"^~(?=/|$)", home, (restic or "").removeprefix("local:"))
            out["restic_repo"] = local if os.path.isabs(local) else None
    out["~/.nos"] = os.path.join(home, ".nos")
    return out


def guard_paths(guard: dict) -> list[str]:
    """The protected paths that are local: a remote repo cannot sit under a molt root."""
    return [os.path.realpath(p) for p in guard.values() if p and os.path.isabs(p)]


def measure(path: str, ceiling: int = 0, big: list | None = None) -> tuple[int, float, list[str]]:
    """(kb, newest mtime, unreadable paths) of a tree, symlinks not followed, a hard link once.
    Each regular file larger than `ceiling` bytes lands in `big` as (bytes, path)."""
    seen, total, newest, errs = set(), 0, 0.0, []

    def add(st, p):
        nonlocal total, newest
        newest = max(newest, st.st_mtime)
        if ceiling and big is not None and stat.S_ISREG(st.st_mode) and st.st_size > ceiling:
            big.append((st.st_size, p))
        if st.st_nlink > 1 and not stat.S_ISDIR(st.st_mode):
            if (st.st_dev, st.st_ino) in seen:
                return
            seen.add((st.st_dev, st.st_ino))
        total += st.st_blocks * 512

    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0.0, [path]
    add(st, path)
    if stat.S_ISDIR(st.st_mode):
        for root, dirs, files in os.walk(path, onerror=lambda e: errs.append(e.filename)):
            for n in dirs + files:
                try:
                    add(os.lstat(os.path.join(root, n)), os.path.join(root, n))
                except OSError:
                    errs.append(os.path.join(root, n))
    return total // 1024, newest, errs


def owg_services() -> list[str]:
    """The one-way guard's service names, from the roles that call it (longest first)."""
    names = set()
    for f in REPO.glob("roles/*/tasks/*.yml"):
        names |= set(re.findall(r"^\s*owg_name:\s*([\w.]+)\s*$", f.read_text(encoding="utf-8"), re.M))
    return sorted(names, key=len, reverse=True)


def _within(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip("/") + "/")


def _unlistable(d: str) -> bool:
    try:
        os.listdir(d)  # os.access can call a TCC-blocked macOS dir readable
        return False
    except NotADirectoryError:
        return False
    except OSError:
        return True


RULES = ("age_days", "keep_newest_per", "keep_newest")  # the keys that shed; `by` only says who does


def rule_error(molt: dict, proposal: bool = False) -> str:
    """'' for a rule this reader knows; anything else sheds nothing (never falls to the age rule).
    A proposal must say `proposed: true`; a live molt rule must not."""
    known = {"by": ("owner",), "keep_newest_per": ("version", "service")}
    bad = [f"{key}: {v!r}" for key, v in molt.items()
           if key not in (*known, "proposed", "age_days", "keep_newest") or (key in known and v not in known[key])
           or (key == "proposed" and (v is not True or not proposal))
           or (key in ("age_days", "keep_newest") and (isinstance(v, bool) or not isinstance(v, int) or v < 1))]
    if proposal and molt.get("proposed") is not True:
        bad.append("proposed: true missing")
    what = "proposal" if proposal else "molt rule"
    return f"{what} not understood ({', '.join(bad)}): sheds nothing" if bad else ""


def decide(entries: list, rule: dict, flag: str, real: str, protect: list[str], now: float) -> None:
    """Set ent[flag] ('shed', or 'proposed' for a rule awaiting a ruling) and its reason by one rule."""
    note, age, kept_newest = ("why" if flag == "shed" else "proposed_why"), rule.get("age_days", 0), {}
    services, rule_s = owg_services() if rule.get("keep_newest_per") else [], f" (rule {age} d)" if age else ""
    for ent in entries:
        p, ent[flag] = ent["path"], False
        rp = os.path.realpath(p)
        if os.path.islink(p) or not _within(rp, real) or rp == real:
            ent[note] = "a symlink or outside its root: kept"
        elif any(_within(rp, g) or _within(g, rp) for g in protect):
            ent[note] = "protected"
        elif rule.get("keep_newest_per"):
            base = os.path.basename(p)
            m = STAMP.search(base)
            svc = next((s for s in services if base.startswith(s + "-")), None)
            ver = base[len(svc) + 1:m.start()] if m and svc else ""
            if not ver or ver == "unknown":  # each -unknown- copy may be a different data state
                ent[note] = "name not <service>-<version>-<stamp>.tar.gz, or version unknown: kept"
                continue
            made = datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).timestamp()
            key = svc if rule["keep_newest_per"] == "service" else f"{svc}-{ver}"
            ent.update(copy_of=key, age_days=round((now - made) / DAY, 1))
            if key not in kept_newest or made > kept_newest[key][0]:
                kept_newest[key] = (made, ent)
        else:
            ent[flag] = ent["age_days"] >= age
            ent[note] = f"untouched {ent['age_days']} d{rule_s}"
    for key, (_, newest_ent) in kept_newest.items():
        for ent in entries:
            if ent.get("copy_of") == key:
                ent[flag] = ent is not newest_ent and ent["age_days"] >= age
                ent[note] = (f"newest copy of {key}" if ent is newest_ent
                             else f"{ent['age_days']} d old, a newer {key} copy exists{rule_s}")
    if rule.get("keep_newest"):
        for ent in sorted(entries, key=lambda e: e["age_days"])[:rule["keep_newest"]]:
            if ent[flag]:
                ent.update({flag: False, note: f"one of the newest {rule['keep_newest']}"})


def plan_kind(name: str, k: dict, merged: dict, home: str, guard: dict, now: float) -> dict:
    molt, prop = k.get("molt") or {}, k.get("proposal")
    if not isinstance(molt, dict):
        molt = {"molt": molt}
    if prop is not None and not isinstance(prop, dict):
        prop = {"proposal": prop}
    row = {"kind": name, "owner": k.get("owner", ""), "budget_kb": int(float(k["budget_gb"]) * 1024 ** 2),
           "molt": molt, "proposal": prop, "root": None, "status": "UNKNOWN", "why": "", "size_kb": 0, "entries": []}
    root = render(str(k.get("root", "")), merged, home)
    real = os.path.realpath(root) if root else ""
    if not root or not os.path.isabs(root) or real in ("/", os.path.realpath(home)):
        row["why"] = f"root does not render to a path of its own: {k.get('root')!r}"
        return row
    row["root"] = root
    if not os.path.lexists(root):
        row.update(status="absent", why="nothing grown here")
        return row
    pats = k.get("entries") or []
    paths = sorted({p for pat in pats for p in glob.glob(os.path.join(glob.escape(root), pat))}) if pats else [root]
    # glob sees nothing in a dir it cannot list: the root and each parent a pattern walks through
    parents = {root} | {d for pat in pats if os.path.dirname(pat)
                        for d in glob.glob(os.path.join(glob.escape(root), os.path.dirname(pat)))}
    errs = [d for d in sorted(parents) if _unlistable(d)] if pats else []
    bad_rule = rule_error(molt) or (rule_error(prop, proposal=True) if prop is not None else "")
    ceiling, big = int(float(k.get("file_ceiling_mb") or 0) * 1024 ** 2), []
    for p in paths:
        kb, newest, e = measure(p, ceiling, big)
        errs += e
        row["entries"].append({"path": p, "kb": kb, "age_days": round((now - newest) / DAY, 1), "shed": False, "why": ""})
    row["by_owner"] = not pats or molt.get("by") == "owner" or not any(molt.get(r) for r in RULES)
    protect = guard_paths(guard)
    if bad_rule:
        for ent in row["entries"]:
            ent["why"] = "rule not understood: kept"
    else:
        if not row["by_owner"]:
            decide(row["entries"], molt, "shed", real, protect, now)
        else:
            for ent in row["entries"]:
                ent["why"] = "the owner sheds it"
        if prop and pats:
            decide(row["entries"], prop, "proposed", real, protect, now)
    if errs:  # an age read from part of a tree is a guess: an UNKNOWN kind sheds nothing
        for ent in (e for e in row["entries"] if e["shed"] or e.get("proposed")):
            ent.update(shed=False, proposed=False, why="kind UNKNOWN: kept")
    row["size_kb"] = sum(e["kb"] for e in row["entries"])
    row["shed_kb"] = sum(e["kb"] for e in row["entries"] if e["shed"])
    row["proposed_kb"] = sum(e["kb"] for e in row["entries"] if e.get("proposed"))
    row["after_kb"] = row["size_kb"] - row["shed_kb"]
    row["big_files"] = [{"path": p, "kb": b // 1024} for b, p in sorted(big, reverse=True)]
    if bad_rule:
        row.update(status="UNKNOWN", why=bad_rule, rule_error=bad_rule)
    elif errs:
        row.update(status="UNKNOWN", why=f"{len(errs)} path(s) unreadable, first {errs[0]}: size is a floor")
    elif big:
        row.update(status="OVER", why=f"{len(big)} file(s) past the {k['file_ceiling_mb']} M per-file ceiling,"
                                      f" largest {gb(max(big)[0] // 1024)} {max(big)[1]}")
    else:
        row["status"] = "OVER" if row["size_kb"] > row["budget_kb"] else "ok"
    return row


def survey(home: str | None = None) -> dict:
    home = home or os.path.expanduser("~")
    try:
        genome = yaml.safe_load(GENOME.read_text(encoding="utf-8")) or {}
        merged = _layers()
    except (OSError, yaml.YAMLError) as e:  # never str(e): PyYAML quotes the line, a restic_repo may hold user:pass
        m = getattr(e, "problem_mark", None)
        where = f"{m.name} line {m.line + 1}" if m else getattr(e, "filename", None) or "?"
        return {"status": "UNKNOWN", "why": f"genome or config unreadable: {type(e).__name__} at {where}",
                "kinds": [], "protected": {}}
    guard = protected(merged, home)
    now = time.time()
    kinds = [plan_kind(n, k, merged, home, guard, now) for n, k in (genome.get("kinds") or {}).items()]
    st = "UNKNOWN" if not kinds or any(k["status"] == "UNKNOWN" for k in kinds) else (
        "OVER" if any(k["status"] == "OVER" for k in kinds) else "ok")
    return {"status": st, "kinds": kinds, "protected": guard}


def gb(kb: int) -> str:
    return f"{kb / 1024 ** 2:.1f}G"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    rep = survey()
    if a.json:
        print(json.dumps(rep, indent=2))
        return 0
    for k in rep["kinds"]:
        shed = [e for e in k["entries"] if e["shed"]]
        prop = [e for e in k["entries"] if e.get("proposed")]
        tail = (f"molt sheds {len(shed)} ({gb(k.get('shed_kb', 0))}) -> {gb(k.get('after_kb', 0))}" if shed
                else f"a ruling would shed {len(prop)} ({gb(k.get('proposed_kb', 0))})" if prop
                else "a file past its ceiling" if k.get("big_files")
                else "its owner sheds it" if k["status"] == "OVER" and k.get("by_owner")
                else "no molt rule reaches it" if k["status"] == "OVER" else "")
        print(f"{k['status']:7} {k['kind']:25} {gb(k['size_kb']):>7} / {gb(k['budget_kb']):>5}  {tail:32} {k['root'] or ''}"
              + (f"  ({k['why']})" if k["why"] else ""))
    over = [k for k in rep["kinds"] if k["status"] == "OVER"]
    lever = any(e["shed"] for k in over for e in k["entries"])
    print(f"storage: {rep['status']}" + (f": {len(over)} kind(s) past budget" if over else "")
          + (", `nos molt` for the plan" if lever else "")
          + (f" ({rep['why']})" if rep.get("why") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())

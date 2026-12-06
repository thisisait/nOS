#!/usr/bin/env python3
"""READER: each storage kind nOS and its agents grow outside the estate, its size against its budget.

The kinds, roots, budgets and molt rules are state/genome/storage.yml (the one list). Per kind: size
(disk blocks, hard links once: what `du -sk` counts), budget, OVER when past it, and what `nos molt`
would shed by the rule with the size that would be left. A root that does not render (a config var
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


def measure(path: str) -> tuple[int, float, list[str]]:
    """(kb, newest mtime, unreadable paths) of a tree, symlinks not followed, a hard link once."""
    seen, total, newest, errs = set(), 0, 0.0, []

    def add(st):
        nonlocal total, newest
        newest = max(newest, st.st_mtime)
        if st.st_nlink > 1 and not stat.S_ISDIR(st.st_mode):
            if (st.st_dev, st.st_ino) in seen:
                return
            seen.add((st.st_dev, st.st_ino))
        total += st.st_blocks * 512

    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0.0, [path]
    add(st)
    if stat.S_ISDIR(st.st_mode):
        for root, dirs, files in os.walk(path, onerror=lambda e: errs.append(e.filename)):
            for n in dirs + files:
                try:
                    add(os.lstat(os.path.join(root, n)))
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


def rule_error(molt: dict) -> str:
    """'' for a molt rule this reader knows; anything else sheds nothing (never falls to the age rule)."""
    known = {"by": ("owner",), "keep_newest_per": ("version",)}
    bad = [f"{key}: {v!r}" for key, v in molt.items()
           if key not in (*known, "age_days") or (key in known and v not in known[key])
           or (key == "age_days" and (isinstance(v, bool) or not isinstance(v, int) or v < 1))]
    return f"molt rule not understood ({', '.join(bad)}): sheds nothing" if bad else ""


def plan_kind(name: str, k: dict, merged: dict, home: str, guard: dict, now: float) -> dict:
    molt = k.get("molt") or {}
    if not isinstance(molt, dict):
        molt = {"molt": molt}
    row = {"kind": name, "owner": k.get("owner", ""), "budget_kb": int(float(k["budget_gb"]) * 1024 ** 2),
           "molt": molt, "root": None, "status": "UNKNOWN", "why": "", "size_kb": 0, "entries": []}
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
    services, kept_newest, protect, bad_rule = owg_services(), {}, guard_paths(guard), rule_error(molt)
    for p in paths:
        kb, newest, e = measure(p)
        errs += e
        ent = {"path": p, "kb": kb, "age_days": round((now - newest) / DAY, 1), "shed": False, "why": ""}
        row["entries"].append(ent)
        if bad_rule:
            ent["why"] = "molt rule not understood: kept"
            continue
        if not pats or molt.get("by") == "owner" or not molt.get("age_days"):
            ent["why"] = "the owner sheds it"
            continue
        rp = os.path.realpath(p)
        if os.path.islink(p) or not _within(rp, real) or rp == real:
            ent["why"] = "a symlink or outside its root: kept"
        elif any(_within(rp, g) or _within(g, rp) for g in protect):
            ent["why"] = "protected"
        elif molt.get("keep_newest_per") == "version":
            base = os.path.basename(p)
            m = STAMP.search(base)
            svc = next((s for s in services if base.startswith(s + "-")), None)
            ver = base[len(svc) + 1:m.start()] if m and svc else ""
            if not ver or ver == "unknown":  # each -unknown- copy may be a different data state
                ent["why"] = "name not <service>-<version>-<stamp>.tar.gz, or version unknown: kept"
                continue
            made = datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).timestamp()
            ent.update(copy_of=f"{svc}-{ver}", age_days=round((now - made) / DAY, 1))
            if ent["copy_of"] not in kept_newest or made > kept_newest[ent["copy_of"]][0]:
                kept_newest[ent["copy_of"]] = (made, ent)
        else:
            ent["shed"] = ent["age_days"] >= molt["age_days"]
            ent["why"] = f"untouched {ent['age_days']} d (rule {molt['age_days']} d)"
    for copy_of, (_, newest_ent) in kept_newest.items():
        for ent in row["entries"]:
            if ent.get("copy_of") == copy_of:
                ent["shed"] = ent is not newest_ent and ent["age_days"] >= molt["age_days"]
                ent["why"] = (f"newest copy of {copy_of}" if ent is newest_ent
                              else f"{ent['age_days']} d old, a newer {copy_of} copy exists (rule {molt['age_days']} d)")
    if errs:  # an age read from part of a tree is a guess: an UNKNOWN kind sheds nothing
        for ent in (e for e in row["entries"] if e["shed"]):
            ent.update(shed=False, why="kind UNKNOWN: kept")
    row["size_kb"] = sum(e["kb"] for e in row["entries"])
    row["shed_kb"] = sum(e["kb"] for e in row["entries"] if e["shed"])
    row["after_kb"] = row["size_kb"] - row["shed_kb"]
    row["by_owner"] = not pats or molt.get("by") == "owner" or not molt.get("age_days")
    if bad_rule:
        row.update(status="UNKNOWN", why=bad_rule, rule_error=bad_rule)
    elif errs:
        row.update(status="UNKNOWN", why=f"{len(errs)} path(s) unreadable, first {errs[0]}: size is a floor")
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
        tail = (f"molt sheds {len(shed)} ({gb(k.get('shed_kb', 0))}) -> {gb(k.get('after_kb', 0))}" if shed
                else "its owner sheds it" if k["status"] == "OVER" and k.get("by_owner")
                else "no molt rule reaches it" if k["status"] == "OVER" else "")
        print(f"{k['status']:7} {k['kind']:18} {gb(k['size_kb']):>7} / {gb(k['budget_kb']):>5}  {tail:32} {k['root'] or ''}"
              + (f"  ({k['why']})" if k["why"] else ""))
    over = [k for k in rep["kinds"] if k["status"] == "OVER"]
    lever = any(e["shed"] for k in over for e in k["entries"])
    print(f"storage: {rep['status']}" + (f": {len(over)} kind(s) past budget" if over else "")
          + (", `nos molt` for the plan" if lever else "")
          + (f" ({rep['why']})" if rep.get("why") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())

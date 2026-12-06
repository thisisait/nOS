#!/usr/bin/env python3
"""`nos evacuate <dest>`: copy what a host reinstall erases and the estate cannot re-derive.

Row host-evacuation (operator 2026-12-06). The set is derived, not typed:
  tasks/removal-set.yml `_uninstall_source` (what remove=all takes: ~/.nos, organ homes, backups, acme),
  rendered against the layers and this $HOME; a path on another disk than $HOME (nos_data_root on an SSD)
  is already safe and only named. Plus ~/.ssh, ~/agents (user content), the seed repo (NOS_SEED_DIR),
  the mkcert CA only when tenant_domain is local, and the source of every installed apps/*.yml whose
  image has no registry (built here), with its build line.

  nos evacuate <dest>             dry run: each source and how many files it would copy; writes nothing
  nos evacuate <dest> --confirm   ~/.nos/backup.sh first, then rsync -a (never --delete), then the dry run
                                  again: anything still missing is printed and exits 1; RESTORE.txt at <dest>

Sockets, fifos and devices are excluded by name (macOS rsync is openrsync). Nothing is ever deleted.
Exit: 0 done / dry run; 1 incomplete (backup.sh failed, a copy failed, a source unknown or still missing);
64 usage (dest inside a source).
"""
from __future__ import annotations

import argparse
import os
import platform
import stat
import subprocess
import sys
from pathlib import Path

import jinja2
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
import nos_identity as ni  # noqa: E402

#: Rebuildable trees inside a source repo (seed, app sources): not copied.
BUILD_OUTPUT = ("node_modules", ".venv", "target", ".svelte-kit", "worktrees")  # each pruned dir is printed

RESTORE = """Restore order on the reinstalled host (docs/host-evacuation.md):
  1. Mount the disk that held nos_data_root (and the Docker disk) at the SAME path as before.
  2. Copy home/ back, before anything else:  rsync -a <dest>/home/ ~/
     (~/.nos: secrets.yml and the estate clone {estate} with config.yml + credentials.yml;
     ~/.ssh, organ homes, backups, and the mkcert CA when one was copied)
  3. Bootstrap from the estate clone, it keeps that config.yml:  cd {estate} && ./bootstrap.sh
  4. First converge from there:  ansible-playbook main.yml   (installs `nos`; the Keychain custody is
     rewritten from ~/.nos/secrets.yml, the medulla's pair is minted fresh)
  5. With apps built here, step 4 stops at the apps image preflight ("cannot be resolved"): Docker is up by
     then, so run each build line below, then  nos  again
  6. Only for service data that was lost: docs/restore-runbook.md. Verify: tools/red-status.py, nos smoke --strict.
"""

def ctx(home: Path) -> dict:
    """The layers (config.yml last) with the Jinja rendered against this $HOME."""
    raw: dict = {}
    for p in ni.layer_paths():
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        raw.update(doc if isinstance(doc, dict) else {})
    out = {k: v for k, v in raw.items() if isinstance(v, (str, int, bool, list))}
    out["ansible_facts"] = {"env": {"HOME": str(home)}, "machine": platform.machine(), "system": platform.system()}
    env = jinja2.Environment()
    for _ in range(6):
        for k, v in list(out.items()):
            if isinstance(v, str) and "{{" in v:
                try:
                    out[k] = env.from_string(v).render(out)
                except Exception:  # noqa: BLE001 — unrenderable stays as written; its path reads UNKNOWN
                    continue
    return out


def uninstall_source(c: dict) -> list[str]:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    for t in yaml.safe_load((REPO / "tasks/removal-set.yml").read_text(encoding="utf-8")) or []:
        facts = t.get("ansible.builtin.set_fact") or {}
        if "_uninstall_source" in facts:
            out = []
            for x in facts["_uninstall_source"]:
                try:
                    out.append(env.from_string(x).render(c))
                except Exception:  # noqa: BLE001
                    out.append(x)
            return out
    return []


def local_image(ref: str) -> bool:
    """No registry host in the ref: the first path part carries no '.' or ':' and is not localhost."""
    first = ref.split("/", 1)[0] if "/" in ref else ""
    return not ("." in first or ":" in first or first == "localhost")


def app_sources(c: dict, home: Path, given: dict[str, str]) -> list[tuple[str, str, Path | None, str]]:
    """(app, its images, source dir or None, build line) for each installed app with a locally built image."""
    out = []
    for name in ni.installed_apps(c):
        doc = yaml.safe_load((REPO / "apps" / f"{name}.yml").read_text(encoding="utf-8")) or {}
        images = [str(v["image"]) for v in ((doc.get("compose") or {}).get("services") or {}).values()
                  if isinstance(v, dict) and v.get("image") and local_image(str(v["image"]))]
        if not images:
            continue
        homepage = str((doc.get("meta") or {}).get("homepage") or "").rstrip("/").removesuffix(".git")
        tail = "/".join(homepage.split("/")[-2:]) if homepage.count("/") >= 4 else ""
        src = Path(given[name]).expanduser() if name in given else None
        if src is not None and not src.is_dir():
            out.append((name, ", ".join(images), None, f"UNKNOWN source: {src} is not a directory"))
            continue
        if src is None and tail:  # the checkout under ~/projects whose origin url is the homepage repo
            src = next((d for d in sorted((home / "projects").glob("*")) if any(
                "url" in ln and ln.strip().removesuffix(".git").endswith(tail)
                for ln in _read(d / ".git" / "config").splitlines())), None)
        if src is None:
            build = f"UNKNOWN source: pass --app-source {name}=PATH"
        elif (src / "Dockerfile").is_file() and len(images) == 1:
            build = f"cd {src} && docker build -t {images[0]} ."
        else:
            build = f"build {', '.join(images)} from {src} as that project says (no single root Dockerfile)"
        out.append((name, ", ".join(images), src, build))
    return out


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def specials(src: Path, prune: tuple[str, ...], pruned: list | None = None) -> list[str]:
    """Anchored excludes for every socket, fifo or device under src (rsync must neither copy nor follow them)."""
    out = []
    for root, dirs, files in os.walk(src):
        if pruned is not None:
            pruned += [str(Path(root, d).relative_to(src)) for d in dirs if d in prune]
        dirs[:] = [d for d in dirs if d not in prune]
        for f in files:
            p = Path(root) / f
            try:
                mode = os.lstat(p).st_mode
            except OSError:
                continue
            if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                out.append("/" + str(p.relative_to(src)))
    return out


def rsync(src: Path, dst: Path, prune: tuple[str, ...], dry: bool, pruned: list | None = None) -> tuple[int, list[str]]:
    """(rc, the files rsync would still copy; on rc != 0 its last stderr lines). A dir's own line is not a file."""
    args = ["/usr/bin/rsync" if Path("/usr/bin/rsync").exists() else "rsync", "-a"]
    args += ["-n", "-i"] if dry else []
    for x in [*prune, *(specials(src, prune, pruned) if src.is_dir() else [])]:
        args += ["--exclude", x]
    a, b = (f"{src}/", f"{dst}/") if src.is_dir() else (str(src), str(dst))
    r = subprocess.run([*args, a, b], capture_output=True, text=True, errors="replace")
    if r.returncode:
        return r.returncode, r.stderr.strip().splitlines()[-3:]
    return 0, [ln for ln in r.stdout.splitlines() if dry and ln[1:2] != "d" and ln.strip()]


def plan(home: Path, given: dict[str, str]) -> tuple[list[tuple[str, Path, tuple[str, ...]]], list[str], list]:
    """(sources to copy, notes, app rows)."""
    c = ctx(home)
    notes, items = [], []
    hdev = home.stat().st_dev
    paths = [*uninstall_source(c), str(home / ".ssh"), str(home / "agents")]
    seed = Path(os.environ.get("NOS_SEED_DIR") or home / "projects" / "nos-seed").expanduser()
    tenant = str(c.get("tenant_domain") or "")
    if ni.is_local_host(tenant):
        caroot = os.environ.get("CAROOT") or str(home / "Library" / "Application Support" / "mkcert")
        paths.append(caroot)
        notes.append(f"mkcert CA: tenant_domain {tenant} is local, its CA is copied" if Path(caroot).is_dir()
                     else f"!! tenant_domain {tenant} is local but there is no mkcert CA at {caroot}")
    else:
        notes.append(f"mkcert CA: tenant_domain {tenant or 'UNKNOWN'} is public, no local CA to keep")
    apps = app_sources(c, home, given)
    srcs = [seed, *(s for _, _, s, _ in apps if s)]
    for p in [*paths, *map(str, srcs)]:
        if "{{" in p or not p.startswith("/"):
            notes.append(f"!! UNKNOWN path (did not render), copy it yourself if it is on this disk: {p}")
            continue
        path = Path(p.rstrip("/"))
        if not path.exists() and not path.is_symlink():
            continue
        if path.lstat().st_dev != hdev:
            notes.append(f"already off this disk, not copied: {path}")
            continue
        if not path.is_relative_to(home):
            notes.append(f"outside $HOME, not copied (the converge installs it, or copy it yourself): {path}")
            continue
        prune = BUILD_OUTPUT if path in srcs else ()
        items.append((str(path), path, prune))
    keep = []  # drop a path nested inside another listed one
    for s, path, prune in sorted(set(items), key=lambda i: i[0]):
        if not any(path.is_relative_to(k) for _, k, _ in keep):
            keep.append((s, path, prune))
    return [(s, p, pr) for s, p, pr in keep], notes, apps


def target(dest: Path, home: Path, src: Path) -> Path:
    return dest / "home" / src.relative_to(home)


def main() -> int:
    ap = argparse.ArgumentParser(prog="nos evacuate", description=__doc__.split("\n\n")[0])
    ap.add_argument("dest")
    ap.add_argument("--confirm", action="store_true", help="run backup.sh, copy, verify (default: dry run)")
    ap.add_argument("--app-source", action="append", default=[], metavar="APP=PATH",
                    help="the source dir of a locally built app the homepage does not find")
    a = ap.parse_args()
    home = Path.home()
    dest = Path(a.dest).expanduser().resolve()
    if any("=" not in x for x in a.app_source):
        print("nos evacuate: --app-source takes APP=PATH", file=sys.stderr)
        return 64
    given = dict(x.split("=", 1) for x in a.app_source)
    items, notes, apps = plan(home, given)
    for _, src, _ in items:
        if dest.is_relative_to(src.resolve()):
            print(f"nos evacuate: {dest} lies inside a source ({src}); pick a dest outside it", file=sys.stderr)
            return 64
    probe = next((p for p in [dest, *dest.parents] if p.exists()), Path("/"))
    if probe.stat().st_dev == home.stat().st_dev:
        print(f"WARNING: {dest} is on the same disk as {home}: a reinstall erases it too")
    print(f"== nos evacuate -> {dest} ({'COPY' if a.confirm else 'dry run, nothing written'})")
    for n in notes:
        print(f"   {n}")
    bad = sum(n.startswith("!!") for n in notes)
    if a.confirm:
        bsh = home / ".nos" / "backup.sh"
        rc = subprocess.run([str(bsh)]).returncode if bsh.is_file() else None
        if rc != 0:
            bad += 1
            print(f"!! backup.sh {'absent at ' + str(bsh) if rc is None else 'exited ' + str(rc)}: the copy still runs")
        if not dest.exists():
            dest.mkdir(parents=True, mode=0o700)  # it holds secrets.yml; an existing dir keeps its mode
        elif dest.stat().st_mode & 0o077:
            print(f"WARNING: {dest} is readable by others; the copy holds secrets.yml and credentials.yml")
        for _, src, prune in items:
            dst = target(dest, home, src)
            dst.parent.mkdir(parents=True, exist_ok=True)
            rc, err = rsync(src, dst, prune, dry=False)
            if rc != 0:
                bad += 1
                print(f"!! rsync rc={rc}: {src}\n      " + "\n      ".join(err))
    for _, src, prune in items:
        pruned: list = []
        rc, missing = rsync(src, target(dest, home, src), prune, dry=True, pruned=pruned)
        state = "ok" if rc == 0 and not missing else ("MISSING" if a.confirm else "to copy")
        if rc != 0:
            state = f"rsync rc={rc}"
        if a.confirm and state != "ok":
            bad += 1  # a file that changed during the copy lands here: --confirm again copies the difference
        print(f"   {state:8} {len(missing) if rc == 0 else 0:6} files  {src}")
        for x in (missing if rc else pruned):
            print(f"      {'' if rc else 'build output, not copied: '}{x}")
    print("== locally built app images")
    for name, image, src, build in apps:
        if src is None:
            bad += 1
        print(f"   {name}: {image}\n      {build}")
    if not apps:
        print("   none (every installed app pulls from a registry)")
    est = ni.estate_dir()
    restore = RESTORE.format(estate=f"~/{est.relative_to(home)}" if est.is_relative_to(home) else est)
    print(restore)
    if a.confirm:
        (dest / "RESTORE.txt").write_text(restore + "".join(f"  build {n}: {b}\n" for n, _, _, b in apps))
        print(f"== {'INCOMPLETE: ' + str(bad) + ' problem(s) above' if bad else 'done'}; {dest}/RESTORE.txt")
    return 1 if (a.confirm and bad) else 0


if __name__ == "__main__":
    sys.exit(main())

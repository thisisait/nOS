#!/usr/bin/env python3
"""`nos evacuate <dest>`: carry what a host reinstall erases and the estate cannot re-derive.

Row host-evacuation (operator 2026-12-06). Two parts, one destination:
  <dest>/spore/  the secrets, SEALED by tools/spore/nos-spore.sh (AES-256 image, passphrase typed
                 by you): secrets.yml, config.yml + credentials.yml where the converge resolves
                 them (nos_identity.operator_file) and the checkout's own copy, ~/.ssh, the mkcert CA
                 and the rest `--list` names.
  <dest>/home/   everything else, copied in the open: tasks/removal-set.yml `_uninstall_source`
                 rendered against the layers and this $HOME (a path on another volume is only named),
                 ~/agents, ~/.cache/nos-roadmap-loop, ~/nos-exit-audit, the seed repo (NOS_SEED_DIR),
                 every non-git entry directly under ~/projects, the source of every
                 installed apps/*.yml whose image has no registry, and every microbiome member's repo.

  nos evacuate <dest>             dry run: the spore's inventory and unmet preconditions, each open source
  nos evacuate <dest> --confirm   backup.sh (once per dest; --backup reruns it), seal the spore (again only
                                  when its list or secrets.yml changed since), rsync -a (never --delete),
                                  re-check; RESTORE.txt at <dest>
Exit: 0 done / dry run; 1 incomplete (backup.sh, the seal or a copy failed, an app source unknown);
2 refused, nothing written (the derivation came out empty or unrendered, the spore refuses the dest,
a precondition of the seal is unmet, config.yml and credentials.yml resolve to different dirs); 64 usage.
"""
from __future__ import annotations

import argparse
import os
import platform
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import jinja2
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "files/anatomy"))
import nos_identity as ni  # noqa: E402
from module_utils import nos_microbiome as nm  # noqa: E402
from nos_sso import mkcert_root_ca  # noqa: E402

SPORE = REPO / "tools" / "spore" / "nos-spore.sh"
#: Rebuildable trees inside a source repo (seed, app sources): not copied, never pruned inside .git.
BUILD_OUTPUT = ("node_modules", ".venv", "target", ".svelte-kit", "worktrees")

RESTORE = """Restore order on the reinstalled host (docs/host-evacuation.md; not yet rehearsed end to end):
  1. Mount the disk that held nos_data_root (and the Docker disk) at the SAME path as before.
  2. Grow the secrets and repos back from the spore (its passphrase):  bash {dest}/spore/germinate.sh --confirm
     (~/.nos secrets, config.yml + credentials.yml into the estate clone {estate} and the checkout, ~/.ssh,
     the CA, every repo)
  3. Then the open copy, never over what step 2 placed:  rsync -a --ignore-existing {dest}/home/ ~/
  4. First converge:  cd {estate} && ansible-playbook main.yml   (installs `nos`; the Keychain custody is
     rewritten from ~/.nos/secrets.yml, the medulla's pair is minted fresh)
  5. With apps built here, step 4 stops at the apps image preflight ("cannot be resolved"): Docker is up by
     then, so run each build line below, then  nos  again
  6. Service data in $HOME outside nos_data_root comes back from the backup: docs/restore-runbook.md.
     Verify: tools/red-status.py, nos smoke --strict.
"""


class Refuse(Exception):
    """The derivation cannot be trusted: exit 2, never 'done'."""


def ctx(home: Path) -> dict:
    """The layers (config.yml last) with the Jinja rendered against this $HOME; an undefined name stays unrendered."""
    raw: dict = {}
    for p in ni.layer_paths():
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        raw.update(doc if isinstance(doc, dict) else {})
    out = {k: v for k, v in raw.items() if isinstance(v, (str, int, bool, list))}
    out["ansible_facts"] = {"env": {"HOME": str(home)}, "machine": platform.machine(), "system": platform.system()}
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    for _ in range(6):
        for k, v in list(out.items()):
            if isinstance(v, str) and "{{" in v:
                try:
                    out[k] = env.from_string(v).render(out)
                except Exception:  # noqa: BLE001 — stays as written; a path using it is refused
                    continue
    return out


def uninstall_source(c: dict) -> list[str]:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    for t in yaml.safe_load((REPO / "tasks/removal-set.yml").read_text(encoding="utf-8")) or []:
        facts = t.get("ansible.builtin.set_fact") or {}
        for x in facts.get("_uninstall_source") or []:
            try:
                yield env.from_string(x).render(c)
            except Exception:  # noqa: BLE001
                yield x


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
    # A microbiome member's manifest is not in apps/; its repo is the source (one may have no remote).
    for mem in c.get("microbiome") or []:
        label = str(mem.get("name") if isinstance(mem, dict) else mem)
        try:
            m = nm.members([mem])[0]
            text = nm.show(m, nm.resolve(m), f"{m['name']}.yml")
            if text is None:
                raise nm.MemberError(label, f"nos/{label}.yml is not in {m['ref']}")
            doc = yaml.safe_load(text) or {}
        except (nm.MemberError, yaml.YAMLError) as exc:
            out.append((label, "?", None, f"UNKNOWN source: microbiome member unreadable: {exc}"))
            continue
        images = [str(v["image"]) for v in ((doc.get("compose") or {}).get("services") or {}).values()
                  if isinstance(v, dict) and v.get("image")]
        src = Path(m["repo"])
        if (src / "Dockerfile").is_file() and len(images) == 1:
            build = f"cd {src} && docker build -t {images[0]} ."
        else:
            build = f"build {', '.join(images)} from {src} as that project says (no single root Dockerfile)"
        out.append((m["name"], ", ".join(images), src, build))
    return out


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def excludes(src: Path, prune: tuple[str, ...], sealed: list[Path], pruned: list) -> list[str]:
    """Anchored rsync excludes: what the spore seals, each pruned build dir (appended to pruned; never
    inside .git), and every socket, fifo or device (rsync must neither copy nor follow them)."""
    out = [f"/{s.relative_to(src)}{'/' if s.is_dir() else ''}" for s in sealed if s.is_relative_to(src)]
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        if ".git" not in rel.parts:
            cut = [d for d in dirs if d in prune]
            pruned += [str(rel / d) for d in cut]
            out += [f"/{rel / d}/" for d in cut]
            dirs[:] = [d for d in dirs if d not in prune]
        for f in files:
            try:
                mode = os.lstat(Path(root, f)).st_mode
            except OSError:
                continue
            if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                out.append(f"/{rel / f}")
    return out


#: A source file gone when rsync opened it: openrsync `error: <path>: open (2) in <cwd>: No such file or
#: directory` (rc 23, also its code for an unreadable file), GNU rsync `file has vanished: "<path>"` (rc 24).
VANISHED = re.compile(r'error: (/.+?): \w+ \(\d+\) in .*: No such file or directory$|file has vanished: "(/.+)"')


def rsync(src: Path, dst: Path, ex: list[str], dry: bool) -> tuple[int, list[str], list[str]]:
    """(rc, the files rsync would still copy, or its error lines; the source files that vanished meanwhile).
    rc 23/24 where every error is a source file gone at open counts as 0 (a SQLite -wal may be back by
    now: the re-check lists it as changed). A dir's own line is not a file."""
    args = ["/usr/bin/rsync" if Path("/usr/bin/rsync").exists() else "rsync", "-a", *(["-n", "-i"] if dry else [])]
    for x in ex:
        args += ["--exclude", x]
    a, b = (f"{src}/", f"{dst}/") if src.is_dir() else (str(src), str(dst))
    r = subprocess.run([*args, a, b], capture_output=True, text=True, errors="replace", env={**os.environ, "LC_ALL": "C"})
    rc, gone, err = r.returncode, [], []
    for ln in r.stderr.splitlines() if rc in (23, 24) else []:
        m = VANISHED.search(ln)
        if m and Path(m[1] or m[2]).is_relative_to(src):
            gone.append(m[1] or m[2])
        elif ln.strip() and not re.match(r"rsync (warning|error): some files", ln):  # GNU's closing summary
            err.append(ln)
    if rc and (err or rc not in (23, 24)):
        return rc, (err or r.stderr.strip().splitlines())[-3:], gone
    return 0, [ln.split(" ", 1)[-1] for ln in r.stdout.splitlines() if dry and ln[1:2] != "d" and ln.strip()], gone


def operator_dir() -> Path:
    """The dir config.yml and credentials.yml resolve to, as the converge reads them."""
    cfg, cred = ni.operator_file("config.yml"), ni.operator_file("credentials.yml")
    if not cfg.is_file():
        raise Refuse(f"no config.yml where the converge reads it ({cfg})")
    if cred.is_file() and cred.parent != cfg.parent:
        raise Refuse(f"config.yml ({cfg}) and credentials.yml ({cred}) resolve to different dirs; put them together")
    return cfg.parent


def plan(home: Path, given: dict[str, str], sealed: list[Path]) -> tuple[list[tuple[Path, tuple[str, ...]]], list[str], list]:
    """(open sources with their prune names, notes, app rows)."""
    c = ctx(home)
    derived = list(uninstall_source(c))
    if not derived:
        raise Refuse("tasks/removal-set.yml yields no _uninstall_source: the set cannot be derived")
    notes, items = [], []
    hdev = home.stat().st_dev
    paths = [*derived, *(str(home / p) for p in ("agents", ".cache/nos-roadmap-loop", "nos-exit-audit"))]
    seed = Path(os.environ.get("NOS_SEED_DIR") or home / "projects" / "nos-seed").expanduser()
    tenant = str(c.get("tenant_domain") or "")
    if "{{" in tenant or not tenant:
        raise Refuse(f"tenant_domain did not render: {tenant!r}")
    if ni.is_local_host(tenant):
        ca = mkcert_root_ca()
        if not ca:
            notes.append(f"!! tenant_domain {tenant} is local but `mkcert -CAROOT` holds no rootCA.pem")
        elif Path(ca).parent.resolve() in {s.resolve() for s in sealed}:  # read back from the spore's own list
            notes.append(f"mkcert CA: tenant_domain {tenant} is local; the spore seals {Path(ca).parent}")
        else:
            notes.append(f"!! tenant_domain {tenant} is local, but the spore's list lacks its CA {Path(ca).parent}"
                         " (it seals the CA only with `mkcert` on PATH): put mkcert on PATH, then run again")
    else:
        notes.append(f"mkcert CA: tenant_domain {tenant} is public, no local CA to keep")
    apps = app_sources(c, home, given)
    # A non-git entry under ~/projects rides the open copy (operator 2026-12-08): no bundle carries it.
    proj = home / "projects"
    loose = [p for p in sorted(proj.glob("*")) if not (p / ".git").exists()] if proj.is_dir() else []
    srcs = [seed, *loose, *(s for _, _, s, _ in apps if s)]
    for p in [*paths, *map(str, srcs)]:
        if "{{" in p or not p.startswith("/"):
            raise Refuse(f"a path did not render (an undefined variable): {p}")
        path = Path(p.rstrip("/"))
        if not path.exists() and not path.is_symlink():
            continue
        if path.lstat().st_dev != hdev:  # the volume, not the physical disk: another APFS volume may share it
            notes.append(f"on another volume than $HOME, not copied (check that the reinstall does not erase it): {path}")
        elif not path.is_relative_to(home):
            notes.append(f"outside $HOME, not copied (the converge installs it, or copy it yourself): {path}")
        elif any(path.is_relative_to(s) for s in sealed):
            notes.append(f"sealed in the spore, not copied in the open: {path}")
        else:
            items.append((path, BUILD_OUTPUT if path in srcs else ()))
    keep: list = []  # drop a path nested inside another listed one
    for path, prune in sorted(set(items)):
        if not any(path.is_relative_to(k) for k, _ in keep):
            keep.append((path, prune))
    return keep, notes, apps


def drift(done: Path, img: Path, sealed: list[Path], home: Path) -> list[str]:
    """Why the seal recorded in `done` no longer covers what the spore lists now ([] = it does, or no seal)."""
    if not done.exists():
        return []
    rec = set(done.read_text().splitlines()[1:])
    why = [f"{p} is listed now but not in the image" for p in sealed if str(p) not in rec]
    if not img.exists():
        why.append(f"{img} is gone")
    sec = home / ".nos" / "secrets.yml"
    if sec.exists() and sec.stat().st_mtime > done.stat().st_mtime:
        why.append("secrets.yml changed after the seal (a blank re-mints it)")
    return why


def unmet(out: str, accept_loss: bool, backup_runs: bool) -> list[str]:
    """Each precondition of the seal the spore's dry run reports unmet, with how to meet it."""
    m = re.search(r"^PRECONDITIONS missing=(\d+) lost=(\d+) restic=(\w+) backup=(.*)$", out, re.M)
    if not m:
        return ["the spore's dry run printed no PRECONDITIONS line: its checks are UNKNOWN"]
    miss, lost, restic, last = int(m[1]), int(m[2]), m[3], m[4].strip()
    why = []
    if miss:
        why.append(f"{miss} file(s) it seals are MISSING (above): put each back; it never seals a partial set")
    if lost and not accept_loss:
        why.append(f"{lost} LOST row(s) above: commit or move them, or pass --accept-loss to seal without them")
    if restic == "unset":
        why.append("restic_repo is empty in config.yml: service data needs a restic repo first"
                   " (docs/backup-architecture.md; config.yml is the operator's)")
    elif restic == "unreachable":
        why.append("the restic repo named above is not reachable: mount the disk that holds it")
    if last.startswith("?verify"):
        why.append(f"the last restore drill is {last[8:]}, the spore wants <= 8 d: run ~/.nos/backup-verify.sh")
    elif last.startswith("?"):
        why.append(f"the backup is not green ({last[1:]}): run ~/.nos/backup.sh and ~/.nos/backup-verify.sh"
                   " until both succeed")
    elif last.isdigit() and int(last) >= 6 and not backup_runs:  # else --confirm runs backup.sh before the seal
        why.append(f"the last backup is {last} h old and backup.sh already ran for this dest: pass --backup")
    return why


def main() -> int:
    ap = argparse.ArgumentParser(prog="nos evacuate", description=__doc__.split("\n\n")[0])
    ap.add_argument("dest")
    ap.add_argument("--confirm", action="store_true", help="backup.sh, seal the spore, copy, verify (default: dry run)")
    ap.add_argument("--backup", action="store_true", help="run backup.sh again although this dest already had it")
    ap.add_argument("--accept-loss", action="store_true", help="passed to the spore: seal although LOST rows exist")
    ap.add_argument("--app-source", action="append", default=[], metavar="APP=PATH",
                    help="the source dir of a locally built app the homepage does not find")
    a = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # the spore and rsync write to the same terminal
    home = Path.home()
    dest = Path(a.dest).expanduser().resolve()
    if any("=" not in x for x in a.app_source):
        print("nos evacuate: --app-source takes APP=PATH", file=sys.stderr)
        return 64
    given = dict(x.split("=", 1) for x in a.app_source)
    try:
        est = operator_dir()
        env = {**os.environ, "NOS_ESTATE_DIR": str(est)}  # the spore seals config + credentials from there
        lst = subprocess.run(["bash", str(SPORE), "--list"], env=env, capture_output=True, text=True)
        sealed = [Path(x) for x in lst.stdout.splitlines() if x.strip()]
        if lst.returncode or not sealed:
            raise Refuse(f"nos-spore.sh --list gave rc={lst.returncode} and {len(sealed)} path(s)")
        items, notes, apps = plan(home, given, sealed)
    except Refuse as e:
        print(f"nos evacuate: REFUSE: {e}", file=sys.stderr)
        return 2
    for src, _ in items:
        if dest.is_relative_to(src.resolve()):
            print(f"nos evacuate: {dest} lies inside a source ({src}); pick a dest outside it", file=sys.stderr)
            return 64
    print(f"== nos evacuate -> {dest} ({'COPY' if a.confirm else 'dry run, nothing written'})")
    print(f"   config.yml + credentials.yml resolve to {est}")
    for n in notes:
        print(f"   {n}")
    bad = sum(n.startswith("!!") for n in notes)
    img, done = dest / "spore" / "nos-spore.sparsebundle", dest / ".spore-sealed"  # done: exit 0, then the list
    spore = ["bash", str(SPORE), "--to", str(dest / "spore")]
    env["NOS_SPORE_CARRIED"] = "\n".join(str(s) for s, _ in items)  # a non-git dir copied here is not LOST
    ran = dest / ".backup-ran"
    backup_runs = a.backup or not ran.exists()
    redo = drift(done, img, sealed, home)
    seal = not done.exists() or bool(redo)
    if done.exists() and not redo:
        print(f"== spore sealed at {done.read_text().splitlines()[0]}: {img} (move both aside to seal again)")
    elif img.exists() and not done.exists():
        seal = False
        bad += 1
        print(f"!! {img} is an UNFINISHED seal (it never exited 0): the secrets are NOT safe; move it aside, then --confirm")
    if seal:
        for r in redo:
            print(f"   re-seal: {r}; --confirm seals again and keeps the old spore under {dest}/spore.superseded-<time>")
        print("== spore (sealed part)")
        r = subprocess.run(spore, env=env, capture_output=True, text=True, errors="replace")
        sys.stdout.write("".join(ln for ln in r.stdout.splitlines(True) if not ln.startswith("Seal it:")))  # we seal
        sys.stderr.write(r.stderr)
        if r.returncode:
            print("nos evacuate: REFUSE: the spore refuses this dest (above); nothing was written", file=sys.stderr)
            return 2
        miss = unmet(r.stdout, a.accept_loss, backup_runs)
        for u in miss:
            print(f"!! the spore will not seal: {u}")
        if miss and a.confirm:
            print("nos evacuate: REFUSE: the seal's preconditions are unmet (each `!!` line says how to meet it);"
                  " nothing was written", file=sys.stderr)
            return 2
    if a.confirm:
        if dest.exists() and dest.stat().st_mode & 0o077:
            print(f"WARNING: {dest} is readable by others; the open copy holds the backup dumps")
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        bsh = home / ".nos" / "backup.sh"
        if not backup_runs:
            print(f"== backup.sh ran for this dest at {ran.read_text().strip()}; --backup runs it again")
        else:
            rc = subprocess.run([str(bsh)]).returncode if bsh.is_file() else None
            if rc == 0:
                ran.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ\n", time.gmtime()))
            else:
                bad += 1
                print(f"!! backup.sh {'absent at ' + str(bsh) if rc is None else 'exited ' + str(rc)}: the copy still runs")
        if seal:
            old = None
            if redo:  # the spore never overwrites an image: the old one moves aside, nothing is deleted
                old = dest / time.strftime("spore.superseded-%Y%m%dT%H%M%SZ", time.gmtime())
                old.mkdir(mode=0o700)
                for x in (dest / "spore", done):
                    if x.exists():
                        x.rename(old / x.name)
                print(f"== the old spore moved aside to {old}")
            rc = subprocess.run([*spore, "--confirm", *(["--accept-loss"] if a.accept_loss else [])], env=env).returncode
            if rc == 0:
                done.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ\n", time.gmtime()) + "".join(f"{s}\n" for s in sealed))
            else:
                bad += 1
                print(f"!! the spore did not seal (rc={rc}, above; the seal also exports the DataTables, so KEAP must be"
                      f" up): the secrets are NOT in {dest}/spore" + (f" (the earlier seal is in {old})" if old else "")
                      + "; the open copy still runs")
        for src, prune in items:
            dst = dest / "home" / src.relative_to(home)
            dst.parent.mkdir(parents=True, exist_ok=True)
            rc, err, gone = rsync(src, dst, excludes(src, prune, sealed, []), dry=False)
            if gone:
                print(f"   vanished during the copy ({len(gone)}, not a failure): {src}\n      " + "\n      ".join(gone[:10])
                      + (f"\n      ... and {len(gone) - 10} more" if len(gone) > 10 else ""))
            if rc:
                bad += 1
                print(f"!! rsync rc={rc}: {src}\n      " + "\n      ".join(err))
    print("== open copy" + (" (re-check: a file named here changed during the copy; --confirm again copies it)"
                            if a.confirm else ""))
    for src, prune in items:
        pruned: list = []
        rc, diff, _ = rsync(src, dest / "home" / src.relative_to(home), excludes(src, prune, sealed, pruned), dry=True)
        bad += bool(rc and a.confirm)
        state = f"rsync rc={rc}" if rc else ("ok" if not diff else ("changed" if a.confirm else "to copy"))
        print(f"   {state:8} {0 if rc else len(diff):6} files  {src}")
        for x in (diff if rc or a.confirm else []):
            print(f"      {x}")
        for x in pruned:
            why = "a worktree dir: uncommitted work in it is NOT carried" if x.endswith("worktrees") else "build output by its name"
            print(f"      not copied ({why}): {x}")
    print("== locally built app images")
    for name, image, src, build in apps:
        bad += src is None
        print(f"   {name}: {image}\n      {build}")
    if not apps:
        print("   none (every installed app pulls from a registry)")
    restore = RESTORE.format(dest=dest, estate=f"~/{ni.estate_dir().relative_to(home)}"
                             if ni.estate_dir().is_relative_to(home) else ni.estate_dir())
    print(restore)
    if a.confirm:
        (dest / "RESTORE.txt").write_text(restore + "".join(f"  build {n}: {b}\n" for n, _, _, b in apps))
        print(f"== {'INCOMPLETE: ' + str(bad) + ' problem(s) above' if bad else 'done'}; {dest}/RESTORE.txt")
    return 1 if (a.confirm and bad) else 0


if __name__ == "__main__":
    sys.exit(main())

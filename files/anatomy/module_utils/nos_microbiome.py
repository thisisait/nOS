"""nos_microbiome — the operator's own apps, read from their own repos at a pinned ref.

A member is declared in config.yml (`microbiome: [{name, repo, ref}]`) and its manifest
lives only in its repo as `nos/<name>.yml`. Every read is `git show <sha>:nos/<file>`,
never the working tree: a half-edited checkout must not change what runs (tools/nos,
the estate's own clone, same reason). `ref` is a tag or a full commit id; a branch moves,
so it is refused (operator ruling 2026-12-16).

The converge snapshots the members into a directory (materialize) that its consumers
read as a second apps/ dir; tools outside a converge call load() and read git directly.
Stdlib + PyYAML only (PyYAML imported only when a member exists).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile

try:  # imported as module_utils.nos_microbiome, or by Ansiballz
    from .nos_app_parser import AppParseError, _strings, validate
except ImportError:  # imported flat
    from nos_app_parser import AppParseError, _strings, validate  # type: ignore

_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_KEYS = {"name", "repo", "ref"}
# The supplement is rendered by lookup('template') with every play var in reach: the one
# Jinja a member's authentik: block may carry is the tenant domain (spec D10, U1.1 rule 9).
_ALLOWED_JINJA = re.compile(
    r"\{\{\s*tenant_domain\s*(?:\|\s*default\(\s*(?:'[^'{}%#\\]*'|\"[^\"{}%#\\]*\")\s*\)\s*)?\}\}")


class MemberError(Exception):
    """One member, one sentence."""

    def __init__(self, name, msg):
        self.name, self.msg = str(name), msg
        super().__init__("[%s] %s" % (self.name, msg))


def _git(repo, *args):
    # A push hook exports GIT_DIR & co.; they would point every call at the hook's repo.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=60)


def members(cfg):
    """The `microbiome` list, checked for shape: [{name, repo (absolute), ref}]."""
    if cfg in (None, ""):
        return []
    if not isinstance(cfg, list):
        raise MemberError("microbiome", "must be a list of {name, repo, ref}")
    out, seen = [], set()
    for i, m in enumerate(cfg):
        if not isinstance(m, dict):
            raise MemberError("microbiome[%d]" % i, "must be a mapping {name, repo, ref}")
        name = m.get("name")
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise MemberError("microbiome[%d]" % i, "name %r must match ^[a-z][a-z0-9-]*$" % (name,))
        if set(m) - _KEYS:
            raise MemberError(name, "unknown key(s) %s; a member is {name, repo, ref}" % sorted(set(m) - _KEYS))
        if name in seen:
            raise MemberError(name, "listed twice")
        seen.add(name)
        repo = os.path.expanduser(str(m.get("repo") or ""))
        if not os.path.isabs(repo):
            raise MemberError(name, "repo %r must be an absolute path (~ is expanded)" % m.get("repo"))
        ref = m.get("ref")
        if not isinstance(ref, str) or not ref or ref.startswith("-"):
            raise MemberError(name, "ref %r must be a tag or a full commit id" % (ref,))
        out.append({"name": name, "repo": repo, "ref": ref})
    return out


def resolve(member):
    """The commit id of `ref`: refs/tags/<ref>, else a full 40-hex commit id. A branch is refused."""
    name, repo, ref = member["name"], member["repo"], member["ref"]
    if not os.path.isdir(repo):
        raise MemberError(name, "repo %s is not a directory" % repo)
    if _git(repo, "rev-parse", "--git-dir").returncode != 0:
        raise MemberError(name, "repo %s is not a git repository" % repo)
    # check-ref-format first: rev syntax (v1^, v1~1, ../heads/x) would otherwise resolve
    r = _git(repo, "rev-parse", "--verify", "--quiet", "refs/tags/%s^{commit}" % ref)
    if _git(repo, "check-ref-format", "refs/tags/" + ref).returncode == 0 and r.returncode == 0:
        return r.stdout.strip()
    if _SHA_RE.match(ref):
        r = _git(repo, "cat-file", "-t", ref)
        if r.returncode == 0 and r.stdout.strip() == "commit":
            return ref
        raise MemberError(name, "commit %s is not in %s" % (ref, repo))
    raise MemberError(name, "ref %r is neither a tag nor a full 40-hex commit id in %s "
                            "(a branch moves, so it is refused)" % (ref, repo))


def show(member, sha, rel):
    """`git show <sha>:nos/<rel>`; None when the path is not in that commit."""
    r = _git(member["repo"], "show", "%s:nos/%s" % (sha, rel))
    return r.stdout if r.returncode == 0 else None


def _authentik_violations(manifest):
    ak = manifest.get("authentik")
    if ak is None:
        return []
    if not isinstance(ak, dict):
        return ["authentik: must be a mapping"]
    out = []
    if (ak.get("mode") or ak.get("provider_type")) == "native_oidc":
        out.append("authentik.mode native_oidc is not supported for a member (no secrets-registry "
                   "key exists outside the public tree); use forward_auth")
    if "enabled" in ak and not isinstance(ak["enabled"], bool):
        out.append("authentik.enabled must be a literal true/false or absent")
    for s in _strings(ak):
        rest = _ALLOWED_JINJA.sub("", s)
        if any(t in rest for t in ("{{", "{%", "{#")):
            out.append("authentik: %r carries Jinja beyond {{ tenant_domain }}; the converge would "
                       "render it with every play variable in reach" % s)
    tier, rbac = ak.get("tier"), (manifest.get("nginx") or {}).get("rbac_tier")
    if tier is not None and rbac is not None and tier != rbac:
        out.append("authentik.tier %r and nginx.rbac_tier %r differ; state one tier" % (tier, rbac))
    return out


def _gated_net(manifest):
    out = []
    for svc, d in (((manifest.get("compose") or {}).get("services")) or {}).items():
        nets = (d or {}).get("networks") if isinstance(d, dict) else None
        if nets and "gated_net" in nets:
            out.append("services.%s joins gated_net; the public allow-list cannot see a member, "
                       "so it is refused until a member needs it" % svc)
    return out


def _gdpr_steps(manifest):
    """A member with personal data names its erasure and export (the public maps cannot see it)."""
    g = manifest.get("gdpr")
    if not isinstance(g, dict) or not g.get("data_categories"):
        return []
    out = []
    for key in ("erasure", "export"):
        b = g.get(key)
        if not isinstance(b, dict) or b.get("method") != "manual" or not str(b.get("note") or "").strip():
            # ponytail: manual only; container_exec would let an app repo name a command nOS runs
            out.append("gdpr.%s must be {method: manual, note: <the operator's step>} when "
                       "gdpr.data_categories is not empty" % key)
    return out


def load(cfg, public_apps_dir=None):
    """([{name, repo, ref, sha, manifest, text}], violations). Never raises for a member's content."""
    try:
        ms = members(cfg)
    except MemberError as exc:
        return [], [str(exc)]
    if not ms:
        return [], []
    import yaml  # only when a member exists: an estate without one needs neither git nor PyYAML here
    loaded, violations = [], []
    for m in ms:
        name = m["name"]
        bad = [] if not public_apps_dir else [
            "apps/%s%s is a public app; a member never shadows one" % (name, ext)
            for ext in (".yml", ".yaml") if os.path.exists(os.path.join(public_apps_dir, name + ext))]
        try:
            sha = resolve(m)
        except MemberError as exc:
            violations.extend("[%s] %s" % (name, b) for b in bad + [exc.msg])
            continue
        text = show(m, sha, name + ".yml")
        doc = None
        if text is None:
            bad.append("nos/%s.yml is not in %s (%s)" % (name, m["ref"], sha[:12]))
        else:
            try:
                doc = yaml.safe_load(text)
            except yaml.YAMLError as exc:
                bad.append("nos/%s.yml: YAML parse error: %s" % (name, exc))
            if doc is not None and not isinstance(doc, dict):
                bad.append("nos/%s.yml: top-level must be a mapping" % name)
                doc = None
        if doc is not None:
            meta_name = (doc.get("meta") or {}).get("name") if isinstance(doc.get("meta"), dict) else None
            if meta_name != name:
                bad.append("meta.name %r differs from the member's name" % (meta_name,))
            try:
                validate(doc, app_name=name)
            except AppParseError as exc:
                bad.extend(exc.violations)
            bad += _authentik_violations(doc) + _gated_net(doc) + _gdpr_steps(doc)
            loaded.append(dict(m, sha=sha, manifest=doc, text=text))
        violations.extend("[%s] %s" % (name, b) for b in bad)
    return loaded, violations


def _write(path, text):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def materialize(loaded, dest):
    """dest/apps/<name>.yml per member (what git show returned), stale ones removed, dest/members.yml."""
    apps = os.path.join(dest, "apps")
    os.makedirs(apps, mode=0o700, exist_ok=True)
    for d in (dest, apps):
        os.chmod(d, 0o700)
    names = {m["name"] for m in loaded}
    for m in loaded:
        _write(os.path.join(apps, m["name"] + ".yml"), m["text"])
    for f in os.listdir(apps):
        if f.endswith((".yml", ".yaml")) and os.path.splitext(f)[0] not in names:
            os.unlink(os.path.join(apps, f))
    rows = [{k: m[k] for k in ("name", "repo", "ref", "sha")} for m in loaded]
    # one JSON flow mapping per item is YAML, and needs no PyYAML on a host without a member
    _write(os.path.join(dest, "members.yml"),
           "".join("- %s\n" % json.dumps(r, sort_keys=True) for r in rows) or "[]\n")


def authentik_digest(loaded):
    """sha256 of every member's authentik: block + nginx.rbac_tier (the harvest's tier fallback); '' for none.
    core-up stamps it when the loader renders blueprint 20 and refuses a run whose render is stale."""
    rows = sorted([m["name"], m["manifest"]["authentik"], (m["manifest"].get("nginx") or {}).get("rbac_tier")]
                  for m in loaded if isinstance(m["manifest"].get("authentik"), dict))
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest() if rows else ""


def gdpr_entries(loaded):
    """The members' erasure/export rows, in the shape of state/gdpr-*-map.yml services."""
    out = {"erasure": [], "export": []}
    for m in loaded:
        g = m["manifest"].get("gdpr") or {}
        for key in ("erasure", "export"):
            b = g.get(key)
            if not isinstance(b, dict):
                continue
            row = {"id": "app_%s" % m["name"], "flag": "apps_runner_enabled",
                   "method": b.get("method"), "note": b.get("note")}
            if key == "export" and g.get("legal_basis") in ("consent", "contract"):
                row["portability_eligible"] = True
            out[key].append(row)
    return out


# CLI smoke:  python3 -m module_utils.nos_microbiome '<yaml list>' [public_apps_dir]
if __name__ == "__main__":  # pragma: no cover
    import sys

    import yaml

    if len(sys.argv) not in (2, 3):
        sys.stderr.write("usage: nos_microbiome.py '<yaml list of {name, repo, ref}>' [public_apps_dir]\n")
        sys.exit(2)
    got, problems = load(yaml.safe_load(sys.argv[1]), sys.argv[2] if len(sys.argv) == 3 else None)
    for m in got:
        print("%s %s %s" % (m["name"], m["ref"], m["sha"]))
    for p in problems:
        sys.stderr.write("FAIL: %s\n" % p)
    sys.exit(1 if problems else 0)

#!/usr/bin/env python3
"""identity-status — the declared account roster vs what each realm holds.

Reads three DECLARED sources and asks three REALMS, then prints where they
disagree. Presence is not validity (the estate's recurring lesson): a
declared identity is checked against the realm, an account the realm holds
that nobody declared is reported as UNDECLARED, and a realm that cannot be
asked is UNKNOWN — never green.

Declared sources (the repo):
  • nos_identities        the default layers (+ config.yml override) — humans
                          and service accounts, per-realm membership
  • nos_synthetic_identities  profiles/test-users.yml — the test personas,
                          kind synthetic, declared only while
                          nos_test_users_enabled; off, a realm account of
                          theirs is LINGERING (retired by `nos -e retire_synthetic=true`)
  • nos_extra_identities  config.yml — the operator's own people (realm authentik);
                          invite: true reads INVITED / ACTIVE / HELD from Authentik itself
  • authentik_agent_clients — machine OIDC clients (counted, not re-typed)
  • Bone loopauth.IDENTITIES — the loop's token identities (counted)

Realms asked (the estate, loopback only, GET only):
  • Authentik  /api/v3/core/users/          (bearer: authentik_bootstrap_token)
  • Gitea      /api/v1/admin/users          (token: gitea_api_token)
  • Woodpecker /api/users + /api/agents     (bearer: woodpecker_api_token)
  • Wing       api_tokens (sqlite, read-only) — the bearer rows themselves
  • Authentik  /api/v3/core/applications/ + /policies/bindings/ — the tier
               policy each application is bound to, next to the tier its
               plugin or app manifest declares (row tofu-tier-binding-missing)

STRICTLY A READER. It holds no write verb, changes nothing, and exits 0
whatever it finds — pinned by test_the_identity_reader_only_reads.py. The
reconciling acts (create the missing account, sweep the orphan agent row)
belong to the playbook, which is auditable; a reader that could also repair
would end up certifying its own repair.
"""

from __future__ import annotations

import getpass
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SECRETS = Path.home() / ".nos/secrets.yml"
sys.path.insert(0, str(REPO / "tools"))
from nos_identity import (  # noqa: E402
    PERSONS, SYNTHETIC_FLAG, actor_spellings, actors, canonical_actor, default_config, invite_label,
    operator_file, resolved, spiffe_id, synthetic_identities)

OK, MISSING, UNDECLARED, UNKNOWN = "ok", "MISSING", "UNDECLARED", "?"
NO_BINDING, OTHER_TIER = "NO BINDING", "OTHER TIER"
REALMS = ("authentik", "gitea", "woodpecker", "unix")


def _yaml(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        import yaml  # PyYAML is a repo dev dependency

        return yaml.safe_load(path.read_text()) or {}
    except Exception:
        return {}


def _resolve(value: str, ctx: dict) -> str:
    """Resolve the handful of templates the registry legitimately uses.

    Full Jinja is the playbook's job; this resolves only what the roster
    needs and leaves anything else visibly unresolved rather than guessing.
    """
    try:
        import jinja2

        return jinja2.Environment(undefined=jinja2.ChainableUndefined).from_string(
            str(value)
        ).render(**ctx)
    except Exception:
        return str(value)


def declared_roster(merged: dict | None = None) -> tuple[list[dict], dict]:
    if merged is None:
        base = default_config()
        # credentials.yml joins the merge for TOKEN lookup only (loop-review.py
        # precedent); config.yml wins last, as in the playbook's vars_files order.
        creds = _yaml(operator_file("credentials.yml"))
        over = _yaml(operator_file("config.yml"))
        merged = {**base, **creds, **over}
    ctx = {
        "ansible_facts": {"user_id": getpass.getuser()},
        "tenant_domain": merged.get("tenant_domain", "dev.local"),
        "nos_tester_username": merged.get("nos_tester_username", "nos-tester"),
    }
    ctx["default_admin_email"] = _resolve(
        merged.get("default_admin_email", ""), ctx
    )
    ctx["nos_primary_admin"] = _resolve(
        merged.get("nos_primary_admin", "{{ ansible_facts['user_id'] }}"), ctx
    )
    roster = []
    declared = list(merged.get("nos_identities", []) or [])
    if _on(merged, SYNTHETIC_FLAG, ctx):
        declared += synthetic_identities(merged)
    for entry in declared:
        if isinstance(entry, dict) and entry.get("name"):
            roster.append({**entry, "name": _resolve(entry["name"], ctx)})
    # The operator's extra people: Authentik users the blueprint creates, kind user.
    for entry in merged.get("nos_extra_identities", []) or []:
        if isinstance(entry, dict) and entry.get("name"):
            roster.append({"kind": "user", "realms": ["authentik"], **entry})
    # The medulla's run-as (nos_system_user, Linux): a tier-less nologin unix account, not a person.
    if name := _resolve(merged.get("nos_system_user") or "", ctx):
        roster.append({"name": name, "kind": "service", "tier": "-", "realms": ["unix"]})
    return roster, merged


def _on(merged: dict, flag: str, ctx: dict) -> bool:
    return _resolve(merged.get(flag, False), ctx).strip().lower() in ("true", "yes", "1", "on")


def lingering(merged: dict, held: list[str]) -> str:
    """Synthetic accounts a realm still holds while their switch is off: not
    UNDECLARED people, retired by `nos -e retire_synthetic=true`."""
    if _on(merged, SYNTHETIC_FLAG, {}):
        return ""
    names = sorted({i["name"] for i in synthetic_identities(merged)} & set(held))
    return f"synthetic, lingering (`nos -e retire_synthetic=true` retires them): {', '.join(names)}" if names else ""


def _port(merged: dict, key: str, default: int) -> int:
    try:
        return int(merged.get(key, default))
    except (TypeError, ValueError):
        return default


def _get(url: str, headers: dict) -> object | None:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def realm_accounts(merged: dict, secrets: dict) -> dict[str, list[str] | None]:
    """realm -> usernames, or None when the realm cannot be asked."""
    out: dict[str, list[str] | None] = {}

    tok = secrets.get("authentik_bootstrap_token") or ""
    if tok:
        data = _get(
            f"http://127.0.0.1:{_port(merged, 'authentik_port', 9003)}"
            "/api/v3/core/users/?page_size=200",
            {"Authorization": f"Bearer {tok}"},
        )
        out["authentik"] = (
            [u.get("username", "") for u in data.get("results", [])]
            if isinstance(data, dict)
            else None
        )
    else:
        out["authentik"] = None

    tok = secrets.get("gitea_api_token") or ""
    if tok:
        data = _get(
            f"http://127.0.0.1:{_port(merged, 'gitea_port', 3003)}"
            "/api/v1/admin/users?limit=50",
            {"Authorization": f"token {tok}"},
        )
        out["gitea"] = (
            [u.get("login", "") for u in data] if isinstance(data, list) else None
        )
    else:
        out["gitea"] = None

    tok = (
        merged.get("woodpecker_api_token")
        or secrets.get("woodpecker_api_token")
        or ""
    )
    if tok and "_pw_" not in str(tok):
        base = f"http://127.0.0.1:{_port(merged, 'woodpecker_port', 8060)}"
        hdr = {"Authorization": f"Bearer {tok}"}
        data = _get(f"{base}/api/users?perPage=100", hdr)
        out["woodpecker"] = (
            [u.get("login", "") for u in data] if isinstance(data, list) else None
        )
        agents = _get(f"{base}/api/agents?perPage=100", hdr)
        out["_woodpecker_agents"] = (
            [f"id={a.get('id')} {a.get('name', '?')}" for a in agents]
            if isinstance(agents, list)
            else None
        )
    else:
        out["woodpecker"] = None
        out["_woodpecker_agents"] = None

    out["unix"] = unix_logins(merged)
    return out


def tier_groups(merged: dict) -> dict[int, list[str]]:
    """Each tier's own groups, as roles/pazny.linux.users and the receptor
    map assign them: tier 1 is every tier-1 group (nos-providers AND
    nos-admins), every other tier its last group."""
    tiers = [t for t in merged.get("authentik_rbac_tiers") or []
             if isinstance(t, dict) and str(t.get("tier")).isdigit()]
    own: dict[int, list[str]] = {}
    for t in tiers:
        groups = [str(g) for g in t.get("groups") or []]
        own[int(t["tier"])] = groups if int(t["tier"]) == 1 else groups[-1:]
    return own


def unix_logins(merged: dict, pwd=None, grp=None) -> list[str] | None:
    """The unix realm's holdings: members of the RBAC tier groups that
    roles/pazny.linux.users manages (every tier's own groups), and the
    nos_system_user account when its GECOS carries the role's marker. The
    host's other accounts are not the realm's, so they are never UNDECLARED.
    None off Linux — macOS host accounts are not nOS's to make. `pwd`/`grp`
    are injectable for the gate."""
    if pwd is None or grp is None:
        if not sys.platform.startswith("linux"):
            return None
        import grp
        import pwd

    names = {g for gs in tier_groups(merged).values() for g in gs}
    held: set[str] = set()
    for name in filter(None, names):
        try:
            g = grp.getgrnam(name)
        except KeyError:
            continue
        held.update(g.gr_mem)
        held.update(p.pw_name for p in pwd.getpwall() if p.pw_gid == g.gr_gid)
    if service := str(merged.get("nos_system_user") or ""):
        marker = merged.get("linux_users_marker") or _yaml(
            REPO / "roles/pazny.linux.users/defaults/main.yml").get("linux_users_marker", "")
        try:
            if marker and marker in pwd.getpwnam(service).pw_gecos:
                held.add(service)
        except KeyError:
            pass
    return sorted(held)


def members_dir(merged: dict) -> Path | None:
    """<nos_microbiome_dir>/apps, the member snapshot the converge bound from; None when unresolvable."""
    ctx = {"ansible_facts": {"env": {"HOME": str(Path.home())}, "user_id": getpass.getuser()}}
    d = _resolve(merged.get("nos_microbiome_dir") or "", ctx)
    return Path(d) / "apps" if d.startswith("/") and "{" not in d else None


def declared_tiers(merged: dict, member_apps: Path | None = None) -> dict[str, object]:
    """slug -> RBAC tier, from what blueprint 20-rbac-policies binds from: each plugin's and manifest app's
    `authentik:` block (apps/ and the microbiome snapshot alike), then authentik_oidc_apps. A block without a
    tier falls back as the loader and the blueprint do: an app's nginx.rbac_tier then 2; otherwise
    authentik_app_tiers[slug] then 3. A member whose snapshot cannot be read is UNKNOWN, not tier-less."""
    fallback = merged.get("authentik_app_tiers") or {}
    out: dict[str, object] = {}

    def put(slug, tier):
        if slug:
            out[str(slug)] = fallback.get(slug, 3) if tier is None else tier

    def app(doc):
        if isinstance(block := doc.get("authentik"), dict):
            tier = block.get("tier", (doc.get("nginx") or {}).get("rbac_tier"))
            put(block.get("slug") or (doc.get("meta") or {}).get("name"), 2 if tier is None else tier)

    for path in sorted((REPO / "files/anatomy/plugins").glob("*/plugin.yml")):
        doc = _yaml(path)
        if isinstance(block := doc.get("authentik"), dict):
            put(block.get("slug") or str(doc.get("name") or path.parent.name).replace("-base", ""), block.get("tier"))
    for path in sorted((REPO / "apps").glob("[!_]*.yml")):
        app(_yaml(path))
    member_apps = members_dir(merged) if member_apps is None else member_apps
    listed = {str(m.get("name")) for m in merged.get("microbiome") or [] if isinstance(m, dict) and m.get("name")}
    snap = set()
    try:
        snap = {p.stem for p in member_apps.glob("*.yml")} if member_apps and member_apps.is_dir() else set()
    except OSError:
        pass
    for name in sorted(listed | snap):
        try:
            import yaml

            doc = yaml.safe_load((member_apps / f"{name}.yml").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — absent, unreadable or unparseable: the tier is not known
            doc = None
        if isinstance(doc, dict):
            app(doc)
        else:
            out.setdefault(name, UNKNOWN)
    for c in merged.get("authentik_oidc_apps") or []:
        if isinstance(c, dict):
            put(c.get("slug"), c.get("tier"))
    return out


def _pages(url: str, headers: dict) -> list | None:
    """Every row of an Authentik list endpoint; None when a page does not answer or the list never ends."""
    out, page = [], 1
    for _ in range(50):  # 10 000 rows: a server that always names a next page ends here, as UNKNOWN
        data = _get(f"{url}{'&' if '?' in url else '?'}page_size=200&page={page}", headers)
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            return None
        out += data["results"]
        page = (data.get("pagination") or {}).get("next") or 0
        if not page:
            return out
    return None


def came_by_link(folder: Path) -> set[str]:
    """Names nos-invite.py invited: enrolled through a link (<dir>/enrolled) or holding one (<name>.url)."""
    f = folder / "enrolled"
    names = set(f.read_text().split()) if f.is_file() else set()
    return names | {u.stem for u in folder.glob("*.url")} if folder.is_dir() else names


def invite_state(base: str, headers: dict, name: str, now: datetime | None = None,
                 invited: set[str] | None = None) -> str:
    """An invite: true person as Authentik holds them: ACTIVE (signed in), HELD (an account that
    never signed in, or one no link of ours made: `invited`), INVITED (their converge invitation
    is live), else MISSING; unreadable = UNKNOWN."""
    q = urllib.parse.quote
    users = _get(f"{base}/core/users/?username={q(name)}", headers)
    invs = _get(f"{base}/stages/invitation/invitations/?name={q(invite_label(name))}", headers)
    if not isinstance(users, dict) or not isinstance(invs, dict):
        return f"{UNKNOWN} (unreadable)"
    if users.get("results"):
        if invited is not None and name not in invited:
            return "HELD (the account predates invite: true; the converge refuses it)"
        return "ACTIVE" if users["results"][0].get("last_login") else "HELD (an account that never signed in)"
    now = now or datetime.now(timezone.utc)
    if any(i.get("name") == invite_label(name) and i.get("expires")
           and datetime.fromisoformat(i["expires"].replace("Z", "+00:00")) > now for i in invs.get("results") or []):
        return "INVITED (link not yet used)"
    return MISSING


def binding_rows(apps: list, binds: list, declared: dict, merged: dict) -> list[dict]:
    """One row per application Authentik holds: declared tier, what is bound, and the verdict. OK is exactly
    the declared tier's policy and nothing else; an application nothing is bound to is open to every
    signed-in user. A machine client (authentik_agent_clients) carries no tier by design."""
    policy = {int(t["tier"]): f"nos-{t.get('name')}" for t in merged.get("authentik_rbac_tiers") or []
              if isinstance(t, dict) and str(t.get("tier")).isdigit()}
    machine = {str(c.get("slug")) for c in merged.get("authentik_agent_clients") or [] if isinstance(c, dict)}
    bound: dict[str, list[str]] = {}
    for b in binds:
        if not isinstance(b, dict) or not b.get("enabled", True):
            continue
        obj = b.get("policy_obj") or b.get("group_obj") or b.get("user_obj") or {}
        name = str(obj.get("name") or obj.get("username") or UNKNOWN)
        bound.setdefault(str(b.get("target")), []).append(("not " if b.get("negate") else "") + name)
    rows = []
    for app in sorted((a for a in apps if isinstance(a, dict)), key=lambda a: str(a.get("slug"))):
        slug, held = str(app.get("slug")), sorted(bound.get(str(app.get("pk")), []))
        tier = declared.get(slug)
        want = policy.get(int(tier)) if str(tier).isdigit() else None
        if tier is None:
            state = "machine client" if slug in machine else "no declared tier"
        elif not held:
            state = NO_BINDING
        elif want is None:
            state = UNKNOWN
        else:
            state = OK if held == [want] else OTHER_TIER
        rows.append({"slug": slug, "tier": tier, "want": want, "bound": held, "state": state})
    return rows


def tier_bindings(merged: dict, secrets: dict) -> list[dict] | None:
    """binding_rows() over the live Authentik, GET only; None when it cannot be asked."""
    tok = secrets.get("authentik_bootstrap_token") or ""
    if not tok:
        return None
    base = f"http://127.0.0.1:{_port(merged, 'authentik_port', 9003)}/api/v3"
    hdr = {"Authorization": f"Bearer {tok}"}
    # superuser_full_list: the plain list holds only what the token's user may open.
    apps = _pages(f"{base}/core/applications/?superuser_full_list=true", hdr)
    binds = _pages(f"{base}/policies/bindings/", hdr)
    if apps is None or binds is None:
        return None
    return binding_rows(apps, binds, declared_tiers(merged), merged)


def _declared_wing_scopes(name: str) -> str | None:
    """The manifest's wing.* scopes for an agent, sorted+joined; None = not an
    agent (door/operator tokens declare in the mint task instead)."""
    ay = REPO / "files/anatomy/agents" / name / "agent.yml"
    if not ay.is_file():
        return None
    try:
        import yaml
        doc = yaml.safe_load(ay.read_text(encoding="utf-8")) or {}
    except Exception:                                            # noqa: BLE001
        return None
    caps = (doc.get("audit") or {}).get("capability_scopes") or []
    return ",".join(sorted(c for c in caps if str(c).startswith("wing.")))


def wing_tokens() -> tuple[list[dict] | None, str]:
    """The api_tokens rows, as the estate holds them.

    Why here: minting is declared in roles/pazny.wing/tasks/post.yml, and
    provision-token.php only UPSERTS — it never reconciles absence. So the
    2026-08-26 roster close retired scout / remediator / upgrade-advisor and
    parked curator / migration-author, and every one of their bearer rows is
    still live. NULL scopes is not "unset", it is UNRESTRICTED
    (TokenRepository::permits returns true on an empty list), so a retired
    agent's row is the widest credential in the estate.
    """
    db = Path.home() / "wing/app/data/wing.db"
    # Shared RO open — 2026-08-20 measurement, bit again 2026-09-03
    # (agent-status): bare mode=ro dies when Wing has checkpointed the WAL.
    import importlib.util
    import sqlite3

    spec = importlib.util.spec_from_file_location(
        "_ledger_open", Path(__file__).resolve().parent / "_ledger_open.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conn, how = mod.open_ledger_ro(db)
    if conn is None:
        return None, how
    try:
        with conn:
            rows = conn.execute(
                # active=1 only: a deactivated row cannot authenticate (ruling 4 turned five
                # orphans off 2026-09-03) and listing it as UNRESTRICTED cried wolf.
                "SELECT name, scopes, last_used_at FROM api_tokens WHERE active = 1 ORDER BY name"
            ).fetchall()
        conn.close()
    except sqlite3.Error as e:
        return None, str(e)
    return [dict(r) for r in rows], ""


def trust_domain(paths: list[Path] | None = None) -> tuple[str, bool]:
    """(nos_trust_domain as resolved, known). Unknown while instance_name and
    tenant_domain are both still defaults: two such estates share every URI."""
    names = ("nos_trust_domain", "instance_name", "tenant_domain")
    got, base = resolved(names, paths), default_config()
    known = bool(got["nos_trust_domain"]) and any(got[n] != base.get(n) for n in names[1:])
    return str(got["nos_trust_domain"] or base.get("nos_trust_domain") or ""), known


def actor_roster() -> tuple[dict | None, str]:
    """(nos_identity.actors(), "") or (None, why): a duplicate name, an unknown kind or an
    unreadable agent.yml makes the roster UNKNOWN here, never a traceback."""
    try:
        return actors(), ""
    except (ValueError, OSError) as e:
        return None, str(e)


def actor_rows() -> list[dict]:
    """Each channel's spelling, its principal (None = UNMAPPED) and the URI."""
    domain, _ = trust_domain()
    rows = []
    for channel, spelling in actor_spellings():
        p = canonical_actor(spelling)
        rows.append({"channel": channel, "spelling": spelling, "principal": p,
                     "uri": spiffe_id(p, domain) if p and domain and "{{" not in domain else None})
    return rows


def main() -> int:
    roster, merged = declared_roster()
    secrets = _yaml(SECRETS)
    realms = realm_accounts(merged, secrets)

    if not roster:
        print("? declaration  nos_identities absent or unreadable — "
              "nothing to check the realms against")
    else:
        print(f"declared identities ({len(roster)}):")
        own = tier_groups(merged)
        for ident in roster:
            marks = []
            for realm in ident.get("realms", []) or []:
                if realm not in REALMS:
                    marks.append(f"{realm}={UNKNOWN} (no reader for realm)")
                    continue
                held = realms.get(realm)
                if held is None:
                    marks.append(f"{realm}={UNKNOWN} (realm unreadable)")
                elif realm == "authentik" and ident.get("invite"):
                    marks.append(f"{realm}=" + invite_state(
                        f"http://127.0.0.1:{_port(merged, 'authentik_port', 9003)}/api/v3",
                        {"Authorization": f"Bearer {secrets.get('authentik_bootstrap_token') or ''}"}, ident["name"],
                        invited=came_by_link(Path.home() / ".nos" / "invites")))
                elif ident["name"] in held:
                    marks.append(f"{realm}={OK}")
                else:
                    marks.append(f"{realm}={MISSING}")
            tier = str(ident.get("tier", "?"))
            groups = ",".join(own.get(int(tier), [])) if tier.isdigit() else ""
            print(
                f"  {ident['name']:<24} kind={ident.get('kind', '?'):<9}"
                f" tier={tier} groups={groups or UNKNOWN}  "
                + "  ".join(marks)
            )

    if any(
        realm == "woodpecker"
        and realms.get("woodpecker") is not None
        and i["name"] not in (realms.get("woodpecker") or [])
        for i in roster
        for realm in (i.get("realms") or [])
    ):
        print("  note: a Woodpecker user row materializes at first OAuth "
              "login — MISSING means never-logged-in OR allowlist-refused, "
              "the reader cannot tell which")

    declared_names = {i["name"] for i in roster}
    for realm in REALMS:
        held = realms.get(realm)
        if held is None:
            print(f"? {realm:<11} unreadable (no token or no answer) — "
                  "accounts UNKNOWN, not assumed fine")
            continue
        linger = lingering(merged, held)
        if linger:
            print(f"! {realm:<11} {linger}")
        extra = sorted(set(filter(None, held)) - declared_names
                       - {i["name"] for i in synthetic_identities(merged)})
        if extra:
            print(f"! {realm:<11} {UNDECLARED}: {', '.join(extra)} — "
                  "present in the realm, absent from nos_identities")

    rows = tier_bindings(merged, secrets)
    if rows is None:
        print("? tier bindings unreadable (no token or no answer) — "
              "which policy each application carries is UNKNOWN, not assumed bound")
    else:
        bad = [r for r in rows if r["state"] in (NO_BINDING, OTHER_TIER, UNKNOWN)]
        print(f"tier bindings ({len(rows)} applications, {len(bad)} not as declared):")
        for r in rows:
            mark = "!" if r["state"] in (NO_BINDING, OTHER_TIER) else ("?" if r["state"] == UNKNOWN else " ")
            print(f"{mark} {r['slug']:<24} tier={'-' if r['tier'] is None else r['tier']!s:<2}"
                  f" bound={', '.join(r['bound']) or '(nothing)':<20} {r['state']}"
                  + (f" (declared {r['want']})" if r["state"] == OTHER_TIER else ""))
        if any(r["state"] == NO_BINDING for r in rows):
            print("  note: NO BINDING = every signed-in user reaches the application; under "
                  "authentik_engine: tofu a new application gets its binding on the next converge")

    agents = realms.get("_woodpecker_agents")
    if agents is None:
        print("? woodpecker agent rows unreadable")
    else:
        print(f"woodpecker agent rows ({len(agents)}): " + "; ".join(agents))

    tokens, tokens_how = wing_tokens()
    if tokens is None:
        print(f"? wing api_tokens unreadable ({tokens_how}) — "
              "bearer rows UNKNOWN, not assumed clean")
    else:
        live_agents = {p.parent.name for p in
                       (REPO / "files/anatomy/agents").glob("*/agent.yml")}
        # Roster actors that are not agent profiles (nos_actors: organs, doors,
        # openclaw). Their absence from files/anatomy/agents is correct, not orphanhood.
        roster_names, _ = actor_roster()
        non_agents = None if roster_names is None else set(roster_names) - live_agents
        print(f"wing api_tokens ({len(tokens)}):")
        for t in tokens:
            flags = []
            if not (t["scopes"] or "").strip():
                flags.append("UNRESTRICTED (NULL scopes)")
            if t["name"] not in live_agents and t["name"] not in (non_agents or ()):
                flags.append("no agent.yml — retired or parked" if non_agents is not None
                             else "no agent.yml; actor roster UNKNOWN")
            if t["last_used_at"] is None:
                # provision UPSERT = delete+insert, so this resets on every
                # converge — it means "not since the last converge", not ever.
                flags.append("not used since last converge")
            # Ruling 3 (docs/doctrine/agentkit.md §6.3): the manifest is the
            # authority, the live row a projection — compare BOTH directions,
            # identity.md style. Found on first wiring: surveyor's row said
            # wing.read while its manifest (and one measured POST) said write.
            declared = _declared_wing_scopes(t["name"])
            if declared is not None:
                live = ",".join(sorted(x for x in (t["scopes"] or "").split(",") if x))
                if live != declared:
                    flags.append(f"SCOPE MISMATCH: manifest={declared or '(none)'} live={live or '(null)'}")
            print(f"  {t['name']:<24} scopes={t['scopes'] or '(null)':<22}"
                  + ("  " + "; ".join(flags) if flags else ""))
        held = {t["name"] for t in tokens}
        for name in sorted(live_agents - held - (non_agents or set())):
            declared = _declared_wing_scopes(name)
            if declared:
                print(f"  ? {name}: manifest declares {declared} and no active "
                      "row exists — the grant is unmintable until provisioned")
        print("  note: deactivating a row is a WRITE and belongs to the "
              "operator — provision-token.php --deactivate is the machinery")

    roster_names, why = actor_roster()
    if roster_names is None:
        print(f"? actors      roster unreadable ({why}) — every principal UNKNOWN, not assumed mapped")
    else:
        domain, known = trust_domain()
        print(f"actors ({len(roster_names)} in the roster; trust domain "
              + (domain if known else f"{UNKNOWN} — {domain}: instance_name and tenant_domain are "
                 "still defaults, so two default estates share every URI") + "):")
    for r in [] if roster_names is None else actor_rows():
        if r["principal"]:
            print(f"  {r['channel']:<17} {r['spelling']:<24} {r['principal']:<28} {r['uri'] or UNKNOWN}")
        elif r["spelling"] in PERSONS:
            print(f"  {r['channel']:<17} {r['spelling']:<24} person — outside the roster")
        else:
            print(f"! {r['channel']:<17} {r['spelling']:<24} UNMAPPED — no roster actor (nos_actors)")

    # The machine rosters are declared elsewhere on purpose; count them so
    # this report names every identity channel, without re-typing them.
    clients = merged.get("authentik_agent_clients", []) or []
    print(f"machine identities: {len(clients)} authentik_agent_clients "
          "(declared in the default layers); 3 loop identities "
          "(files/anatomy/bone/loopauth.py)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

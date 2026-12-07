"""The operator's own people (nos_extra_identities) are real accounts.

The profile builder's People step writes `nos_extra_identities: [{name, email,
tier}]` into config.yml — never a password. Pinned here, end to end offline:
main.yml refuses a malformed or colliding entry before anything renders, then
derives one password per name (nos_secret_map user_leaf, service nos-identity —
a dynamic name has no registry row); the REAL plugin-loader render of the
blueprint creates each person active in exactly their tier's group with that
password, and REFUSES to render a person without one; the first-login walk and
identity-status carry them; and the page's own output is the input.
"""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "files/anatomy/module_utils"))
import load_plugins as lp  # noqa: E402
sys.path.insert(0, str(REPO / "tools"))
import nos_identity as ni  # noqa: E402
import nos_secret_derive as derive  # noqa: E402

CFG = ni.default_config()
PLUGIN = REPO / "files/anatomy/plugins/authentik-base"
BP = "blueprints/00-admin-groups.yaml.j2"
PEOPLE = [{"name": "jana.novak", "email": "Jana@Example.test", "tier": 3},
          {"name": "petr", "email": "petr@example.test", "tier": 1}]


def _mod(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, REPO / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tier_group(tier: int) -> str:
    return next(t for t in CFG["authentik_rbac_tiers"] if t["tier"] == tier)["groups"][-1]


def _ctx(tmp: Path, people: list[dict], passwords: dict | None = None, **extra) -> dict:
    ctx = {"stacks_dir": str(tmp), "tenant_domain": "example.test", "nos_primary_admin": "op",
           "nos_operator_email": "op@example.test", "default_admin_email": "admin@example.test",
           "authentik_bootstrap_password": "pw-akadmin", "nos_operator_password": "pw-op",
           "nos_tester_password": "pw-tester", "authentik_bootstrap_token": "tok",
           "authentik_default_groups": CFG["authentik_default_groups"],
           "authentik_rbac_tiers": CFG["authentik_rbac_tiers"], "nos_test_users_enabled": False,
           "nos_extra_identities": people,
           "nos_extra_identity_passwords": {p["name"]: f"pw-{p['name']}" for p in people} if passwords is None else passwords}
    ctx.update(extra)
    env = jinja2.Environment()
    rend = lambda i: {k: env.from_string(v).render(**ctx) if isinstance(v, str) else v for k, v in i.items()}  # noqa: E731
    ctx["nos_identities"] = [rend(i) for i in CFG["nos_identities"]]
    ctx["nos_synthetic_identities"] = [rend(i) for i in ni.synthetic_identities()]   # main.yml adopts the profile's
    return ctx


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor("!Find", lambda ld, n: ("Find", ld.construct_sequence(n, deep=True)))


def _render_users(tmp: Path, people: list[dict], passwords: dict | None = None, **extra) -> dict:
    plugin = lp.Plugin.from_manifest_file(PLUGIN / "plugin.yml")
    lp._run_actions(plugin, "pre_compose", [{"render_dir": "provisioning.blueprints"}], _ctx(tmp, people, passwords, **extra))
    doc = yaml.load((tmp / "infra/authentik/blueprints/00-admin-groups.yaml").read_text(), _Loader)
    out: dict = {}
    for e in doc["entries"]:
        if e["model"] == "authentik_core.user":
            out.setdefault(e["identifiers"]["username"], []).append(e)
    return out


def test_the_roster_extension_is_declared_empty():
    assert CFG["nos_extra_identities"] == [], "the operator's list starts empty; config.yml fills it"


def test_each_person_is_active_in_their_tier_group_with_the_derived_password(tmp_path):
    users = _render_users(tmp_path, PEOPLE)
    assert "akadmin" in users and "op" in users, "positive control: the always-on accounts vanished"
    for p in PEOPLE:
        create, keep = users[p["name"]]
        # Set ONCE: the person owns the password after the first sign-in.
        assert create["state"] == "created" and create["attrs"]["password"] == f"pw-{p['name']}", p["name"]
        a = keep["attrs"]
        assert keep["state"] == "present" and "password" not in a, "a re-applied password undoes the person's own"
        assert a["is_active"] is True and a["email"] == p["email"].lower()
        assert a["groups"] == [("Find", ["authentik_core.group", ["name", _tier_group(p["tier"])]])], a["groups"]
        assert a["attributes"] == {"declared_by": "nos_extra_identities"}
    assert _tier_group(1) == "nos-admins" and _tier_group(3) == "nos-users", "tier → group meaning moved"
    role = (REPO / "roles/pazny.authentik/templates" / BP).read_text()
    assert role == (PLUGIN / BP).read_text(), "the role-side copy drifted from the rendered one"


def test_a_person_without_a_derived_password_is_refused_not_created_open(tmp_path):
    with pytest.raises(Exception, match="no derived password for petr"):
        _render_users(tmp_path, PEOPLE, passwords={"jana.novak": "pw"})
    assert "petr" not in _render_users(tmp_path / "none", []), "no people, no accounts"


def _task(name: str) -> dict:
    """A task from main.yml's play, by name — the source the playbook runs."""
    for play in yaml.safe_load((REPO / "main.yml").read_text()):
        for section in ("pre_tasks", "tasks", "post_tasks"):
            for t in play.get(section) or []:
                if t.get("name") == name:
                    return t
    raise AssertionError(f"main.yml has no task {name!r}")


def _holds(task: dict, ctx: dict) -> bool:
    env = lp._jinja_env()
    ctx = dict(ctx)
    for k, v in (task.get("vars") or {}).items():               # task vars are lists: render them as data
        ctx[k] = json.loads(env.from_string("{{ (" + v.strip()[2:-2] + ") | to_json }}").render(**ctx))
    return all(env.from_string("{{ (" + c + ") }}").render(**ctx) == "True" for c in task["ansible.builtin.assert"]["that"])


def _accepts(people: list[dict], tmp: Path) -> bool:
    ctx = _ctx(tmp, people)
    shape = _task("[Identities] Every extra person is well-formed")
    return all(_holds(shape, {**ctx, "item": p}) for p in people) and \
        _holds(_task("[Identities] No extra person collides with a declared account"), ctx)


@pytest.mark.parametrize("people,why", [
    ([{"name": "Jana", "email": "j@x.test", "tier": 3}], "uppercase name"),
    ([{"name": "jana-", "email": "j@x.test", "tier": 3}], "trailing dash"),
    ([{"name": "jana", "email": "nope", "tier": 3}], "no e-mail"),
    ([{"name": "jana", "email": "j@x.test", "tier": 5}], "no such tier"),
    ([{"name": "jan.a", "email": "a@x.test", "tier": 3}, {"name": "jan-a", "email": "b@x.test", "tier": 3}], "one secret subtree"),
    ([{"name": "alice", "email": "a2@x.test", "tier": 3}], "a declared account's name"),
    ([{"name": "op", "email": "o@x.test", "tier": 3}], "the operator's name"),
    ([{"name": "jana", "email": "ADMIN@example.test", "tier": 3}], "akadmin's e-mail"),
])
def test_main_yml_refuses_a_malformed_or_colliding_person(people, why, tmp_path):
    assert _accepts(PEOPLE, tmp_path), "positive control: a good list is refused"
    assert not _accepts(people, tmp_path), f"accepted: {why}"


def test_the_page_checks_names_with_the_playbooks_rule():
    shape = _task("[Identities] Every extra person is well-formed")["ansible.builtin.assert"]["that"][0]
    rule = re.search(r"regex_search\('(.+?)'\)", shape).group(1)
    tpl = (REPO / "tools/profile-builder/index.html.tpl").read_text()
    assert f"const NAME_RE = /{rule}/" in tpl, "the page would accept a name the playbook refuses, or the reverse"


def test_the_password_is_a_per_name_user_leaf_never_in_config():
    derive_task = _task("[Identities] Derive each extra person's password (user scope)")
    m = derive_task["nos_secret_map"]
    assert m["mode"] == "user_leaf" and m["service"] == "nos-identity" and m["purpose"] == "password"
    assert derive_task["no_log"] is True and "nos_extra_identities" in derive_task["loop"]
    fact = _task("[Identities] Expose the extra people's passwords")
    assert fact["no_log"] is True and "nos_extra_identity_passwords" in fact["ansible.builtin.set_fact"]
    master = bytes(range(32))
    leaves = {n: derive.user_leaf(master, derive.slugify_uid(n), "nos-identity", "password") for n in ("jana", "petr")}
    assert len(set(leaves.values())) == 2 and all(len(v) == 43 for v in leaves.values())
    assert leaves["jana"] != derive.user_leaf(master, "jana", "bsky", "password"), "the PDS leaf must not be the login"
    v1 = m["v1_suffix"].replace("{{ item.name }}", "jana")
    assert derive.v1_leaf("pfx", v1) == "pfx_pw_identity_jana"


def test_the_first_login_walk_carries_them_with_tier_and_password():
    task = yaml.safe_load((REPO / "tasks/first-login.yml").read_text())[0]
    ctx = _ctx(Path("/nonexistent"), PEOPLE)
    ctx["lookup"] = lp.vars_lookup(ctx)
    walked = {x["name"]: x for x in json.loads(lp._jinja_env().from_string(task["environment"]["NOS_FIRST_LOGIN"]).render(**ctx))}
    for p in PEOPLE:
        # realms (2026-10-19): an app may admit only one realm (jupyterhub: unix);
        # an extra person who names none is authentik-only.
        assert walked[p["name"]] == {"name": p["name"], "tier": p["tier"], "password": f"pw-{p['name']}",
                                     "realms": p.get("realms", ["authentik"]), "own_password": True}
    assert "own_password" not in walked["akadmin"], "a system account's refused login stays a failure"
    assert "akadmin" in walked, "positive control: the declared roster is still walked"


def test_identity_status_declares_them(monkeypatch):
    ids = _mod("ids", "tools/identity-status.py")
    monkeypatch.setattr(ids, "_yaml", lambda path: {"config.yml": {"nos_extra_identities": PEOPLE}}.get(path.name, {}))
    roster, _ = ids.declared_roster()
    got = {r["name"]: r for r in roster}
    assert got["petr"]["realms"] == ["authentik"] and got["petr"]["kind"] == "user" and got["petr"]["tier"] == 1


@pytest.mark.skipif(not shutil.which("node"), reason="node runs the page's own renderConfig")
def test_what_the_page_writes_is_what_the_blueprint_renders(tmp_path):
    pb = _mod("pb", "tools/profile-builder-build.py")
    tpl = (REPO / "tools/profile-builder/index.html.tpl").read_text()
    logic = re.search(r'<script id="logic">(.*?)</script>', tpl, re.S).group(1)
    s = {"fields": {"global_password_prefix": "FAKEprefix12345678"}, "picks": {}, "mail": None, "manual": {},
         "people": [{"name": p["name"], "email": p["email"], "tier": str(p["tier"])} for p in PEOPLE]}
    out = subprocess.run(["node", "-e", logic + f"\nconst DATA={json.dumps(pb.build())};\nconst s={json.dumps(s)};\n"
                          "console.log(JSON.stringify({p: problems(DATA, s), y: renderConfig(DATA, s, mergeFlags(DATA, s.picks, s.mail, s.manual))}));"],
                         capture_output=True, text=True, check=True)
    res = json.loads(out.stdout)
    assert res["p"] == [], res["p"]
    people = yaml.safe_load(res["y"])["nos_extra_identities"]
    assert "password" not in res["y"].split("nos_extra_identities:", 1)[1].split("# services")[0].replace("nos-identity password", "")
    assert _accepts(people, tmp_path), "the playbook would refuse what the page wrote"
    users = _render_users(tmp_path, people)
    assert {p["name"] for p in PEOPLE} <= set(users)


def test_a_persons_own_password_is_not_a_failure_but_the_initial_one_is_named(monkeypatch, capsys):
    fl = _mod("fl", "tools/nos-first-login.py")
    monkeypatch.setattr(fl, "_plan", lambda: [])
    def login(name, *a, **k):
        if name in ("petr", "akadmin"):
            raise RuntimeError("refused")
        return object()
    monkeypatch.setattr(fl, "login", login)
    monkeypatch.setenv("NOS_FIRST_LOGIN", json.dumps([{"name": "petr", "password": "x", "own_password": True},
                                                      {"name": "jana", "password": "x", "own_password": True}]))
    assert fl.main(["--auth-host", "auth.x"]) == 0
    out = capsys.readouterr().out
    assert "petr: signs in with their own password" in out and "jana: still on the INITIAL password" in out
    monkeypatch.setenv("NOS_FIRST_LOGIN", json.dumps([{"name": "akadmin", "password": "x"}]))
    assert fl.main(["--auth-host", "auth.x"]) == 1


def test_an_operator_who_owns_their_password_keeps_it(tmp_path):
    """MEASURED 2026-10-20 (spark1): nos_operator_owns_password: true made first-login
    and verify accept a refusal, but 00 still re-applied the derived password on every
    converge, so the password the operator set the day before stopped working."""
    derived = _render_users(tmp_path / "d", [])["op"]
    assert [e["state"] for e in derived] == ["present"] and derived[0]["attrs"]["password"] == "pw-op", \
        "positive control: by default the operator stays on the derived password"
    create, keep = _render_users(tmp_path / "o", [], nos_operator_owns_password=True)["op"]
    assert create["state"] == "created" and create["attrs"]["password"] == "pw-op", "the first install still sets it"
    assert keep["state"] == "present" and "password" not in keep["attrs"], "a re-applied password undoes the operator's own"
    assert keep["attrs"]["is_active"] is True
    assert keep["attrs"]["groups"] == [("Find", ["authentik_core.group", ["name", "nos-admins"]])]




# ── invite: true (row identity-invite-in-converge, ruling "Strict" 2026-12-06) ─
INVITED = {"name": "eva.k", "email": "Eva@Example.test", "tier": 2, "invite": True}


def test_an_invited_person_is_held_to_their_tier_only_once_they_exist(tmp_path):
    # Only the non-invited people have a leaf: a render that indexed eva's would fail.
    pw = {p["name"]: "pw" for p in PEOPLE}
    users = _render_users(tmp_path, PEOPLE + [INVITED], passwords=pw)
    (keep,) = users["eva.k"]   # no created entry: her invitation creates her, with her own password
    assert keep["state"] == "present" and "password" not in keep["attrs"]
    assert keep["conditions"] == [("Find", ["authentik_core.user", ["username", "eva.k"]])], "absent → never created"
    assert keep["attrs"]["is_active"] is True and keep["attrs"]["email"] == "eva@example.test"
    assert keep["attrs"]["groups"] == [("Find", ["authentik_core.group", ["name", _tier_group(2)]])]
    assert all("conditions" not in e for p in PEOPLE for e in users[p["name"]]), "only invitees are conditional"
    env = lp._jinja_env()
    loop = _task("[Identities] Derive each extra person's password (user scope)")["loop"]
    assert env.from_string(loop).render(nos_extra_identities=PEOPLE + [INVITED]) == str(PEOPLE)
    walk = yaml.safe_load((REPO / "tasks/first-login.yml").read_text())[0]["environment"]["NOS_FIRST_LOGIN"]
    ctx = _ctx(Path("/nonexistent"), PEOPLE + [INVITED], passwords=pw)
    ctx["lookup"] = lp.vars_lookup(ctx)
    assert "eva.k" not in {x["name"] for x in json.loads(env.from_string(walk).render(**ctx))}
    assert _accepts(PEOPLE + [INVITED], tmp_path), "positive control: an invited person is accepted"
    assert not _accepts(PEOPLE + [{**INVITED, "realms": ["authentik", "unix"]}], tmp_path), "invite + unix login"
    assert not _accepts([{**INVITED, "invite": "yes"}], tmp_path), "invite is a boolean"
    assert not _accepts([{**INVITED, "invite": 1}], tmp_path), "1 would be skipped by 00 yet never invited"
    assert not _accepts([{**INVITED, "tier": 1}], tmp_path), "tier 1 is never invited by link"


def test_each_tier_flow_asks_only_a_ruled_password_and_grants_exactly_its_group(tmp_path):
    _render_users(tmp_path, [])
    entries = yaml.load((tmp_path / "infra/authentik/blueprints/40-enrollment-flow.yaml").read_text(), _Loader)["entries"]
    named = {e["identifiers"].get("name"): e for e in entries}
    # No username/e-mail prompt: the invitee cannot retype what the invitation fixes.
    prompt = named["nos-invite-password"]["attrs"]
    assert [f[1][1][1] for f in prompt["fields"]] == ["password", "password_repeat"]
    assert prompt["validation_policies"] == [("Find", ["authentik_policies_password.passwordpolicy",
                                                       ["name", "nos-password-policy"]])]
    # 40 declares 50's policy so it imports alone; the two must stay one rule.
    mfa = yaml.load(lp._jinja_env().from_string(
        (PLUGIN / "blueprints/50-mfa-policy.yaml.j2").read_text()).render(enforce_mfa=True), _Loader)["entries"]
    assert named["nos-password-policy"] == next(e for e in mfa if e["identifiers"].get("name") == "nos-password-policy")
    slugs = {e["identifiers"]["slug"] for e in entries if e["model"] == "authentik_flows.flow"}
    assert "nos-invite-t1" not in slugs and "nos-invite-write-t1" not in named, "tier 1 has no invite flow"
    for n in (2, 3, 4):
        group = named[f"nos-invite-write-t{n}"]["attrs"]["create_users_group"]
        assert group == ("Find", ["authentik_core.group", ["name", _tier_group(n)]]), (n, group)
        stages = {e["identifiers"]["order"]: e["attrs"]["stage"][1][1][1] for e in entries
                  if e["model"] == "authentik_flows.flowstagebinding"
                  and e["identifiers"]["target"] == ("Find", ["authentik_flows.flow", ["slug", f"nos-invite-t{n}"]])}
        assert stages == {10: "nos-invitation-stage", 20: "nos-invite-password", 30: f"nos-invite-write-t{n}",
                          40: "nos-enrollment-user-login"}, stages


class _Fake:
    """Authentik's users/flows/invitations API, in memory; `fail` maps a path prefix to an HTTP code."""

    def __init__(self):
        self.users, self.invites, self.posted, self.deleted, self.fail = [], [], [], [], {}

    def __call__(self, method, path, body=None):
        import urllib.error
        for pre, code in self.fail.items():
            if path.startswith(pre):
                raise urllib.error.HTTPError(path, code, "x", {}, None)
        if path.startswith("/core/users/"):
            return {"results": [u for u in self.users if path.endswith("=" + u["username"])]}
        if path.startswith("/flows/instances/"):
            return {"results": [{"pk": "flow-" + path.rsplit("-t", 1)[1]}]}
        if method == "GET":
            return {"results": list(self.invites), "pagination": {"next": 0}}
        if method == "DELETE":
            self.deleted.append(path)
            self.invites = [i for i in self.invites if f"/{i['pk']}/" not in path]
            return None
        self.posted.append(body)
        self.invites.append({**body, "pk": f"pk{len(self.posted)}"})
        return self.invites[-1]


def test_the_converge_mints_once_revokes_the_undeclared_and_never_prints_the_link(tmp_path, capsys, monkeypatch):
    from datetime import datetime, timezone
    inv = _mod("inv", "tools/nos-invite.py")
    now, later = datetime(2026, 12, 6, tzinfo=timezone.utc), datetime(2026, 12, 10, tzinfo=timezone.utc)
    fake, d, f = _Fake(), tmp_path / "inv", tmp_path / "inv/eva.k.url"
    fake.invites.append({"name": "nos-invite-eva-k-1a2b3c4d", "pk": "wing1"})   # Wing's: never ours to revoke

    def run(people, at=now):
        rc = inv.run(people, fake, "https://auth.x", d, at)
        return rc, capsys.readouterr().out

    rc, out = run([INVITED])
    assert rc == 0 and "new link" in out
    assert f.read_text() == "https://auth.x/if/flow/nos-invite-t2/?itoken=pk1\n"
    assert (f.stat().st_mode & 0o777) == 0o600 and (d.stat().st_mode & 0o777) == 0o700
    p = fake.posted[0]
    assert p["single_use"] is True and p["flow"] == "flow-2" and p["expires"].startswith("2026-12-09")
    assert p["fixed_data"] == {"username": "eva.k", "email": "eva@example.test", "name": "eva.k"}
    assert p["name"] == "nos-converge-invite-eva-k", "a slug, disjoint from Wing's nos-invite-<tenant>-<hex>"
    assert run([INVITED]) == (0, f"eva.k: INVITED — link kept in {f}\n") and len(fake.posted) == 1
    rc, out = run([INVITED], later)
    assert rc == 0 and "new link" in out, "an expired link is replaced"
    assert fake.deleted == ["/stages/invitation/invitations/pk1/"] and len(fake.posted) == 2
    # No longer declared: the invitation and the file go; Wing's stays.
    rc, out = run([])
    assert rc == 0 and "eva-k: REVOKED" in out and not f.exists() and [i["pk"] for i in fake.invites] == ["wing1"]
    # Signed in: ACTIVE, no link, and a leftover invitation of theirs is revoked.
    run([INVITED])
    fake.users = [{"username": "eva.k", "last_login": "2026-12-10T10:00:00Z"}]
    rc, out = run([INVITED], later)
    assert rc == 0 and "ACTIVE" in out and not f.exists() and [i["pk"] for i in fake.invites] == ["wing1"]
    # Never signed in: HELD fails the run (the account may carry a derived password).
    fake.users[0]["last_login"] = None
    rc, out = run([INVITED])
    assert rc == 1 and "HELD" in out
    # Signed in but never invited by us (switched to invite: true later): HELD (ruling 2026-12-07).
    fake.users = [{"username": "jana", "last_login": "2026-12-10T10:00:00Z"}]
    rc, out = run([{**INVITED, "name": "jana"}])
    assert rc == 1 and "predates invite: true" in out and "jana" not in inv.enrolled(d)
    assert "eva.k" in inv.enrolled(d), "the account made through our link was recorded"
    assert run([{**INVITED, "name": "bob", "tier": 1}])[0] == 1, "tier 1 refused by the tool too"
    # A 4xx is final (rc 1, not retried); a 5xx is transport (rc 2); an unreadable list deletes nothing.
    fake.users, fake.fail = [], {"/core/users/": 403}
    assert run([INVITED])[0] == 1
    fake.fail = {"/core/users/": 503}
    assert run([INVITED])[0] == 2
    d.mkdir(exist_ok=True)
    f.write_text("x")
    fake.fail, before = {"/stages/invitation/invitations/": 502}, list(fake.invites)
    assert run([])[0] == 2 and f.exists() and fake.invites == before
    # main(): names and verdicts only — never the link, the itoken or the token.
    fresh = _Fake()
    monkeypatch.setattr(inv, "_call", lambda api, token, m, path, body=None: fresh(m, path, body))
    monkeypatch.setenv("AUTHENTIK_TOKEN", "TOK-SECRET")
    monkeypatch.setenv("NOS_INVITES", json.dumps([INVITED]))
    assert inv.main(["--api", "http://a", "--public", "https://auth.x", "--dir", str(tmp_path / "m")]) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("eva.k: INVITED") and (tmp_path / "m/eva.k.url").is_file()
    assert "itoken" not in printed and "pk1" not in printed and "TOK-SECRET" not in printed
    task = yaml.safe_load((REPO / "tasks/identity-invites.yml").read_text())[0]
    assert task["no_log"] is True and "selectattr('invite', 'true')" in task["environment"]["NOS_INVITES"]
    assert task["until"] == "_invites.rc != 2", "only transport/5xx is retried"


def test_identity_status_reads_the_invite_state_from_authentik(monkeypatch):
    ids = _mod("ids", "tools/identity-status.py")
    answers: dict = {}
    monkeypatch.setattr(ids, "_get", lambda url, headers: answers.get(url.split("?")[0].rsplit("/v3", 1)[1]))
    future = "2099-01-01T00:00:00Z"
    for users, invs, want in [
        ([{"last_login": "2026-12-06T00:00:00Z"}], [], "ACTIVE"),
        ([{"last_login": None}], [], "HELD"),
        ([], [{"name": "nos-converge-invite-eva-k", "expires": future}], "INVITED"),
        ([], [{"name": "nos-converge-invite-eva-k", "expires": "2020-01-01T00:00:00Z"}], "MISSING"),
        ([], [{"name": "nos-invite-eva-k-1a2b3c4d", "expires": future}], "MISSING"),
    ]:
        answers.update({"/core/users/": {"results": users}, "/stages/invitation/invitations/": {"results": invs}})
        assert ids.invite_state("http://a/api/v3", {}, "eva.k").startswith(want), want
    answers["/core/users/"] = {"results": [{"last_login": "2026-12-06T00:00:00Z"}]}
    assert ids.invite_state("http://a/api/v3", {}, "eva.k", invited=set()).startswith("HELD"), "no link of ours made it"
    assert ids.invite_state("http://a/api/v3", {}, "eva.k", invited={"eva.k"}).startswith("ACTIVE")
    answers.clear()
    assert ids.invite_state("http://a/api/v3", {}, "eva.k").startswith(ids.UNKNOWN), "unreadable is never a verdict"

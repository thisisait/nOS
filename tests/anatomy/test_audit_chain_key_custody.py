"""Gate: the audit chain key is held by Bone, Wing and the verify job only (A2, ruling 2026-12-11).

WHY. The chain key signs wing.db `events`, so whoever holds it can re-sign history. main.yml mints it
once, ~/.nos/secrets.yml persists it, and with audit_chain_key_apart on the converge writes it to
audit_chain_key_file (0600). Only the PATH travels. A value in a job env would land in
pulse_jobs.env_json, which listDue hands to the daemon in the clear.

THE CHECK. Templates are rendered with the switch on, never grepped (comments name the key). The path
goes to Bone (plist and Linux env), Wing (plist and env file), the audit-chain-verify job, and two converge
tasks, the retention purge and the enable-anchor backfill; to no other host env, job or task. The value
is in the rendered secrets.yml and in nothing else. A name layer backs the renders: `audit_chain_key` is
referenced only where it is minted, persisted and written.

ON DISK (operator ruling 2026-12-11 R1(4)): beside chain.key lie `<key>.pin` (key ids, boundaries) and
`<key>.retired-*` (old key values a rotation keeps). Both belong with chain.key and ~/.nos/secrets.yml.

CEILING. Every organ runs as one uid: a 0600 file lowers exposure but is not a boundary (nos-user-macos).
"""
from __future__ import annotations

import importlib.util
import json
import plistlib
import re
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import nos_identity as ni  # noqa: E402

KEY = "FAKE-audit-chain-key-never-rendered"
PATH = "/Users/op/.nos/audit/chain.key"  # audit_chain_key_file rendered with HOME=/Users/op
ENV_NAME = "WING_AUDIT_CHAIN_KEY_FILE"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"_custody_{name}", REPO / "tests/anatomy" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


R = _load("test_a_host_job_runs_under_its_organ_name")  # every default layer, rendered as Ansible reads it
R.ENV.filters["combine"] = lambda a, *b: {k: v for d in (a, *b) for k, v in d.items()}
R.ENV.filters["ternary"] = lambda c, a, b=None: a if c else b
CATALOG = _load("test_pulse_command_allowlist")


def _ctx(on: bool) -> dict:
    return {"audit_chain_key_apart": on, "audit_chain_key": KEY, "wing_audit_chain_enabled": True,
            "medulla_read_routes": ["audit"], "install_authentik": True, "install_face": True}


def _render(rel: str, on: bool) -> str:
    return R._render((REPO / rel).read_text(encoding="utf-8"), **_ctx(on))


def _plist_env(rel: str, on: bool) -> dict:
    return plistlib.loads(_render(rel, on).encode())["EnvironmentVariables"]


def _envfile(rel: str, on: bool) -> dict:
    lines = [ln for ln in _render(rel, on).splitlines() if "=" in ln and not ln.lstrip().startswith("#")]
    return dict(ln.split("=", 1) for ln in lines)


def _bone_systemd_env(on: bool) -> dict:
    tasks = yaml.safe_load((REPO / "roles/pazny.bone/tasks/main.yml").read_text(encoding="utf-8"))
    expr = next(t["ansible.builtin.set_fact"]["_bone_systemd_env"] for t in tasks
                if "_bone_systemd_env" in (t.get("ansible.builtin.set_fact") or {}))
    got: list = []
    probe = "{{ _probe(" + expr.strip().removeprefix("{{").removesuffix("}}") + ") }}"
    R._jinja(probe, R.Lazy({**R.CTX, **_ctx(on), "_probe": got.append}))
    return got[0]


def _catalog_export(on: bool) -> str:
    """What wing post.yml exports for the catalog's {{ audit_chain_key_file }} token."""
    tasks = yaml.safe_load((REPO / "roles/pazny.wing/tasks/post.yml").read_text(encoding="utf-8"))
    env = next(t["environment"] for t in tasks if "discover-pulse-catalog.py" in str(t.get("ansible.builtin.command")))
    return R._render(env["NOS_AUDIT_CHAIN_KEY_FILE"], **_ctx(on))


def _jobs(on: bool, monkeypatch) -> dict[str, dict]:
    monkeypatch.setenv("NOS_AUDIT_CHAIN_KEY_FILE", _catalog_export(on))
    return {f"{j['plugin_name']}:{j['job']['name']}": j["job"].get("env") or {} for j in CATALOG._declared_jobs("")}


HOLDERS = {  # rendered host env -> must it carry the path?
    "roles/pazny.bone/templates/bone.plist.j2": True,
    "roles/pazny.wing/templates/wing.plist.j2": True,
    "roles/pazny.pulse/templates/pulse.plist.j2": False,
    "roles/pazny.pulse/templates/medulla-pulse.plist.j2": False,
    "roles/pazny.thalamus/templates/thalamus.plist.j2": False,
}
ENVFILES = {"roles/pazny.wing/templates/wing.env.j2": True, "roles/pazny.thalamus/templates/thalamus.env.j2": False}
VERIFY_JOB = "wing-base:audit-chain-verify"


def test_the_switch_is_declared_off():
    # Flipping it re-keys a live signed chain: the operator's call, in config.yml, after a wing.db backup.
    assert R.CTX.get("audit_chain_key_apart") is False
    assert R._render("{{ audit_chain_key_file }}") == PATH


def test_the_path_reaches_bone_wing_and_the_verify_job_only(monkeypatch):
    envs = {rel: _plist_env(rel, True) for rel in HOLDERS} | {rel: _envfile(rel, True) for rel in ENVFILES}
    envs["bone systemd env"] = _bone_systemd_env(True)
    for rel, holds in (HOLDERS | ENVFILES | {"bone systemd env": True}).items():
        values = [str(v) for v in envs[rel].values()]
        if holds:
            assert envs[rel].get(ENV_NAME) == PATH, f"{rel} lacks {ENV_NAME}={PATH}"
        else:
            assert ENV_NAME not in envs[rel] and PATH not in values, f"{rel} carries the chain key path"
    jobs = _jobs(True, monkeypatch)
    assert jobs[VERIFY_JOB].get(ENV_NAME) == PATH, jobs[VERIFY_JOB]
    holders = sorted(j for j, env in jobs.items() if ENV_NAME in env or PATH in json.dumps(env))
    assert holders == [VERIFY_JOB], f"jobs that carry the chain key path: {holders}"


#: Converge tasks whose `environment:` carries the path (operator ruling 2026-12-11 R1(4)).
TASK_HOLDERS = {
    ("tasks/audit-retention.yml", "[Audit retention] Purge wing.db events older than "
     "{{ wing_audit_retention_days | default(365) }} days"): ENV_NAME,
    ("roles/pazny.wing/tasks/post.yml", "[pazny.wing] Record audit-chain enable anchor (idempotent)"): ENV_NAME,
}


def _tasks(node):
    for t in node if isinstance(node, list) else []:
        if isinstance(t, dict):
            yield t
            for k in ("block", "rescue", "always"):
                yield from _tasks(t.get(k))


def test_the_purge_and_the_backfill_hold_the_path_and_no_other_task():
    files = [REPO / "main.yml", *(REPO / "tasks").rglob("*.yml"), *(REPO / "roles").glob("*/tasks/**/*.yml")]
    seen = {}
    for f in files:
        for t in _tasks(yaml.safe_load(f.read_text(encoding="utf-8"))):
            env = t.get("environment")
            # The catalog export (post.yml) hands the path to the verify job only: _catalog_export, above.
            if env is not None and "audit_chain_key_file" in json.dumps(env) and "discover-pulse-catalog" not in str(t):
                seen[(str(f.relative_to(REPO)), t.get("name"))] = env
    assert set(seen) == set(TASK_HOLDERS), f"tasks that carry the chain key path: {sorted(seen)}"
    for env in seen.values():
        assert R._render(env, **_ctx(True)) == str({ENV_NAME: PATH}), env
        assert R._render(env, **_ctx(False)) == "{}", env


def test_the_value_is_in_secrets_yml_and_in_no_render(monkeypatch):
    stored = yaml.safe_load(_render("templates/secrets.yml.j2", True))
    assert stored["audit_chain_key"] == KEY, "secrets.yml does not persist the minted key"
    renders = [_render(rel, True) for rel in [*HOLDERS, *ENVFILES, "roles/pazny.face/templates/compose.yml.j2"]]
    renders += [repr(_bone_systemd_env(True)), json.dumps(_jobs(True, monkeypatch))]
    assert not [r[:80] for r in renders if KEY in r], "the chain key value reached a rendered env"


def test_the_face_holds_neither():
    face = yaml.safe_load(_render("roles/pazny.face/templates/compose.yml.j2", True))
    text = json.dumps(face["services"], default=str)
    assert ENV_NAME not in text and PATH not in text and KEY not in text


def test_switch_off_renders_no_path(monkeypatch):
    for rel in [r for r, holds in HOLDERS.items() if holds]:
        assert ENV_NAME not in _plist_env(rel, False), rel
    assert ENV_NAME not in _envfile("roles/pazny.wing/templates/wing.env.j2", False)
    assert ENV_NAME not in _bone_systemd_env(False)
    assert _jobs(False, monkeypatch)[VERIFY_JOB].get(ENV_NAME) == "", "off: the job's path must be empty"


def test_the_key_file_is_written_0600_without_a_log():
    tasks = yaml.safe_load((REPO / "main.yml").read_text(encoding="utf-8"))[0]["tasks"]
    names = [t.get("name", "") for t in tasks]
    write = next(t for t in tasks if "audit_chain_key" in str(t.get("ansible.builtin.copy", {}).get("content", "")))
    copy = write["ansible.builtin.copy"]
    assert copy["dest"] == "{{ audit_chain_key_file }}" and copy["mode"] == "0600" and copy["force"] is False
    assert write["no_log"] is True and write.get("diff") is False and "always" in write["tags"]
    assert "audit_chain_key_apart" in str(write["when"])
    persist = names.index("[Secrets] Persist runtime secrets to ~/.nos/secrets.yml")
    assert names.index(write["name"]) > persist, "the key file is written from the persisted value"
    parent = tasks[names.index(write["name"]) - 1]["ansible.builtin.file"]
    assert parent["path"] == "{{ audit_chain_key_file | dirname }}" and parent["mode"] == "0700"


#: Where `audit_chain_key` (the value, not _apart/_file) may be named: minted, persisted, declared, written.
VALUE_NAME_ALLOWED = {"main.yml", "templates/secrets.yml.j2", "default.credentials.yml"}


def test_the_value_is_named_only_where_it_is_minted_persisted_and_written():
    word = re.compile(r"\baudit_chain_key\b")
    roots = ["roles", "templates", "tasks", "files/anatomy/plugins", "files/anatomy/agents", "config.d", "apps"]
    files = [p for r in roots for p in (REPO / r).rglob("*") if p.is_file() and p.suffix in {".j2", ".yml", ".yaml"}]
    files += [REPO / f for f in ("main.yml", "default.credentials.yml")] + ni.default_layers()
    named = {str(p.relative_to(REPO)) for p in files if word.search(p.read_text(encoding="utf-8", errors="replace"))}
    assert named == VALUE_NAME_ALLOWED, f"the chain key value is named in {sorted(named)}"

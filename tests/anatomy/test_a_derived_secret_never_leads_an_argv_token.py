"""A derived secret never stands alone as an argv token, where a '-' makes it a flag.

MEASURED 2026-12-05 (All-on 47536382397): influxdb restarted for ever with
'unknown command "nos" for "setup"'. nos_secret_derive._b64u is URL-safe base64,
so 1 derived value in 64 starts with '-', and a CLI reads `--password -abc` or a
positional `-abc` as a flag (argparse in setup-monitors.py, measured red; a click 8.4
mimic of `bench set-admin-password`, red). Row derived-secret-leading-dash.

Rendered with a fixture: every `{{ }}` whose head is a derived secret (a
nos_derived_secrets leaf, or a variable that resolves to one) becomes FIXTURE,
which leads with '-'. A FIXTURE that begins a token (after whitespace, a list
item, a flow-list comma) fails unless a bare `--` precedes it. `--opt=value`,
attached `-p<pw>`, URLs, env/YAML values, headers and SQL strings never begin
a token. Reviewed exceptions are named below with their reason; a stale one fails.

NOT SEEN by the scan: image entrypoints (nextcloud's `occ maintenance:install
--admin-pass "$X"`, influx's `--password "$X"`), `item.*` loop hops, and Python
that builds an argv; seed.py's bootstrap is pinned by the last test instead.
"""
from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import nos_identity as ni  # noqa: E402
FIXTURE = "-FAKE_derived_secret"
ROOTS = ["main.yml", "tasks", "roles", "templates", "apps", "files", "upgrades", "tools", "modules", "state"]
SUFFIXES = {".yml", ".yaml", ".j2", ".sh"}

# Not a flag by how the consumer reads it (source read, not run here).
SAFE = {
    ("roles/pazny.redis/templates/compose.yml.j2", "--requirepass " + FIXTURE):
        "redis server.c: the token after an option name is its argument (handled_last_config_arg)",
    ("roles/pazny.redis/templates/compose.yml.j2", '"-a", "' + FIXTURE):
        "redis-cli.c: -a takes argv[++i] unconditionally",
    ("roles/pazny.uptime_kuma/tasks/monitors.yml", '- "x" | - "' + FIXTURE):
        "reset-password.py reads sys.argv[1:5] positionally, no option parser",
    ("roles/pazny.superset/templates/superset_config.py.j2", '"' + FIXTURE):
        "a Python string literal in the config, not an argv",
    ("tasks/stacks/authentik_service_post.yml", "_gitea_oauth_fp: >- | " + FIXTURE):
        "set_fact of a sha256 fingerprint, not an argv",
    ("roles/pazny.postgresql/tasks/post.yml", "loop: >- | " + FIXTURE):
        "loop of user/pass rows, each read as '{{ item.pass }}' inside a SQL literal",
}
# Consumers that offer no `=` form, no `--`, no env or stdin: reported, not fixed.
UNGUARDABLE = {
    ("tasks/system-services.yml", '-vncpw "' + FIXTURE):
        "ARD kickstart -vncpw: a separate token, no '=' form, closed-source parser (unverified)",
    ("roles/pazny.homeassistant/tasks/post.yml", FIXTURE + " 2>&1"):
        "hass --script auth change_password: positional through argparse REMAINDER; '--' does not pass (measured)",
}


def _derived_names() -> set[str]:
    defs: dict[str, str] = {}
    one = re.compile(r'^([a-z][a-z0-9_]*):\s*"(\{\{.*\}\})"', re.M)
    layers = [REPO / "default.credentials.yml", *ni.default_layers(), *sorted(REPO.glob("roles/*/defaults/main.yml"))]
    for f in layers:
        for name, value in one.findall(f.read_text(encoding="utf-8")):
            defs.setdefault(name, value)
    names: set[str] = set()
    while True:
        new = {n for n, v in defs.items() if n not in names and (
            "nos_derived_secrets" in v or any(re.search(rf"\b{m}\b", v) for m in names))}
        if not new:
            return names
        names |= new


def _render(text: str, lead: re.Pattern) -> str:
    def sub(m: re.Match) -> str:
        expr = m.group()
        head = expr[2:].lstrip(" (\n")
        hit = lead.match(head) or "default(nos_derived_secrets." in expr
        return (FIXTURE if hit else "x") + "\n" * expr.count("\n")
    return re.sub(r"\{\{.*?\}\}", sub, text, flags=re.S)


def _hits():
    names = _derived_names()
    assert "mariadb_root_password" in names and "mcpo_api_key" in names, "derived-name closure is empty"
    lead = re.compile(r"(nos_derived_secrets\.\w+|" + "|".join(sorted(names)) + r")\b")
    for root in ROOTS:
        p = REPO / root
        for f in [p] if p.is_file() else sorted(p.rglob("*")):
            if not f.is_file() or f.suffix not in SUFFIXES or re.search(r"/(tests|node_modules|\.svelte-kit)/", str(f)):
                continue
            rel = str(f.relative_to(REPO))
            lines = _render(f.read_text(encoding="utf-8", errors="replace"), lead).splitlines()
            for n, line in enumerate(lines, 1):
                if line.lstrip().startswith(("#", "//", "{#")):
                    continue
                for m in re.finditer(re.escape(FIXTURE), line):
                    before = line[:m.start()]
                    b = before[:-1] if before.endswith(("'", '"')) else before
                    if b and not b[-1].isspace() and b[-1] not in "[,":
                        continue  # glued: --opt=, -p, a URL, a quote-joined word
                    prev = b.rstrip()
                    if prev.endswith((":", "=")) or re.search(r"(\bBearer|\bBasic|\bToken|\bPASSWORD|\s--)$", prev):
                        continue  # YAML/JSON/HCL value, auth header, SQL literal, after a bare --
                    yield rel, n, lines[n - 2].strip() + " | " + line.strip()


def _exempt(rel: str, line: str, table: dict) -> tuple | None:
    return next((k for k in table if k[0] == rel and k[1] in line), None)


def test_no_derived_secret_begins_an_argv_token():
    bad = [f"{rel}:{n}: {line[-140:]}" for rel, n, line in _hits()
           if not _exempt(rel, line, SAFE) and not _exempt(rel, line, UNGUARDABLE)]
    assert not bad, (
        "A derived secret begins an argv token; a value leading with '-' becomes a flag. "
        "Use --opt=value, a bare `--` before a positional, env or stdin:\n  " + "\n  ".join(bad))


def test_every_exception_still_names_a_live_site():
    seen = {k for rel, _, line in _hits() for k in [_exempt(rel, line, SAFE), _exempt(rel, line, UNGUARDABLE)] if k}
    stale = sorted((set(SAFE) | set(UNGUARDABLE)) - seen)
    assert not stale, f"exception no longer matches any site, remove it: {stale}"


def test_infisical_bootstrap_glues_the_password_to_its_flag(monkeypatch):
    spec = importlib.util.spec_from_file_location("seed", REPO / "roles/pazny.infisical/files/seed.py")
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    seen = []
    monkeypatch.setattr(seed.subprocess, "run", lambda cmd, **_: seen.append(cmd) or
                        subprocess.CompletedProcess(cmd, 1, "", "stub"))
    seed._run_bootstrap("x.local", "a@x.local", FIXTURE, "nos")
    assert seen and not [t for t in seen[0] if t.startswith(FIXTURE)], seen

#!/usr/bin/env python3
"""Discover Pulse job catalog from plugin manifests + agent profiles.

Plugin manifests carry Jinja-style placeholders like ``{{ playbook_dir }}``
and ``{{ global_password_prefix }}_pw_*`` in command/env strings. They're
authored as templates, not literals. Pulse stores the rendered command
in ``pulse_jobs.command`` and execs it directly at fire-time — no Jinja
engine inside the daemon. So we expand the placeholders BEFORE POSTing
to Wing; otherwise Pulse forks ``bash {{ playbook_dir }}/...`` which
exits 127 ("command not found"). Surfaced live 2026-05-07 when the
conductor self-test job auto-fired with rc=127.

This script lives as a standalone file (rather than inline-Python in a
shell heredoc inside post.yml) because Ansible Jinja-templates the
ENTIRE shell body before bash sees it — embedding Jinja tokens in a
heredoc breaks the Ansible argument splitter (failure class observed
2026-05-07 12:25 in ansible-playbook output: "failed at splitting
arguments, either an unbalanced jinja2 block or quotes"). Keeping the
substitutions table in plain Python with values pulled from env vars
sidesteps that whole interaction.

Inputs (env):
    NOS_PLAYBOOK_DIR             — repo root (substitutes {{ playbook_dir }})
    NOS_AUTHENTIK_DOMAIN         — full Authentik FQDN
    NOS_TENANT_DOMAIN            — operator's TLD
    NOS_WING_DOMAIN              — Wing FQDN (substitutes {{ wing_domain }})
    NOS_GLOBAL_PASSWORD_PREFIX   — secret prefix
    NOS_WING_API_TOKEN           — Wing bearer for ansible-provisioned identity
    NOS_CONDUCTOR_WING_API_TOKEN — Wing bearer for nos-conductor identity
    NOS_BONE_SECRET              — HMAC secret (= WING_EVENTS_HMAC_SECRET)

Output (stdout):
    JSON list of {source, plugin_name, job} entries — directly consumable
    by the next post.yml task that POSTs each to /api/v1/pulse_jobs.
"""

from __future__ import annotations

import glob
import json
import os
import sys

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "tools"))
import nos_identity  # noqa: E402


_LOOP_GEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "tools", "loop-graph-gen.py")


def _loop_validator():
    """tools/loop-graph-gen.py::validate_manifest — the face draws and Pulse
    schedules the same manifest, so both refuse it by the same rules. If it
    cannot load, every loop is refused (fail closed); plugin jobs still discover."""
    import importlib.util
    try:
        spec = importlib.util.spec_from_file_location("loop_graph_gen", _LOOP_GEN)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.validate_manifest
    except Exception as exc:  # noqa: BLE001 — any load failure, same answer
        why = [f"loop validator unavailable: {exc!r}"]
        return lambda *_a, **_k: why


def _env(name: str, default: str = "") -> str:
    """Return an env var, falling back to default. Empty-string default
    keeps the substitution map total — missing env doesn't crash the
    discovery, it just leaves the original token in place (and the next
    role task will surface the failure with a clearer message)."""
    return os.environ.get(name, default)


def _build_substitutions() -> dict[str, str]:
    """Build the placeholder→value map from env vars set by Ansible.

    Keys are the LITERAL strings (with the Jinja braces) that appear in
    plugin.yml content — e.g. ``{{ playbook_dir }}`` is the literal
    11-character key. Python's ``str.replace`` does no Jinja parsing;
    these are just dumb substring substitutions.

    THE SECRET-SHAPED ENTRIES EMIT A REFERENCE, NOT A VALUE (2026-08-11).
    `"{{ wing_api_token }}": "secret:wing_api_token"` puts a POINTER into
    `pulse_jobs.env_json`; `pulse/daemon.py::_resolve_secrets` reads the real
    value from ~/.nos/secrets.yml (0600) at exec time and fails the job if the
    name is not there. Before this, 19 of 29 job rows held a derived secret in
    the clear in wing.db — a file the /audit timeline, the events API and the
    nightly backup all reach, and one row of which also reveals the prefix that
    yields the rest by construction.

    `{{ global_password_prefix }}` deliberately stays a VALUE: a reference
    would render any concatenated site as `secret:global_password_prefix_pw_…`
    — a name that does not exist, failing the job at exec time instead of at
    render. The agent client secrets used to be exactly such concatenations,
    bridged here by ten whole-literal entries; since 2026-08-25 the manifests
    carry `secret:agent_<name>_client_secret` directly (ONE spelling, pinned
    by test_agent_secret_single_spelling.py) and the bridge entries are gone.
    A stale/out-of-tree manifest that still concatenates is REFUSED by the
    post-expansion guard in `main()` rather than rendered into wing.db.
    """
    return {
        "{{ playbook_dir }}":             _env("NOS_PLAYBOOK_DIR"),
        "{{ authentik_domain }}":         _env("NOS_AUTHENTIK_DOMAIN"),
        "{{ tenant_domain }}":            _env("NOS_TENANT_DOMAIN"),
        "{{ wing_domain }}":              _env("NOS_WING_DOMAIN"),  # operator-tasks ntfy Click host
        "{{ global_password_prefix }}":   _env("NOS_GLOBAL_PASSWORD_PREFIX"),
        # Pulse is a literal str.replace, not Ansible. A facts token in a
        # manifest (conductor vulnerability-scan) must be named here or it
        # ships as braces into pulse_jobs. NOS_HOME is the operator home at
        # converge (wing post.yml); empty is still a render (the brace gate),
        # not a leftover. A bare HOME inherit from the catalog process is how
        # the join gate went red: it reads NOS_* exports, not the process env.
        "{{ ansible_facts['env']['HOME'] }}": _env("NOS_HOME"),
        "{{ wing_api_token }}":           "secret:wing_api_token",
        "{{ conductor_wing_api_token }}": "secret:conductor_wing_api_token",
        "{{ surveyor_wing_api_token }}":   "secret:surveyor_wing_api_token",
        "{{ upgrade_architect_wing_api_token }}": "secret:upgrade_architect_wing_api_token",
        "{{ bone_secret }}":              "secret:bone_secret",
        # trunk-sync read these from secrets.yml itself (test_no_pulse_job_reads_the_secret_store).
        "{{ gitea_api_token }}":          "secret:gitea_api_token",
        "{{ gitlab_api_token }}":         "secret:gitlab_api_token",
        # The audit chain's retired-key ring (2026-08-06). Verify-only, and
        # legitimately EMPTY until the first rotation. A REFERENCE since
        # 2026-08-12: this was the one secret-shaped token still substituted as
        # a VALUE — it escaped the 2026-08-11 sweep because it is not
        # `_pw_`-shaped — so the live `audit-chain-verify` row carried the
        # retired chain key as a 64-hex literal in env_json. That key is the
        # LEAKED one (the reason it was rotated out); anything that could read
        # wing.db could still VERIFY — and therefore forge — chain segments
        # from its era. The store declares `bone_secret_retired` even when
        # empty (templates/secrets.yml.j2), and the daemon resolves
        # declared-and-empty as an answer, so the reference is blank-safe.
        "{{ bone_secret_retired }}":      "secret:bone_secret_retired",
        # The audit chain key's PATH (A2), never a `secret:` reference: the daemon would resolve that
        # into the job env, and env_json would carry the key. "" while audit_chain_key_apart is off.
        "{{ audit_chain_key_file }}":     _env("NOS_AUDIT_CHAIN_KEY_FILE"),
        # Bone's port, so a manifest need not hardcode 8099 (the gitleaks
        # notification hardcoded 9000 — Wing's — and 401ed nightly).
        "{{ bone_port }}":                _env("NOS_BONE_PORT"),
        # alert-relay-base (2026-08-05) polls Prometheus for firing alerts.
        "{{ prometheus_port }}":          _env("NOS_PROMETHEUS_PORT"),
        # A9.4-fixup (2026-05-17): wing-base dispatch jobs reference
        # {{ wing_home }} in env (WING_DB_PATH) and {{ wing_app_dir }}
        # in args[] (dispatch-notifications.php lives under app/bin/,
        # NOT ~/wing/bin/). Both substitutions populated from Ansible
        # at task time.
        "{{ wing_home }}":                _env("NOS_WING_HOME"),
        "{{ wing_app_dir }}":             _env("NOS_WING_APP_DIR"),
        # A9 mail/ntfy dispatch env (2026-05-26 fix): the catalog can't render
        # the conditional Jinja these used to carry, so wing post.yml now
        # Ansible-renders the resolved values (full var context) + passes them
        # as NOS_* env; wing-base/plugin.yml carries the matching bare tokens.
        "{{ ntfy_url }}":                 _env("NOS_NTFY_URL"),
        # 2026-08-08: the dispatcher used to publish ANONYMOUSLY, which worked
        # only because ntfy's auth was unconfigured (no auth-file, so the
        # declared deny-all was inert and anyone could also SUBSCRIBE).
        "{{ ntfy_publisher_user }}":      _env("NOS_NTFY_PUBLISH_USER"),
        "{{ ntfy_publisher_password }}":  "secret:ntfy_publisher_password",
        "{{ mail_host }}":                _env("NOS_MAIL_HOST"),
        "{{ mail_port }}":                _env("NOS_MAIL_PORT"),
        "{{ mail_tls_mode }}":            _env("NOS_MAIL_TLS_MODE"),
        "{{ mail_username }}":            _env("NOS_MAIL_USERNAME"),
        "{{ mail_password }}":            "secret:mail_password",
        "{{ mail_tls_verify_flag }}":     _env("NOS_MAIL_TLS_VERIFY"),
        "{{ mail_from }}":                _env("NOS_MAIL_FROM"),
        "{{ mail_recipient }}":           _env("NOS_MAIL_RECIPIENT"),
        "{{ mail_digest_floor_val }}":    _env("NOS_MAIL_DIGEST_FLOOR"),
        "{{ mail_digest_cron }}":         _env("NOS_MAIL_DIGEST_CRON"),
        # keap-embed-sync (cortex Phase 6, 2026-07-11): keap-base/plugin.yml
        # carries these bare tokens; wing post.yml Ansible-renders the values.
        "{{ keap_port }}":                _env("NOS_KEAP_PORT"),
        "{{ keap_agent_token_rw }}":      "secret:keap_agent_token_rw",
        "{{ keap_agent_token_ro }}":      "secret:keap_agent_token_ro",
        # The model server's address: loopback on macOS, docker0 on Linux.
        "{{ ollama_url }}":               _env("NOS_OLLAMA_URL"),
        # A declared env token MISSING here is stored as literal braces and
        # 401s silently at run time — curator-sweep shipped that way
        # 2026-07-14 (env is outside the SEC-8 validator, so no 400). Gate:
        # test_wing_deploy_journey, found it 2026-08-01.
        "{{ librarian_wing_api_token }}": "secret:librarian_wing_api_token",
        "{{ gitleaks_wing_api_token }}":  "secret:gitleaks_wing_api_token",
        "{{ keap_agent_token_capture }}": "secret:keap_agent_token_capture",
        "{{ mariadb_root_password }}":    "secret:mariadb_root_password",
        # backup-restore-drill (2026-08-01): the weekly DR round-trip.
        "{{ backup_verify_script_path }}": _env("NOS_BACKUP_VERIFY_SCRIPT"),
        # keap-tables-export: bundles follow a moved staging dir (row pulse-env-backup-staging-dir).
        "{{ backup_staging_dir }}":       _env("NOS_BACKUP_STAGING_DIR"),
        "{{ consolidate_fs_roots }}":     _env("NOS_CONSOLIDATE_FS_ROOTS"),
        "{{ consolidate_db_exclude }}":   _env("NOS_CONSOLIDATE_DB_EXCLUDE"),
        # geo-load (maps & GIS P0): the open-data loader's cache + kraj codes.
        "{{ geo_cache_dir }}":            _env("NOS_GEO_CACHE_DIR"),
        "{{ geo_region_codes }}":         _env("NOS_GEO_REGION_CODES"),
        # atlas-refresh (geolibre-base): "" when install_geolibre is off → no-op.
        "{{ geolibre_data_dir }}":        _env("NOS_GEOLIBRE_DATA_DIR"),
        "{{ nos_atlas_src_dir }}":        _env("NOS_ATLAS_SRC_DIR"),
        "{{ keap_src_dir }}":             _env("NOS_KEAP_SRC_DIR"),
        # S2 corpus-in-parallel (docs/archive/cortex-corpus-parallel.md): the two
        # keap-base feeders FAN OUT to the cortex organ, and cortex-base adds the
        # agreement harness. The URL is Ansible-rendered to "" when the organ is
        # not installed, which is what makes the fan-out degrade to exactly the
        # single-target job it was. The tokens are DISTINCT names holding DISTINCT
        # secrets from KEAP's — one name, two secrets, one host is how a write
        # token reaches the wrong daemon (§2.1).
        "{{ cortex_fanout_url }}":        _env("NOS_CORTEX_FANOUT_URL"),
        "{{ cortex_rw_token }}":          "secret:cortex_rw_token",
        "{{ cortex_ro_token }}":          "secret:cortex_ro_token",
        "{{ cortex_capture_token }}":     "secret:cortex_capture_token",
        # NO minimax entry, and that is a decision with a history rather than
        # an omission. This map used to send `{{ minimax_api_key }}` to a
        # `secret:` reference, and `_minimax_env()` below it injected the
        # ANTHROPIC_* backend override into EVERY pulse-run-agent.sh job when
        # armed — the estate-wide shape ruling 1 (docs/minimax-groundwork.md)
        # forbids, enforced by the very gate meant to keep the feature inert.
        # Backend selection now lives where a run is a first-class object:
        # `model.backend` per agent.yml → state/habitat/llm-backends.yml →
        # App\AgentKit\BindingResolver, which also refuses a routing the
        # agent's own Article-30 record does not declare. The catalog carries
        # NO backend env at all, armed or not; a ceremony on the shell-bridge
        # path therefore ALWAYS runs on the default backend, which is ruling
        # 1's fail-closed default. Putting a per-job selection back into
        # env_json here would be building the binding twice — do not.
    }


def _expand(value, subs: dict[str, str]):
    """Recursively walk dict / list / str and apply substitutions."""
    if isinstance(value, str):
        # Substitute every KNOWN token unconditionally — even when its value is
        # empty (e.g. NTFY_URL="" with install_ntfy off). The old `if replacement`
        # guard left empty-valued known tokens LITERAL, shipping "{{ … }}" into
        # pulse_jobs (the silent-failure class the conductor caught 2026-05-25).
        # Tokens not in `subs` are still untouched (stay literal — surfaced by
        # the bare-token guard test).
        for token, replacement in subs.items():
            value = value.replace(token, replacement)
        return value
    if isinstance(value, dict):
        return {k: _expand(v, subs) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v, subs) for v in value]
    return value


def _scan_sources(playbook_dir: str) -> list[str]:
    return (
        glob.glob(f"{playbook_dir}/files/anatomy/plugins/*/plugin.yml")
        + glob.glob(f"{playbook_dir}/files/anatomy/agents/*/agent.yml")
        # Operational loops (loop-definition-model): the pulse job is GENERATED
        # from the manifest, not hand-written — same file tools/loop-graph-gen.py
        # draws for the face. One source for the loop's picture and its cadence.
        + glob.glob(f"{playbook_dir}/files/anatomy/loops/*.loop.yml")
    )


def _loop_pulse_block(m: dict) -> dict:
    """A loop manifest → the `pulse: jobs:` shape the catalog already speaks.
    A loop is SCHEDULED only if it declares both a `cadence` and a `run`; one
    without (a graph-only loop) contributes no job. `job.name` is the loop id,
    so its pulse id reads `loop:<id>` (plugin_name is forced to `loop` below)."""
    cadence = (m.get("trigger") or {}).get("cadence")
    run = m.get("run")
    if not (cadence and run):
        return {}
    # `run` is argv0 only. Flags belong in `args:` — Wing's command allowlist
    # takes basename of `command` and 400s if flags ride in the same string
    # (`news-scout.py --to-keap` failed a converge 2026-09-13).
    p = m.get("pulse") or {}
    job = {"name": m["id"], "command": run, "args": list(m.get("args") or []),
           "schedule": cadence,
           "category": p.get("category", "knowledge"),
           "max_runtime_s": p.get("max_runtime_s", 600),
           "max_concurrent": 1}
    for opt in ("jitter_min", "findings_exit_codes", "env", "writes"):
        if opt in p:
            job[opt] = p[opt]
    return {"jobs": [job]}


#: The argv0 manifests write for "run a Wing PHP script" — the macOS binary.
_MANIFEST_PHP = "/opt/homebrew/bin/php"


def _platform_php(job: dict) -> dict:
    """Re-point a manifest's PHP job at THIS host's interpreter.

    On Linux Wing's PHP is the FrankenPHP single binary (`frankenphp php-cli
    <script>`); `/opt/homebrew/bin/php` does not exist there, so every Wing
    Pulse job would exit 127 on each tick. NOS_PHP_ARGV (space-separated,
    rendered by pazny.wing) is the host's argv prefix; empty = macOS, left
    as authored.
    """
    argv = _env("NOS_PHP_ARGV").split()
    if not argv or job.get("command") != _MANIFEST_PHP:
        return job
    return {**job, "command": argv[0], "args": argv[1:] + list(job.get("args") or [])}


def main() -> int:
    playbook_dir = _env("NOS_PLAYBOOK_DIR")
    if not playbook_dir:
        print("error: NOS_PLAYBOOK_DIR not set", file=sys.stderr)
        return 2

    subs = _build_substitutions()
    # Post-expansion guard: no env VALUE may carry a prefix-derived credential
    # in the clear. The whole-literal agent-secret bridge is gone (manifests
    # now carry `secret:agent_<name>_client_secret` refs), so a stale or
    # out-of-tree manifest that still concatenates
    # `{{ global_password_prefix }}_pw_…` would — via the bare-prefix VALUE
    # substitution above — render a real credential into pulse_jobs.env_json,
    # which wing.db, the events API and the nightly backup all reach (the
    # 2026-08-11 nineteen-rows-in-the-clear class). Refuse the whole discovery
    # instead: the converge fails loudly at render, naming the site, and no
    # secret is written anywhere.
    prefix = _env("NOS_GLOBAL_PASSWORD_PREFIX")
    derived_marker = f"{prefix}_pw_" if prefix else None

    def _refuse_derived_env(job: dict, source: str) -> None:
        if not derived_marker:
            return
        for key, val in (job.get("env") or {}).items():
            if isinstance(val, str) and derived_marker in val:
                print(
                    f"error: {source} env[{key}] expanded to a prefix-derived "
                    "credential in the clear. Point it at a name instead "
                    "(`secret:<name>` in ~/.nos/secrets.yml). Refusing the "
                    "whole catalog — no secret was written.",
                    file=sys.stderr,
                )
                raise SystemExit(2)

    # NOS_INSTALL_FLAGS (post.yml): a plugin job whose owner is not installed
    # is emitted `installed: false` — post.yml deletes it instead of upserting.
    # Unset (tools, tests): the whole catalog. Agents and loops name an `owner:`
    # flag, a job may add its own; gate: test_every_pulse_job_has_an_owner.py.
    flags = json.loads(_env("NOS_INSTALL_FLAGS") or "null")
    docs: dict[str, dict] = {}
    for path in _scan_sources(playbook_dir):
        try:
            with open(path) as fh:
                docs[path] = yaml.safe_load(fh) or {}
        except Exception:
            continue
    plugins = {d.get("name"): d for p, d in docs.items() if p.endswith("/plugin.yml")}

    catalog: list[dict] = []
    validate_loop = _loop_validator()
    for path, doc in docs.items():
        is_loop = path.endswith(".loop.yml")
        refused = validate_loop(path, doc, root=playbook_dir) if is_loop else []
        if refused:
            # A loop the graph refuses must not tick either: its job is emitted `installed: false`
            # with the reasons, so post.yml DELETEs a job an earlier converge registered (review
            # 2026-10-22, defect 4: dropping it kept the registered job firing) and says why.
            for why in refused:
                print(f"refused loop {path.split('/anatomy/')[-1]}: {why}", file=sys.stderr)
            if isinstance(doc.get("id"), str):
                catalog.append({"source": path.split("/anatomy/")[-1], "plugin_name": "loop",
                                "job": {"name": doc["id"]}, "installed": False, "refused": refused})
            continue
        block = _loop_pulse_block(doc) if is_loop else (doc.get("pulse") or {})
        plugin_name = "loop" if is_loop else (
            doc.get("name") or doc.get("agent_id")
            or path.split("/")[-1].replace(".yml", ""))
        for job in block.get("jobs") or []:
            expanded = _expand(job, subs)
            expanded = _platform_php(expanded)
            _refuse_derived_env(expanded, path.split("/anatomy/")[-1])
            catalog.append({
                "source": path.split("/anatomy/")[-1],
                "plugin_name": plugin_name,
                "job": expanded,
                "installed": flags is None or (
                    (nos_identity.plugin_installed(plugin_name, plugins, flags)
                     if path.endswith("/plugin.yml") else nos_identity._on(flags.get(doc.get("owner"))))
                    and (not job.get("owner") or nos_identity._on(flags.get(job["owner"])))),
            })

    print(json.dumps(catalog))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/python
# -*- coding: utf-8 -*-
"""Ansible module wrapper around files/anatomy/module_utils/load_plugins.py.

NB on shebang: `#!/usr/bin/python` is the canonical Ansible Ansiballz
placeholder — Ansible rewrites it on assembly to the host's resolved
`ansible_python_interpreter`. Using `#!/usr/bin/env python3` here
breaks Ansiballz detection on Ansible 2.20 + Python 3.14 and the
loader gets executed as a "binary script" with the literal shebang,
which fails on hosts where /usr/bin/env's PATH doesn't have python3.

Exposes structured `changed`/`failed` results so the playbook gets proper
PLAY RECAP accounting + clean per-plugin error attribution rather than
parsing shell stdout.

Usage from a task:

    - name: "Plugin loader — pre_render hook"
      nos_plugin_loader:
        hook: pre_render
        plugins_root: "{{ playbook_dir }}/files/anatomy/plugins"
"""

from __future__ import annotations

import os
import pathlib

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils import load_plugins  # type: ignore[attr-defined]

DOCUMENTATION = r"""
---
module: nos_plugin_loader
short_description: Run a plugin-loader lifecycle hook over files/anatomy/plugins/.
description:
  - Discovers plugin manifests, runs schema validation, builds the
    plugin DAG, executes aggregators, and runs the named lifecycle hook.
  - Empty plugin set is a clean no-op (the common case during A6 PoC
    bootstrap before any real plugins land).
  - See `files/anatomy/docs/plugin-loader-spec.md` for the full contract.
options:
  hook:
    description: Lifecycle hook to execute.
    required: true
    type: str
    choices: ['pre_render', 'pre_compose', 'post_compose', 'post_blank']
  plugins_root:
    description: Directory to scan for `<name>/plugin.yml`.
    required: false
    type: path
    default: "{{ playbook_dir }}/files/anatomy/plugins"
  agent_profiles_root:
    description: Optional directory of agent profile YAMLs (for aggregator).
    required: false
    type: path
    default: ""
  apps_root:
    description: |
      Optional directory of Tier-2 app manifests (apps/<name>.yml). When
      provided, the aggregator's `from: app_manifest` source harvests
      `authentik:` (and other declared) blocks from each app — closes the
      Tier-1/Tier-2 SSO blueprint gap (X.3, 2026-05-08).
    required: false
    type: path
    default: ""
  template_vars:
    description: |
      Jinja2 rendering context for action params (target paths, URLs) and
      plugin templates (provisioning/Caddyfile/compose-extension). Pass
      `template_vars: "{{ vars }}"` from the playbook task to surface the
      operator's full var scope. Defaults to {} (loader still works for
      action params with no `{{ ... }}` references).
    required: false
    type: dict
    default: {}
"""

RETURN = r"""
plugins_loaded:
  description: Names of all plugins discovered + validated.
  type: list
  returned: always
plugins_skipped:
  description: Names of plugins skipped (requirement not met).
  type: list
  returned: always
hook_results:
  description: Per-plugin hook outcome (status + note).
  type: list
  returned: always
"""


def main() -> None:
    module = AnsibleModule(
        argument_spec={
            "hook": {"type": "str", "required": True,
                     "choices": ["pre_render", "pre_compose",
                                 "post_compose", "post_blank"]},
            "plugins_root": {"type": "path", "required": False, "default": ""},
            "agent_profiles_root": {"type": "path", "required": False,
                                    "default": ""},
            "apps_root": {"type": "path", "required": False, "default": ""},
            # the microbiome snapshot (tasks/microbiome.yml): a second apps root
            "extra_apps_root": {"type": "path", "required": False, "default": ""},
            "template_vars": {"type": "dict", "required": False, "default": {}},
            "stack_filter": {"type": "list", "elements": "str", "required": False,
                             "default": None},
        },
        supports_check_mode=True,
    )
    hook = module.params["hook"]
    plugins_root = pathlib.Path(module.params["plugins_root"]
                                or os.path.join(os.getcwd(),
                                                "files/anatomy/plugins"))
    agent_root = module.params["agent_profiles_root"]
    plugins = load_plugins.discover(plugins_root)
    # Optional agent profile harvest
    agent_profiles: list[dict] = []
    if agent_root and pathlib.Path(agent_root).is_dir():
        import yaml
        for ap_dir in sorted(pathlib.Path(agent_root).iterdir()):
            # agent.yml, not profile.yml: nothing has ever been named
            # profile.yml, so this harvest ran empty and every agent's
            # notification block missed notification-routing.json.
            ap_yml = ap_dir / "agent.yml"
            if ap_yml.is_file():
                with open(ap_yml) as fh:
                    agent_profiles.append(yaml.safe_load(fh) or {})
    # X.3 (2026-05-08): optional Tier-2 app-manifest harvest. Each
    # apps/<name>.yml is a Tier-2 app spec; if a manifest declares an
    # `authentik:` block, it lands in the authentik-base aggregator's
    # `inputs.clients` alongside Tier-1 plugin blocks. Skip files whose
    # name starts with `_` (e.g. _template.yml) or contains `.draft`.
    app_manifests: list[dict] = []
    roots = [r for r in (module.params.get("apps_root"), module.params.get("extra_apps_root"))
             if r and pathlib.Path(r).is_dir()]
    if roots:
        import yaml
    for root in roots:
        for app_yml in sorted(pathlib.Path(root).iterdir()):
            name = app_yml.name
            if not name.endswith(".yml") and not name.endswith(".yaml"):
                continue
            if name.startswith("_") or ".draft" in name:
                continue
            try:
                with open(app_yml) as fh:
                    parsed = yaml.safe_load(fh) or {}
                if isinstance(parsed, dict):
                    app_manifests.append(parsed)
            except Exception:                                  # noqa: BLE001
                # Tolerant load — a single malformed app file shouldn't
                # break the entire blueprint render path. Apps_runner
                # has its own strict parser (nos_app_parser) that
                # surfaces parse errors with full diagnostics; here we
                # just skip and let that path be the source of truth.
                continue
    # D1.2 (2026-05-05): pass template_vars so aggregator can pre-render
    # Jinja in harvested blocks AND skip peers whose feature_flag is
    # disabled — the authentik-base aggregator relies on this to mirror
    # the legacy authentik_oidc_apps `enabled: install_X` filtering.
    try:
        load_plugins.run_aggregators(
            plugins,
            agent_profiles=agent_profiles,
            app_manifests=app_manifests,
            template_vars=module.params.get("template_vars") or {})
    except load_plugins.ValidationError as e:
        module.fail_json(msg=f"validation: {e}")
        return
    if module.check_mode:
        module.exit_json(
            changed=False,
            plugins_loaded=[p.name for p in plugins],
            plugins_skipped=[],
            hook_results=[],
            msg=f"check mode: would run hook {hook!r} over {len(plugins)} plugin(s)",
        )
        return
    try:
        results = load_plugins.run_hook(
            hook, plugins,
            template_vars=module.params.get("template_vars") or {},
            stack_filter=module.params.get("stack_filter") or None)
    except load_plugins.ValidationError as e:
        module.fail_json(msg=f"validation: {e}")
        return
    except Exception as e:                                # noqa: BLE001
        module.fail_json(msg=f"hook {hook!r} aborted: {e}")
        return
    changed = any(r["status"] == "ok" and load_plugins.note_changed(r["note"])
                  for r in results)
    failed = [r for r in results if r["status"] == "failed"]
    if failed:
        module.fail_json(
            msg=f"{len(failed)} plugin(s) failed in hook {hook!r}",
            hook_results=results,
            plugins_loaded=[p.name for p in plugins],
            plugins_skipped=[],
        )
        return
    # A degraded plugin used to vanish into hook_results: gitea-base's
    # compose extension did not render from 2026-06-09 to 2026-09-30 (a Jinja
    # tag inside a YAML comment) and every converge was green. Say it.
    for r in results:
        if r["status"] == "degraded":
            module.warn(f"plugin {r['plugin']} DEGRADED in hook {hook!r}: {r['note']}")
    module.exit_json(
        changed=changed,
        plugins_loaded=[p.name for p in plugins],
        plugins_skipped=[p.name for p in plugins if p.status == "skipped"],
        hook_results=results,
        msg=f"hook {hook!r}: {len(plugins)} plugin(s), {sum(1 for r in results if r['status'] == 'ok')} ok",
    )


if __name__ == "__main__":
    main()

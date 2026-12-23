"""Anatomy gate — a microbiome member with personal data names its erasure and export.

A member's manifest lives in its own repo (nos/<name>.yml), outside the public GDPR maps
that test_gdpr_erasure_map.py and test_gdpr_export_map.py pin. So the resolver itself
refuses a member whose gdpr.data_categories is not empty unless its gdpr: block carries
erasure and export, each {method: manual, note: <non-empty>} (operator ruling 2026-12-16).
"""

from __future__ import annotations

import os
import pathlib
import subprocess

import yaml

from module_utils import nos_microbiome  # type: ignore  # noqa: E402  (conftest path)

REPO = pathlib.Path(__file__).resolve().parents[2]
_STEPS = {"erasure": {"method": "manual", "note": "Delete the person's folder."},
          "export": {"method": "manual", "note": "Copy the person's folder."}}


def _git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                   check=True, capture_output=True, env=env)


def _violations(repo, tag, gdpr_extra, drop=()):
    doc = yaml.safe_load((REPO / "apps/_template.yml").read_text())
    doc["meta"]["name"] = "demo"
    doc["gdpr"].update(gdpr_extra)
    for k in drop:
        doc["gdpr"].pop(k, None)
    (repo / "nos").mkdir(exist_ok=True)
    (repo / "nos/demo.yml").write_text(yaml.safe_dump(doc, sort_keys=False))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", tag)
    _git(repo, "tag", tag)
    _, violations = nos_microbiome.load([{"name": "demo", "repo": str(repo), "ref": tag}])
    return violations


def test_a_member_with_personal_data_names_its_erasure_and_export(tmp_path):
    _git(tmp_path, "init", "-q")
    assert _violations(tmp_path, "v1", _STEPS) == []
    missing = _violations(tmp_path, "v2", {}, drop=("erasure", "export"))
    assert any("gdpr.erasure" in v for v in missing) and any("gdpr.export" in v for v in missing), missing
    exec_ = _violations(tmp_path, "v3", {**_STEPS, "erasure": {"method": "container_exec", "note": "x"}})
    assert any("gdpr.erasure" in v for v in exec_), exec_
    blank = _violations(tmp_path, "v4", {**_STEPS, "export": {"method": "manual", "note": " "}})
    assert any("gdpr.export" in v for v in blank), blank
    # no personal data, nothing to erase or export
    assert _violations(tmp_path, "v5", {"data_categories": []}, drop=("erasure", "export")) == []


def test_a_members_tier_change_moves_the_authentik_digest():
    """2026-12-19: visager tier 3 -> 2 ran under `--tags apps`; blueprint 20 kept the old binding.
    core-up stamps this digest only when the loader renders, and refuses when they differ."""
    doc = yaml.safe_load((REPO / "apps/_template.yml").read_text())
    doc["authentik"] = {"mode": "forward_auth", "tier": 3}
    digest = lambda d: nos_microbiome.authentik_digest([{"name": "demo", "manifest": d}])  # noqa: E731
    base = digest(doc)
    assert base and nos_microbiome.authentik_digest([]) == ""
    assert digest({**doc, "authentik": {"mode": "forward_auth", "tier": 2}}) != base
    no_tier = {**doc, "authentik": {"mode": "forward_auth"}}
    assert digest({**no_tier, "nginx": {"rbac_tier": 2}}) != digest({**no_tier, "nginx": {"rbac_tier": 3}})
    assert digest({**doc, "meta": {**doc["meta"], "version": "9.9.9"}, "compose": {}}) == base


def test_the_stale_binding_refusal_knows_every_part_that_deploys_members():
    """The refusal fires only in runs that deploy members; a part main.yml retags would slip past it."""
    def imports(node):
        if isinstance(node, dict):
            src = node.get("import_tasks") or node.get("ansible.builtin.import_tasks")
            if isinstance(src, str):
                yield src, node.get("tags")
            for v in node.values():
                yield from imports(v)
        elif isinstance(node, list):
            for v in node:
                yield from imports(v)
    tags = dict(imports(yaml.safe_load((REPO / "main.yml").read_text(encoding="utf-8"))))
    core = yaml.safe_load((REPO / "tasks/stacks/core-up.yml").read_text(encoding="utf-8"))
    parts = next(t["vars"]["_mb_deploy_parts"] for t in core if "_mb_deploy_parts" in (t.get("vars") or {}))
    assert parts == {"apps-up": tags["tasks/stacks/apps-up.yml"], "tofu-authentik": tags["tasks/tofu-authentik.yml"]}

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

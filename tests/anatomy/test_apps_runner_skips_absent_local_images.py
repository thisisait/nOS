"""A local-built app whose image is absent is skipped by name; a registry image still refuses,
and so does a local app that already has a container here (--remove-orphans would delete it).

THE SYMPTOM (2026-12-10, All-on CI). The install stopped at "Refuse run when any image
is unreachable": chronos-timeline, kin and rodina-web are built on the operator's host,
and a CI runner never has them. Operator ruling 2026-12-10: a manifest says
`meta.image_source: local`; absent there = skip that app by name, warn, deploy nothing
of it; a registry image that does not resolve still refuses (the slug-rename trap).

THE CHECK. Runs roles/pazny.apps_runner/tasks/main.yml through real Ansible in a
throwaway play. docker_bin is a stub that answers `image inspect` / `manifest inspect`
from two lists, so no Docker is touched. CEILING: a real All-on run.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(not shutil.which("ansible-playbook"), reason="runs through real Ansible")

DOCKER_STUB = """#!/bin/sh
case "$1 $2" in
  "image inspect") grep -qxF "$3" "{d}/local.txt" ;;
  "manifest inspect") grep -qxF "$3" "{d}/registry.txt" ;;
  "ps -a") [ -e "{d}/ps-fails" ] && exit 1; cat "{d}/existing.txt" 2>/dev/null ;;
  *) exit 0 ;;
esac
"""

PLAY = """- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    ansible_python_interpreter: "{py}"
    apps_dir: "{d}/apps"
    stacks_dir: "{d}/stacks"
    docker_bin: "{d}/docker"
  tasks:
    - ansible.builtin.include_role:
        name: pazny.apps_runner
    - ansible.builtin.copy:
        dest: "{d}/result.json"
        content: "{{{{ {{'ids': _apps_render.ids, 'skip': apps_skip | default([])}} | to_json }}}}"
"""


def _manifest(name: str, images: list[str], local: bool) -> dict:
    meta = {"name": name, "version": "1.0.0", "summary": "gate fixture", "ports": [8080]}
    if local:
        meta["image_source"] = "local"
    svcs = {(name if i == 0 else f"{name}-{i}"): {"image": img, "expose": ["8080"], "mem_limit": "64m", "cpus": 0.25}
            for i, img in enumerate(images)}
    return {
        "meta": meta,
        "gdpr": {"purpose": "A gate fixture, never deployed.", "legal_basis": "contract",
                 "data_categories": ["email"], "data_subjects": ["operators"], "retention_days": 30,
                 "processors": [], "transfers_outside_eu": False},
        "compose": {"services": svcs},
        "nginx": {"auth": "proxy"},
    }


def _run(tmp: Path, manifests: dict[str, tuple[list[str], bool]], local: list[str], registry: list[str],
         existing: list[str] = (), ps_fails: bool = False):
    (tmp / "apps").mkdir()
    if ps_fails:
        (tmp / "ps-fails").write_text("")
    (tmp / "existing.txt").write_text("".join(i + "\n" for i in existing))
    for name, (images, is_local) in manifests.items():
        (tmp / "apps" / f"{name}.yml").write_text(yaml.safe_dump(_manifest(name, images, is_local)))
    (tmp / "local.txt").write_text("".join(i + "\n" for i in local))
    (tmp / "registry.txt").write_text("".join(i + "\n" for i in registry))
    stub = tmp / "docker"
    stub.write_text(DOCKER_STUB.format(d=tmp))
    stub.chmod(0o755)
    (tmp / "play.yml").write_text(PLAY.format(py=sys.executable, d=tmp))
    (tmp / "ansible.cfg").write_text(
        "[defaults]\n"
        f"roles_path = {REPO / 'roles'}\n"
        f"library = {REPO / 'files/anatomy/library'}\n"
        f"module_utils = {REPO / 'files/anatomy/module_utils'}\n")
    out = subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml"], cwd=tmp, capture_output=True,
                         text=True, timeout=300,
                         env={**os.environ, "ANSIBLE_CONFIG": str(tmp / "ansible.cfg"),
                              "ANSIBLE_LOCALHOST_WARNING": "False"})
    override = tmp / "stacks/apps/overrides/auto.yml"
    return out, (yaml.safe_load(override.read_text()) if override.exists() else None)


def test_an_absent_local_image_skips_its_app_by_name(tmp_path):
    out, override = _run(tmp_path, {"homebuilt": (["homebuilt-web:0.1.0", "homebuilt-api:0.1.0"], True),
                                    "pulled": (["nginx:1.27.3-alpine"], False)},
                         local=[], registry=["nginx:1.27.3-alpine"])
    assert out.returncode == 0, out.stdout[-2500:] + out.stderr[-800:]
    assert "skipped homebuilt (not deployed this run)" in " ".join(out.stdout.split()), out.stdout[-2500:]
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["ids"] == ["pulled"] and "homebuilt" in result["skip"], result
    assert set(override["services"]) == {"pulled"}, "a skipped app must not reach the compose override"


def test_an_unresolved_registry_image_still_refuses(tmp_path):
    out, override = _run(tmp_path, {"homebuilt": (["homebuilt-web:0.1.0"], True),
                                    "pulled": (["ghcr.io/typo/nginx:1.27.3"], False)},
                         local=[], registry=[])
    assert out.returncode != 0, "a registry image that resolves nowhere must refuse the run"
    assert "cannot be resolved" in out.stdout, out.stdout[-2500:]
    assert "ghcr.io/typo/nginx:1.27.3" in out.stdout
    assert override is None, "a refused run must not write the compose override"


def test_a_registry_image_in_an_unmarked_manifest_is_not_skipped(tmp_path):
    out, _ = _run(tmp_path, {"unmarked": (["homebuilt-web:0.1.0"], False)}, local=[], registry=[])
    assert out.returncode != 0 and "cannot be resolved" in out.stdout, out.stdout[-2500:]


def test_a_local_app_with_a_container_here_refuses_never_removed(tmp_path):
    # up --remove-orphans would delete a skipped app's container: one that exists refuses instead.
    out, override = _run(tmp_path, {"homebuilt": (["homebuilt-web:0.2.0"], True)}, local=[], registry=[],
                         existing=["homebuilt"])
    assert out.returncode != 0 and "cannot be resolved" in out.stdout, out.stdout[-2500:]
    assert override is None, "a refused run must not write the compose override"


def test_an_unanswered_docker_ps_skips_nothing(tmp_path):
    # Cannot tell whether the app runs here: refuse rather than risk --remove-orphans.
    out, override = _run(tmp_path, {"homebuilt": (["homebuilt-web:0.2.0"], True)}, local=[], registry=[],
                         ps_fails=True)
    assert out.returncode != 0 and "cannot be resolved" in out.stdout, out.stdout[-2500:]
    assert override is None

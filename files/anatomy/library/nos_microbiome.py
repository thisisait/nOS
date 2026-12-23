#!/usr/bin/python
# -*- coding: utf-8 -*-
# (c) 2026, This is AIT / nOS project
# GNU GPL v3.0 — distributed with the nOS Ansible playbook.
"""
nos_microbiome — resolve the microbiome (config.yml `microbiome:`) at each member's
ref and snapshot its manifest into <dest>/apps/<name>.yml, the second apps dir every
converge consumer reads. Refuses with every problem at once, before anything renders.

The result carries names, ids, paths, the two GDPR lists and a digest only, never manifest
content: nos_state receives `{{ vars }}` and a manifest carries raw Jinja.
"""

from __future__ import absolute_import, division, print_function

__metaclass__ = type

DOCUMENTATION = r"""
    name: nos_microbiome
    short_description: Snapshot the operator's own apps from their repos at a pinned ref.
    options:
      members:
        description: The config.yml `microbiome` list of {name, repo, ref}.
        type: raw
        default: []
      public_apps_dir:
        description: The public apps/ dir; a member of the same name is refused.
        type: path
        required: true
      dest:
        description: Snapshot root; <dest>/apps and <dest>/members.yml are rewritten.
        type: path
        required: true
"""

import os
import sys

from ansible.module_utils.basic import AnsibleModule  # noqa: E402

try:
    from ansible.module_utils.nos_microbiome import authentik_digest, gdpr_entries, load, materialize  # type: ignore[import]
except Exception:  # pragma: no cover — pytest fallback path
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    from module_utils.nos_microbiome import authentik_digest, gdpr_entries, load, materialize  # type: ignore[no-redef]


def main():
    module = AnsibleModule(
        argument_spec=dict(
            members=dict(type="raw", default=[]),
            public_apps_dir=dict(type="path", required=True),
            dest=dict(type="path", required=True),
        ),
        supports_check_mode=True,
    )
    p = module.params
    loaded, violations = load(p["members"], p["public_apps_dir"])
    if violations:
        module.fail_json(
            msg="microbiome (config.yml): %d problem(s), nothing rendered:\n  - %s"
                % (len(violations), "\n  - ".join(violations)),
            violations=violations)
    materialize(loaded, p["dest"])
    gdpr = gdpr_entries(loaded)
    module.exit_json(
        changed=False,  # a snapshot rewritten every run
        apps_dir=os.path.join(p["dest"], "apps"),
        names=[m["name"] for m in loaded],
        members=[{"name": m["name"], "ref": m["ref"], "sha": m["sha"]} for m in loaded],
        erasure=gdpr["erasure"],
        export=gdpr["export"],
        authentik_digest=authentik_digest(loaded),  # a hash, never the block (see above)
    )


if __name__ == "__main__":
    main()

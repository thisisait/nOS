"""Journey: every runtime of the estate says which ref it runs (row deployed-ref-ship-rule).

The ship rule (tools/e2e-status.py --rows) credits a pass only to a runtime whose ref holds the row's
commit; a runtime that reports nothing makes every row it runs read "not run". After a converge each
one of the fixed roster answers with a `git describe` ref: Bone, Wing and the face on their health
route, thalamus/cortex/pulse/receptor through their stamp. Read-only: tools/nos_deployed.py over HTTP
on loopback and ~/.nos/deployed.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools"))
import nos_deployed  # noqa: E402 — the one reader of the stamps


@pytest.mark.proves("deployed-ref-ship-rule", runs=())   # the reader runs in the clone: the header ref
def test_every_runtime_names_the_ref_it_runs() -> None:
    out = subprocess.run([sys.executable, str(REPO / "tools/nos_deployed.py"), "--json"],
                         capture_output=True, text=True, timeout=60, cwd=REPO)
    assert out.returncode == 0, out.stderr[-300:]
    dep = json.loads(out.stdout)
    silent = {rt: nos_deployed.ref_for(dep, rt) for rt in nos_deployed.ROSTER
              if not nos_deployed.commit_of(nos_deployed.ref_for(dep, rt))}
    assert not silent, ("runtimes that name no clean ref (each needs `nos --tags <rt>`): "
                        + ", ".join(f"{rt}={ref}" for rt, ref in sorted(silent.items())))

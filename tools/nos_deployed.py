#!/usr/bin/env python3
"""Which source ref each runtime of the estate runs, as the runtime (or its deploy) says.

The e2e runner freezes this into every run header; tools/e2e-status.py --rows ships a row only
when each runtime its journey runs carries a ref that contains the row's commit (operator
2026-12-03, row deployed-ref-ship-rule). Bone, Wing and the face serve the ref on their health
route (baked at deploy); thalamus, cortex, pulse and receptor have a stamp their role writes after
it moved the source; anything else falls back to the newest per-tag converge stamp in
~/.nos/state.yml (`converged.<tag>`, or `all`). Never a guess: "unknown".

    tools/nos_deployed.py            # runtime  ref
    tools/nos_deployed.py --json
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import urllib.request

HOME = pathlib.Path.home()
STAMPS = HOME / ".nos" / "deployed"          # <runtime> files, written by each role (pazny.thalamus …)

# runtime (= its converge tag) → the health URL that answers `git_ref` (ports as estate-status ORGANS).
HEALTH = {"bone": "http://127.0.0.1:8099/api/health",
          "wing": "http://127.0.0.1:9000/api/v1/hub/health",
          "face": "{face}/health"}       # FACE_URL, as tools/run-journeys.sh resolved it
STAMPED = ("thalamus", "cortex", "pulse", "receptor")
ROSTER = tuple(HEALTH) + STAMPED          # a journey that declares no `runs` needs every one


def _health(url: str) -> str:
    try:
        # Wing's git_ref rides its hub/health, which probes every service: 2.7-6.3 s measured
        # 2026-12-04 (a 4 s cut read wing=unknown and failed the deployed-ref journey).
        with urllib.request.urlopen(url, timeout=15) as r:
            body = json.loads(r.read() or b"{}")
    except Exception:                                           # noqa: BLE001 — unreachable = unknown
        return "unknown"
    return str(body.get("git_ref") or "unknown") if isinstance(body, dict) else "unknown"


def _stamp(name: str) -> str:
    try:
        return (STAMPS / name).read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


def _converged(state_path: pathlib.Path) -> dict:
    """tag → ref of the newest successful converge that ran it; `all` covers every tag."""
    try:
        import yaml
        st = yaml.safe_load(state_path.read_text(encoding="utf-8")) or {}
    except Exception:                                           # noqa: BLE001
        return {}
    return {t: v for t, v in (st.get("converged") or {}).items() if isinstance(v, dict)}


def deployed(state_path: pathlib.Path | None = None) -> dict:
    face = os.environ.get("FACE_URL", "").rstrip("/") or "http://127.0.0.1:5090"
    out = {rt: _health(url.format(face=face)) for rt, url in HEALTH.items()}
    out.update({rt: _stamp(rt) for rt in STAMPED})
    out["converged"] = _converged(state_path or HOME / ".nos" / "state.yml")
    return out


def commit_of(ref: str | None) -> str | None:
    """The commit a stamp names: `git describe` (…-g<sha>) or a bare sha. Dirty or unknown = None."""
    ref = (ref or "").strip()
    if not ref or ref == "unknown" or ref.endswith("-dirty"):
        return None
    m = re.search(r"-g([0-9a-f]{7,40})$", ref)
    if m:
        return m.group(1)
    return ref if re.fullmatch(r"[0-9a-f]{7,40}", ref) else None


def ref_for(deployed_map: dict, runtime: str) -> str:
    """A runtime's ref in a run header: its own stamp, else the newer of converged[runtime] / [all]."""
    own = deployed_map.get(runtime)
    if isinstance(own, str):
        return own
    conv = deployed_map.get("converged") or {}
    cands = [conv[k] for k in (runtime, "all") if isinstance(conv.get(k), dict)]
    return max(cands, key=lambda v: str(v.get("at", "")))["ref"] if cands else "unknown"


if __name__ == "__main__":
    d = deployed()
    if "--json" in sys.argv:
        print(json.dumps(d, sort_keys=True))
    else:
        for rt, ref in d.items():
            if rt != "converged":
                print(f"{rt:10} {ref}")
        for tag, v in sorted(d["converged"].items()):
            print(f"{'tag ' + tag:10} {v.get('ref')}  ({v.get('at')})")

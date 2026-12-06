#!/usr/bin/env python3
"""Give each invite: true person in nos_extra_identities a one-time Authentik link.

  NOS_INVITES='[{"name": "jana", "email": "j@x", "tier": 2}]' AUTHENTIK_TOKEN=… \\
      tools/nos-invite.py --api http://127.0.0.1:9003/api/v3 --public https://auth.x --dir ~/.nos/invites

Per person: an account exists → no link (a stale link file is removed); a live
invitation with the same flow and fixed_data → its link is kept; otherwise a
single-use, expiring invitation on nos-invite-t<tier> (blueprint 40) is minted.
The link goes ONLY to <dir>/<name>.url (0600). Never printed: the link, the
token, a response body. Exit 1 if any person failed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _call(api: str, token: str, method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(api + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def _when(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def invite(p: dict, call, public: str, folder: Path, ttl_hours: int, now: datetime) -> str:
    name, q = p["name"], urllib.parse.quote
    link_file = folder / f"{name}.url"
    users = call("GET", f"/core/users/?username={q(name)}")["results"]
    if users:
        link_file.unlink(missing_ok=True)   # the single-use invitation is spent
        if users[0].get("last_login"):
            return "ACTIVE — has an account, no link"
        return "HELD — an account that never signed in exists; no link (remove it in Authentik to re-invite)"
    slug = f"nos-invite-t{int(p['tier'])}"
    flows = call("GET", f"/flows/instances/?slug={slug}")["results"]
    if not flows:
        raise LookupError(f"flow {slug} missing (blueprint 40 not applied)")
    flow = flows[0]["pk"]
    want = {"username": name, "email": p["email"].lower(), "name": name}
    label = "nos-invite-" + re.sub(r"[^a-z0-9]+", "-", name)
    pk, verdict = None, "link kept"
    for inv in call("GET", f"/stages/invitation/invitations/?name={q(label)}")["results"]:
        if inv.get("name") != label:   # never delete on the server's filter semantics alone
            continue
        live = inv.get("single_use") and inv.get("flow") == flow and inv.get("fixed_data") == want \
            and inv.get("expires") and _when(inv["expires"]) > now
        if live and pk is None:
            pk = inv["pk"]
        else:
            call("DELETE", f"/stages/invitation/invitations/{inv['pk']}/")
    if pk is None:
        pk = call("POST", "/stages/invitation/invitations/", {
            "name": label, "flow": flow, "single_use": True, "fixed_data": want,
            "expires": (now + timedelta(hours=ttl_hours)).isoformat()})["pk"]
        verdict = "new link"
    link = f"{public}/if/flow/{slug}/?itoken={pk}\n"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    fd = os.open(link_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(link)
    os.chmod(link_file, 0o600)
    return f"INVITED — {verdict} in {link_file}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", required=True)
    ap.add_argument("--public", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--ttl-hours", type=int, default=72)
    a = ap.parse_args(argv)
    token = os.environ.get("AUTHENTIK_TOKEN", "")
    people = json.loads(os.environ.get("NOS_INVITES") or "[]")
    call = lambda m, path, body=None: _call(a.api.rstrip("/"), token, m, path, body)  # noqa: E731
    failed = 0
    for p in people:
        try:
            line = invite(p, call, a.public.rstrip("/"), Path(a.dir).expanduser(), a.ttl_hours,
                          datetime.now(timezone.utc))
        except urllib.error.HTTPError as e:
            line, failed = f"FAIL — Authentik answered HTTP {e.code}", failed + 1
        except LookupError as e:
            line, failed = f"FAIL — {e}", failed + 1
        except Exception as e:  # noqa: BLE001 — the type only; a message may carry a body
            line, failed = f"FAIL — {type(e).__name__}", failed + 1
        print(f"{p.get('name', '?')}: {line}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

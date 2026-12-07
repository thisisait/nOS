#!/usr/bin/env python3
"""Give each invite: true person in nos_extra_identities a one-time Authentik link.

  NOS_INVITES='[{"name": "jana", "email": "j@x", "tier": 2}]' AUTHENTIK_TOKEN=… \\
      tools/nos-invite.py --api http://127.0.0.1:9003/api/v3 --public https://auth.x --dir ~/.nos/invites

Per person (tiers 2-4 only): an account that came in through a link this tool
minted (<dir>/enrolled) and signed in → ACTIVE, no link; any other account →
HELD (exit 1: it may still carry a password nOS derived, ruling 2026-12-07); a
live invitation with the same flow and fixed_data → its link is kept; otherwise
a single-use invitation on nos-invite-t<tier> (blueprint 40) expiring in 72 h.
Then every converge invitation (nos_identity.INVITE_PREFIX) and every
<dir>/*.url not kept for a pending person is revoked. The link goes ONLY to
<dir>/<name>.url (0600). Never printed: the link, the token, a response body.
Exit 0 ok, 1 refused (a 4xx, a missing flow, HELD), 2 transport or 5xx (retried).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nos_identity import INVITE_PREFIX, invite_label  # noqa: E402

TTL_HOURS = 72   # ruling 2026-12-06: fixed, no knob
INVITES = "/stages/invitation/invitations/"
ENROLLED = "enrolled"   # who came in through our link; ~/.nos is backed up and restored with it


class Refused(Exception):
    """A final verdict: retrying cannot change it."""


def _call(api: str, token: str, method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(api + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def _when(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def ours(call) -> list[dict]:
    """Every converge invitation Authentik holds (all pages); raises when unreadable."""
    out, page = [], 1
    while page:
        d = call("GET", f"{INVITES}?page_size=200&page={page}")
        out += [i for i in d["results"] if str(i.get("name", "")).startswith(INVITE_PREFIX)]
        page = (d.get("pagination") or {}).get("next") or 0
    return out


def enrolled(folder: Path) -> set[str]:
    """Names that enrolled through a link this tool minted (ENROLLED, one per line)."""
    f = folder / ENROLLED
    return set(f.read_text().split()) if f.is_file() else set()


def _record(folder: Path, name: str) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(folder / ENROLLED, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(name + "\n")


def invite(p: dict, call, public: str, folder: Path, now: datetime, held: list[dict]) -> tuple[str, str | None]:
    """(verdict, pk of the invitation to keep or None). `held` = ours() rows."""
    name, tier = p["name"], int(p["tier"])
    if tier not in (2, 3, 4):
        raise Refused("tier 1 is never invited by link (ruling 2026-12-06)")
    users = call("GET", f"/core/users/?username={urllib.parse.quote(name)}")["results"]
    if users:
        link = folder / f"{name}.url"
        if name not in enrolled(folder):
            if not link.exists():   # ruling 2026-12-07: an account we never invited is refused
                raise Refused("HELD — this account predates invite: true (it may carry a password nOS "
                              "derived that nobody checks); remove it in Authentik and the next converge invites")
            _record(folder, name)
        link.unlink(missing_ok=True)
        if users[0].get("last_login"):
            return "ACTIVE — has signed in, no link", None
        raise Refused("HELD — an account that never signed in exists; remove it in Authentik "
                      "and the next converge invites")
    slug = f"nos-invite-t{tier}"
    flows = call("GET", f"/flows/instances/?slug={slug}")["results"]
    if not flows:
        raise Refused(f"flow {slug} missing — run `nos --tags authentik` (blueprint 40)")
    flow, label = flows[0]["pk"], invite_label(name)
    want = {"username": name, "email": p["email"].lower(), "name": name}
    pk = next((i["pk"] for i in held if i.get("name") == label and i.get("single_use") and i.get("flow") == flow
               and i.get("fixed_data") == want and i.get("expires") and _when(i["expires"]) > now), None)
    verdict = "link kept"
    if pk is None:
        pk = call("POST", INVITES, {"name": label, "flow": flow, "single_use": True, "fixed_data": want,
                                    "expires": (now + timedelta(hours=TTL_HOURS)).isoformat()})["pk"]
        verdict = "new link"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    link_file = folder / f"{name}.url"
    fd = os.open(link_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"{public}/if/flow/{slug}/?itoken={pk}\n")
    os.chmod(link_file, 0o600)
    return f"INVITED — {verdict} in {link_file}", pk


def _why(e: Exception) -> tuple[str, int]:
    """A printable reason (never a body) and its exit code."""
    if isinstance(e, Refused):
        return str(e), 1
    if isinstance(e, urllib.error.HTTPError):
        return f"Authentik answered HTTP {e.code}", 2 if e.code >= 500 else 1
    if isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return f"Authentik unreachable ({type(e).__name__})", 2
    return type(e).__name__, 1


def run(people: list[dict], call, public: str, folder: Path, now: datetime) -> int:
    try:
        held = ours(call)
    except Exception as e:  # noqa: BLE001 — unreadable: revoke nothing, delete no file
        why, rc = _why(e)
        print(f"invitations: FAIL — {why}; nothing minted or revoked")
        return rc
    keep_pk, keep_names, rc = set(), set(), 0
    for p in people:
        try:
            line, pk = invite(p, call, public, folder, now, held)
            if pk is not None:
                keep_pk.add(pk)
                keep_names.add(p["name"])
        except Exception as e:  # noqa: BLE001 — the type only; a message may carry a body
            why, code = _why(e)
            line, rc = f"FAIL — {why}", max(rc, code)
            if code == 2:   # a transport failure keeps what the person holds; a refusal does not
                keep_names.add(p.get("name", ""))
                keep_pk.update(i["pk"] for i in held if i.get("name") == invite_label(p.get("name", "")))
        print(f"{p.get('name', '?')}: {line}")
    pending = {invite_label(n) for n in keep_names}
    for i in held:
        if i["pk"] in keep_pk:
            continue
        try:
            call("DELETE", f"{INVITES}{i['pk']}/")
            if i["name"] not in pending:
                print(f"{i['name'][len(INVITE_PREFIX):]}: REVOKED — no longer invited")
        except Exception as e:  # noqa: BLE001
            why, code = _why(e)
            print(f"{i['name'][len(INVITE_PREFIX):]}: FAIL — revoke: {why}")
            rc = max(rc, code)
    for f in sorted(folder.glob("*.url")) if folder.is_dir() else []:
        if f.stem not in keep_names:
            f.unlink()
            print(f"{f.stem}: REVOKED — link file removed")
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", required=True)
    ap.add_argument("--public", required=True)
    ap.add_argument("--dir", required=True)
    a = ap.parse_args(argv)
    token = os.environ.get("AUTHENTIK_TOKEN", "")
    people = json.loads(os.environ.get("NOS_INVITES") or "[]")
    call = lambda m, path, body=None: _call(a.api.rstrip("/"), token, m, path, body)  # noqa: E731
    return run(people, call, a.public.rstrip("/"), Path(a.dir).expanduser(), datetime.now(timezone.utc))


if __name__ == "__main__":
    sys.exit(main())

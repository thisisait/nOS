"""Shared KEAP /api access for host-side tools (2026-09-05).

Every host tool that talks to KEAP's human `/api/*` surface on the loopback
publish (127.0.0.1:8091) sends X-Authentik-* identity headers directly — it is
not behind Traefik. Since KEAP's SEC-02 proxy-trust landed (P1: identity headers
are trusted only when `x-keap-proxy-secret` matches `KEAP_PROXY_SHARED_SECRET`,
checked BEFORE any X-Authentik-* is read), those direct calls 401 unless they
ALSO present the secret — the same secret Traefik's keap-proxy@file injects for
browser traffic. A local admin tool is a legitimate trusted caller; it just has
to say so with the shared secret.

This module resolves that secret ONCE (the estate's shared-resolution rule — one
resolver, not a copy in thirteen tools) and hands back the header to merge in.

Source of truth is the running container's env, read the same way
`tools/roadmap-update.py` already reads KEAP_AGENT_TOKEN_RW — NOT ~/.nos/
secrets.yml, whose store persists only a fixed name-list that does not include
this secret. An env override (KEAP_PROXY_SHARED_SECRET) wins when set, for CI /
tests / a shell that already exported it. Unset everywhere ⇒ empty header, which
is exactly today's behavior against a KEAP that does not enforce it.
"""

from __future__ import annotations

import functools
import http.client
import json
import os
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request

KEAP_CONTAINER = "iiab-keap-1"

# ── the identity outpost (dtt-per-user-tables) ──────────────────────────────
# KEAP_IDENTITY_URL=http+unix://%2Frun%2Fnos-dgx%2Fkeap-identity.sock names a
# unix socket in front of KEAP that identifies the CALLER by uid (SO_PEERCRED)
# and injects the X-Authentik-* headers + the proxy secret itself. Behind it
# every human-door call is made AS the Linux user — no secret in user space,
# no forged akadmin — the same identity a browser gets through nginx + PAM.
# Without it (the operator's Mac estate) the tools keep speaking as akadmin
# with the proxy secret, exactly as before.
IDENTITY_URL = os.environ.get("KEAP_IDENTITY_URL", "").strip()


def via_identity() -> bool:
    return IDENTITY_URL.startswith("http+unix://")


def human_base() -> str:
    """Base URL for the human `/api/*` door: the outpost when configured."""
    if via_identity():
        return IDENTITY_URL.rstrip("/")
    return (os.environ.get("KEAP_API_URL") or "http://127.0.0.1:8091").rstrip("/")


def agent_base() -> str:
    """Base URL for the bearer `/agent/v1/*` door (never the outpost)."""
    return (os.environ.get("KEAP_API_URL") or "http://127.0.0.1:8091").rstrip("/")


class _UnixHTTPConnection(http.client.HTTPConnection):
    """http.client over AF_UNIX; the 'host' is the percent-encoded socket path."""

    def connect(self):
        path = urllib.parse.unquote(self.host)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if isinstance(self.timeout, (int, float)):   # else http.client's default sentinel object
            self.sock.settimeout(self.timeout)
        self.sock.connect(path)


class _UnixHTTPHandler(urllib.request.AbstractHTTPHandler):
    def _open(self, req):
        return self.do_open(_UnixHTTPConnection, req)


# urllib dispatches on "<scheme>_open"; the scheme carries a '+', so bind by name.
setattr(_UnixHTTPHandler, "http+unix_open", _UnixHTTPHandler._open)
if via_identity():
    urllib.request.install_opener(urllib.request.build_opener(_UnixHTTPHandler))


@functools.lru_cache(maxsize=1)
def proxy_secret() -> str:
    """The x-keap-proxy-secret value, or "" if the estate isn't enforcing it."""
    env = os.environ.get("KEAP_PROXY_SHARED_SECRET", "").strip()
    if env:
        return env
    try:
        out = subprocess.run(
            ["docker", "exec", KEAP_CONTAINER, "printenv", "KEAP_PROXY_SHARED_SECRET"],
            capture_output=True, text=True, timeout=15,
        ).stdout.strip()
        return out
    except (OSError, subprocess.SubprocessError):
        return ""


def proxy_header() -> dict:
    """`{"x-keap-proxy-secret": ...}` to spread into a request's headers, or {}.

    Empty when no secret is configured, so spreading it is always safe:
        headers = {**MY_HDR, **proxy_header()}
    """
    sec = proxy_secret()
    return {"x-keap-proxy-secret": sec} if sec else {}


def human_headers(username: str = "akadmin",
                  email: str = "admin@pazny.eu",
                  groups: str = "nos-providers,nos-admins",
                  content_type: str = "application/json") -> dict:
    """The full X-Authentik-* admin identity header set + the proxy secret.

    Behind the identity outpost none of that is sent: the outpost decides who
    the caller is from the socket peer and drops any identity header anyway.
    """
    if via_identity():
        return {"Content-Type": content_type}
    return {
        "X-Authentik-Username": username,
        "X-Authentik-Email": email,
        "X-Authentik-Groups": groups,
        "Content-Type": content_type,
        **proxy_header(),
    }


@functools.lru_cache(maxsize=1)
def agent_token_rw() -> str:
    """The RW bearer for the agent door: env first, the running container second."""
    tok = os.environ.get("KEAP_AGENT_TOKEN_RW", "").strip()
    if tok:
        return tok
    try:
        return subprocess.run(
            ["docker", "exec", KEAP_CONTAINER, "printenv", "KEAP_AGENT_TOKEN_RW"],
            capture_output=True, text=True, timeout=15,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def write_row(table: str, values: dict) -> dict:
    """Upsert ONE row keyed by its slug, through whichever door fits the estate.

    - identity outpost configured → the HUMAN door as the caller
      (`POST /api/tables/<t>/rows {id: slug, values}`; KEAP merges into an
      existing row and validates the merged result). The table's owner, tier
      and grants decide — a tier-3 user writing the shared roadmap gets 403,
      which is the point.
    - otherwise → the AGENT door with the RW bearer, the estate's classic path
      (upsert keyed on `slug`, same merge semantics).
    Returns KEAP's JSON; raises RuntimeError with the door's message on failure.
    """
    slug = str(values.get("slug") or values.get("__id") or "").strip()
    if not slug:
        raise RuntimeError("write_row: the row needs a slug (its id)")
    if via_identity():
        body = {"id": slug, "values": {k: v for k, v in values.items() if k != "__id"}}
        url = f"{human_base()}/api/tables/{urllib.parse.quote(table, safe='')}/rows"
        hdr = human_headers()
    else:
        tok = agent_token_rw()
        if not tok:
            raise RuntimeError("no KEAP_AGENT_TOKEN_RW in the environment and none readable "
                               "from the container — the agent door needs the RW bearer")
        body = {k: v for k, v in values.items() if k != "__id"}
        url = f"{agent_base()}/agent/v1/tables/{urllib.parse.quote(table, safe='')}/rows"
        hdr = {"authorization": f"Bearer {tok}", "content-type": "application/json"}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=hdr, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:300]}") from None


def delete_row(table: str, row_id: str) -> None:
    """DELETE one row on the human door (`DELETE /api/tables/<t>/rows/<id>`).

    Agent v1 has no row DELETE (KEAP 2.0). 404 is success (already gone).
    `row_id` is the KEAP row id, which the digest upserts as the slug.
    """
    rid = str(row_id or "").strip()
    if not rid:
        raise RuntimeError("delete_row: empty row id")
    url = f"{human_base()}/api/tables/{urllib.parse.quote(table, safe='')}/rows/{urllib.parse.quote(rid, safe='')}"
    req = urllib.request.Request(url, method="DELETE", headers=human_headers())
    try:
        with urllib.request.urlopen(req, timeout=30):
            return
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return
        raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:300]}") from None


if __name__ == "__main__":
    # Self-check: report whether the estate is enforcing, without printing the
    # secret. `--check` exits 0 if a secret resolved, 1 otherwise.
    import sys
    got = bool(proxy_secret())
    print(f"proxy-secret {'RESOLVED (len=%d)' % len(proxy_secret()) if got else 'UNSET'}")
    sys.exit(0 if got or "--check" not in sys.argv else 1)


class TruncatedTable(RuntimeError):
    """A table read that did not reach the end: rows past it are unseen."""


def _one_per_id(rows: list) -> list:
    """The default walk is at least once (a row rewritten mid-walk comes back):
    keep one copy per `__id` (agent door) or `id` (human door), the later one."""
    out, at = [], {}
    for r in rows:
        k = (r.get("__id") or r.get("id")) if isinstance(r, dict) else None
        if k is None:
            out.append(r)
        elif k in at:
            out[at[k]] = r
        else:
            at[k] = len(out)
            out.append(r)
    return out


def paged(fetch, rows_url: str, limit: int = 500, strict: bool = False) -> dict:
    """GET every row of a table through `nextCursor`, in the caller's own fetch.

    `/rows` caps a page at 500 (limit=1000 is a 400). Readers that asked for one
    page saw a 508-row roadmap as 500 and roadmap-seed would re-insert the rest
    (2026-10-03). Returns the first response with ALL rows in data.rows, one per id.
    strict asks every page for order=stable (KEAP KF4: each row once; an older
    door ignores it). The walk ends only on a null or absent nextCursor: an empty page
    can still carry one (the human door filters a page by grant after paging).
    strict: raises TruncatedTable on a full page from a door that lacks the
    `nextCursor` key (pre-KF2 KEAP), or on a cursor that repeats or passes the
    caps. Erasure and absorb use it.
    """
    url = f"{rows_url}?limit={limit}" + ("&order=stable" if strict else "")
    first = fetch(url)
    data = first.get("data") or {}
    rows, cursor = list(data.get("rows") or []), data.get("nextCursor")
    last, keyed, seen = len(rows), "nextCursor" in data, set()
    while cursor and cursor not in seen and len(rows) < 100_000 and len(seen) < 1000:
        seen.add(cursor)
        page = (fetch(f"{url}&cursor={urllib.parse.quote(str(cursor))}").get("data") or {})
        got = page.get("rows") or []
        rows += got
        last, keyed, cursor = len(got), "nextCursor" in page, page.get("nextCursor")
    if strict and (cursor or (last >= limit and not keyed)):
        raise TruncatedTable(f"{rows_url}: a page of {last} row(s) and "
                             f"{'a cursor that repeats or passes the cap' if cursor else 'no nextCursor'}")
    data["rows"] = _one_per_id(rows)
    data.pop("nextCursor", None)
    return first


def table_ids(fetch, tables_url: str) -> set:
    """Every table id KEAP holds (GET /agent/v1/tables -> {success, data: [{id, ...}]}).
    A table not in it is not installed here; one in it whose rows will not read is
    UNKNOWN. Raises TruncatedTable unless the answer is a list of string ids."""
    try:
        d = fetch(tables_url)
    except urllib.error.HTTPError as exc:
        raise TruncatedTable(f"{tables_url}: the table list answered {exc.code}") from None
    items = d.get("data") if isinstance(d, dict) and d.get("success") is True else None
    if not isinstance(items, list) or not all(isinstance(t, dict) and isinstance(t.get("id"), str) for t in items):
        raise TruncatedTable(f"{tables_url}: the table list is unreadable")
    return {t["id"] for t in items}


#: What a roadmap tool says when nothing names the table (it never guesses an id).
ROADMAP_UNNAMED = "cannot name the roadmap table: set NOS_ROADMAP_TABLE_ID, or run with a Python that has PyYAML"


def roadmap_table() -> str:
    """The roadmap DataTable's id, one answer for every tool (row roadmap-table-id-literals):
    NOS_ROADMAP_TABLE_ID, else `keap_roadmap_table_id` through the config layers (nos_identity.resolved,
    config.yml last); "" when none names it or the layers need a library this Python lacks. nos_identity
    is imported here, so this module stays stdlib-only for its other callers."""
    return os.environ.get("NOS_ROADMAP_TABLE_ID", "").strip() or estate_roadmap_table()


def estate_roadmap_table() -> str:
    """The estate's roadmap id from the config layers alone: what a NOS_ROADMAP_TABLE_ID override is not."""
    try:
        import nos_identity as ni  # noqa: PLC0415
        value = ni.resolved(["keap_roadmap_table_id"])["keap_roadmap_table_id"]
    except Exception:  # noqa: BLE001 — no PyYAML/Jinja, or an unreadable layer: it names nothing
        return ""
    return value.strip() if isinstance(value, str) else ""

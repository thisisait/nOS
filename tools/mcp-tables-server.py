#!/usr/bin/env python3
"""A stdio MCP server that gives external agents the nOS DataTables verb surface.

WHY THIS EXISTS, and why NOT mcpo. AgentKit agents (MiniMax, local models) reach
DataTables in-process via App\\AgentKit\\Tools\\McpTablesTool. External coding
agents — Cursor, Codex, Claude Code — are MCP *clients* and need an MCP *server*
to connect to. The estate's `mcpo` (roles/pazny.mcp_gateway) goes the OTHER way:
it wraps MCP servers and exposes them as OpenAPI REST for Open WebUI, and it
cannot even reach KEAP (SEC-02 gated_net; see McpKeapTool's docstring). So the
external door is a dedicated stdio server — this one — that proxies the same
eight verbs to KEAP's loopback `/agent/v1/tables/*`, honouring the same tokens.

It presents ONE tool, `nos_tables`, with the SAME verb-shaped input as the
in-process McpTablesTool, so both consumers speak one contract over one store.

STDLIB ONLY, like every other reader in tools/. MCP stdio is newline-delimited
JSON-RPC 2.0, and a tools-only server needs exactly initialize / tools/list /
tools/call — small enough to do correctly without the `mcp` SDK (which is not
installed and would break the tools/ no-deps convention).

Register it with an IDE by pointing its MCP config at this script, e.g. Claude
Code:  claude mcp add nos-tables -- python3 /ABS/PATH/tools/mcp-tables-server.py
with KEAP_API_URL + KEAP_AGENT_TOKEN_RO/RW in the environment. See
docs/plans/datatables-subsystem.md for the access model these tokens carry.

Self-check:  tools/mcp-tables-server.py --selftest   (no KEAP needed).
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keap_api  # noqa: E402  first-party, stdlib-only at top level (operator ruling 2026-12-11)

PROTOCOL_VERSION = "2025-06-18"  # echoed back to a client that speaks it; see initialize
SERVER_INFO = {"name": "nos-tables", "version": "1"}

# verb => plane. The plane picks the token; the map is the write allowlist. This
# mirrors McpTablesTool::VERBS — one contract, two consumers.
VERBS = {
    "list-tables": "read",
    "read-rows": "read",
    "get-row": "read",
    "search-rows": "read",
    "upsert-row": "write",
    "patch-field": "write",
    "claim-row": "write",
    "release-row": "write",
}

TOOL_SCHEMA = {
    "type": "object",
    "required": ["verb"],
    "properties": {
        "verb": {"type": "string", "enum": list(VERBS)},
        "table": {"type": "string", "description": "Table slug, e.g. \"roadmap\". Required for every verb except list-tables."},
        "id": {"type": "string", "description": "Row __id. Required for get-row/patch-field/claim-row/release-row; optional for upsert-row (present = update, absent = insert)."},
        "q": {"type": "string", "description": "Query text for search-rows."},
        "limit": {"type": "integer", "description": "Max results for search-rows / read-rows (server caps at 50)."},
        "values": {"type": "object", "description": "Column key->value map for upsert-row."},
        "field": {"type": "string", "description": "Single column key for patch-field."},
        "value": {"description": "New value for patch-field (any JSON type)."},
    },
}

TOOL_DESCRIPTION = (
    "Work nOS DataTables (roadmap, apps, systems, ...) through one small verb set. "
    "A row is addressed by its __id (returned by every read). search-rows finds rows "
    "by MEANING and returns NOTHING below a confidence floor — an empty result is a "
    "real \"no match\", not the nearest wrong row. Writes are upsert-shaped (give __id "
    "to update, omit it to insert). claim-row takes a cooperative lease so two agents "
    "do not both edit one row."
)


def _base_url() -> str:
    return (os.environ.get("KEAP_API_URL") or "http://127.0.0.1:8091").rstrip("/")


def _route(args: dict) -> tuple[str, str, dict | None, str | None]:
    """verb -> (method, path, body|None, error|None). Mirrors McpTablesTool::route."""
    verb = args.get("verb", "")
    if verb not in VERBS:
        return "GET", "", None, "verb must be one of: " + ", ".join(VERBS)
    table = str(args.get("table") or "").strip()
    if verb != "list-tables" and not table:
        return "GET", "", None, f"verb '{verb}' needs a `table`"
    rid = str(args.get("id") or "").strip()
    t = urllib.parse.quote(table, safe="")
    rows = f"/agent/v1/tables/{t}/rows"

    def need_id() -> str | None:
        return f"verb '{verb}' needs an `id`" if not rid else None

    if verb == "list-tables":
        return "GET", "/agent/v1/tables", None, None
    if verb == "read-rows":
        limit = int(args.get("limit") or 0)
        return "GET", rows + (f"?limit={limit}" if limit > 0 else ""), None, None
    if verb == "get-row":
        return "GET", f"{rows}/{urllib.parse.quote(rid, safe='')}", None, need_id()
    if verb == "search-rows":
        q = str(args.get("q") or "").strip()
        if not q:
            return "GET", "", None, "verb 'search-rows' needs a `q`"
        query = {"q": q}
        if int(args.get("limit") or 0) > 0:
            query["limit"] = str(int(args["limit"]))
        return "GET", f"/agent/v1/tables/{t}/search?" + urllib.parse.urlencode(query), None, None
    if verb == "upsert-row":
        values = args.get("values")
        if not isinstance(values, dict) or not values:
            return "POST", rows, None, "verb 'upsert-row' needs a non-empty `values` object"
        body = dict(values)
        if rid:
            body["__id"] = rid  # how the door routes a write to an existing row
        return "POST", rows, body, None
    if verb == "patch-field":
        field = str(args.get("field") or "").strip()
        if not rid or not field:
            return "POST", rows, None, "verb 'patch-field' needs an `id` and a `field`"
        return "POST", rows, {"__id": rid, field: args.get("value")}, None
    if verb == "claim-row":
        return "POST", f"{rows}/{urllib.parse.quote(rid, safe='')}/claim", None, need_id()
    if verb == "release-row":
        return "POST", f"{rows}/{urllib.parse.quote(rid, safe='')}/release", None, need_id()
    return "GET", "", None, f"unknown verb '{verb}'"  # unreachable


class _UnixHTTPConnection(http.client.HTTPConnection):
    """http.client over AF_UNIX; the URL host is the percent-encoded socket path."""

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if isinstance(self.timeout, (int, float)):
            self.sock.settimeout(self.timeout)
        self.sock.connect(urllib.parse.unquote(self.host))


class _UnixHTTPHandler(urllib.request.AbstractHTTPHandler):
    def _open(self, req):
        return self.do_open(_UnixHTTPConnection, req)


setattr(_UnixHTTPHandler, "http+unix_open", _UnixHTTPHandler._open)
_UNIX_INSTALLED = False


def _install_unix_opener() -> None:
    global _UNIX_INSTALLED
    if not _UNIX_INSTALLED:
        urllib.request.install_opener(urllib.request.build_opener(_UnixHTTPHandler))
        _UNIX_INSTALLED = True


def _human_call(args: dict, base: str | None = None, headers: dict | None = None) -> tuple[str, bool]:
    """The same verbs over the HUMAN door, as the caller. Default: through the identity
    outpost (KEAP_IDENTITY_URL), which decides who we are. tools/mcp-tables-http.py
    passes KEAP's own base and the person's forwarded headers instead. A per-user
    client then sees exactly that user's tables — private ones, grants, tier —
    instead of the estate-wide view the agent bearer has. claim/release are
    agent-door leases and stay there."""
    verb = args.get("verb", "")
    if verb not in VERBS:
        return "verb must be one of: " + ", ".join(VERBS), True
    table = str(args.get("table") or "").strip()
    rid = str(args.get("id") or "").strip()
    if base is None:
        base = os.environ["KEAP_IDENTITY_URL"]
        _install_unix_opener()
    base = base.rstrip("/")
    hdr = {"Content-Type": "application/json", **(headers or {})}

    def call(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, method=method, headers=hdr)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read() or b"{}")
            except Exception:  # noqa: BLE001
                return exc.code, {}
        except urllib.error.URLError as exc:
            return 0, {"error": f"KEAP human door unreachable at {base}: {exc.reason}"}

    def out(st, payload):
        return f"HTTP {st}\n{json.dumps(payload)}", st == 0 or st >= 400

    if verb == "list-tables":
        return out(*call("GET", "/api/tables"))
    if not table:
        return f"verb '{verb}' needs a `table`", True
    t = urllib.parse.quote(table, safe="")
    if verb == "read-rows":
        limit = int(args.get("limit") or 0)
        return out(*call("GET", f"/api/tables/{t}/rows" + (f"?limit={limit}" if limit > 0 else "")))
    if verb in ("get-row", "search-rows"):
        class _Page(Exception):
            pass

        def fetch(path):
            st, d = call("GET", path)
            data = d.get("data") if isinstance(d, dict) else None
            if st != 200 or not isinstance(data, dict) or not isinstance(data.get("rows"), list):
                raise _Page(st, d)
            return d
        # strict: order=stable, one copy per id; a repeating cursor or the page cap refuses.
        # A failed page is an error, never a short list.
        try:
            rows = keap_api.paged(fetch, f"/api/tables/{t}/rows", strict=True)["data"]["rows"]
        except _Page as exc:
            st, d = exc.args
            return (out(st, d) if st != 200 else
                    (f"HTTP 200 but no rows page for '{table}': its rows are UNKNOWN", True))
        except keap_api.TruncatedTable as exc:
            return f"refusing a partial table: {exc}", True
        if verb == "get-row":
            if not rid:
                return "verb 'get-row' needs an `id`", True
            hit = [r for r in rows if r.get("id") == rid or (r.get("values") or {}).get("slug") == rid]
            return out(200 if hit else 404, {"success": bool(hit), "data": hit[0] if hit else None})
        q = str(args.get("q") or "").strip().lower()
        if not q:
            return "verb 'search-rows' needs a `q`", True
        hit = [r for r in rows if q in json.dumps(r.get("values") or {}, ensure_ascii=False).lower()]
        lim = int(args.get("limit") or 0) or 20
        return out(200, {"success": True, "data": {"rows": hit[:lim], "total": len(hit)}})
    if verb == "upsert-row":
        values = args.get("values")
        if not isinstance(values, dict) or not values:
            return "verb 'upsert-row' needs a non-empty `values` object", True
        key = rid or str(values.get("slug") or "")
        body = {"values": values}
        if key:
            body["id"] = key
        return out(*call("POST", f"/api/tables/{t}/rows", body))
    if verb == "patch-field":
        field = str(args.get("field") or "").strip()
        if not rid or not field:
            return "verb 'patch-field' needs an `id` and a `field`", True
        return out(*call("POST", f"/api/tables/{t}/rows", {"id": rid, "values": {field: args.get("value")}}))
    return (f"verb '{verb}' is an agent-door lease (estate token); behind the identity outpost use "
            "`nos dtt claim/release` in a shell"), True


def _call_keap(args: dict) -> tuple[str, bool]:
    """Dispatch one verb to the KEAP door. Returns (text, is_error)."""
    # A read-only caller (OpenHuman) may reach KEAP as an admin person: refuse before any door.
    if os.environ.get("NOS_MCP_READ_ONLY", "").strip().lower() in ("1", "true", "yes") and VERBS.get(args.get("verb", "")) == "write":
        return f"verb '{args.get('verb')}' writes; this caller is read-only (NOS_MCP_READ_ONLY)", True
    if os.environ.get("KEAP_IDENTITY_URL", "").startswith("http+unix://"):
        return _human_call(args)
    method, path, body, err = _route(args)
    if err is not None:
        return err, True
    plane = VERBS[args["verb"]]
    var = "KEAP_AGENT_TOKEN_RW" if plane == "write" else "KEAP_AGENT_TOKEN_RO"
    token = os.environ.get(var) or ""
    if not token:
        return f"{var} is not set — KEAP agent surface unreachable", True

    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(_base_url() + path, data=data, method=method)
    req.add_header("Accept", "application/json")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("X-Keap-Agent", os.environ.get("NOS_MCP_AGENT", "external"))
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = resp.read().decode("utf-8", "replace")
            return f"HTTP {resp.status}\n{payload}", resp.status >= 400
    except urllib.error.HTTPError as exc:
        payload = exc.read().decode("utf-8", "replace")
        return f"HTTP {exc.code}\n{payload}", True
    except urllib.error.URLError as exc:
        return f"KEAP unreachable at {_base_url()}: {exc.reason}", True


# The MCP door to the imprint (row imprint-three-entrances): `home` answers IMPRINT.md, the first page a
# model reads, for every node. One fixed file beside this checkout; the caller never names a path.
IMPRINT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "IMPRINT.md")
HOME_TOOL = {
    "name": "home",
    "description": "The nOS imprint: what nOS is, its body plan, the doors and the laws (IMPRINT.md). "
                   "Read it first. `node` is accepted; every node answers the whole imprint for now.",
    "inputSchema": {"type": "object", "properties": {"node": {"type": "string"}}, "additionalProperties": False},
}


def _home(_args: dict) -> tuple[str, bool]:
    try:
        with open(IMPRINT, encoding="utf-8") as fh:
            return fh.read(), False
    except OSError as exc:
        return f"the imprint is unreadable here: {exc.strerror}", True


def handle(msg: dict, door=None) -> dict | None:
    """One JSON-RPC message -> one response (or None for a notification). `door`
    answers tools/call (default _call_keap, the stdio caller's env decides)."""
    method = msg.get("method")
    mid = msg.get("id")

    if method == "initialize":
        want = (msg.get("params") or {}).get("protocolVersion")
        return _ok(mid, {
            "protocolVersion": want or PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        })
    if method == "notifications/initialized":
        return None  # notification: no reply
    if method == "tools/list":
        return _ok(mid, {"tools": [{
            "name": "nos_tables",
            "description": TOOL_DESCRIPTION,
            "inputSchema": TOOL_SCHEMA,
        }, HOME_TOOL]})
    if method == "tools/call":
        params = msg.get("params") or {}
        call = {"nos_tables": door or _call_keap, "home": _home}.get(params.get("name"))
        if call is None:
            return _err(mid, -32602, f"unknown tool {params.get('name')!r}")
        text, is_error = call(params.get("arguments") or {})
        return _ok(mid, {"content": [{"type": "text", "text": text}], "isError": is_error})
    if method == "ping":
        return _ok(mid, {})
    if mid is None:
        return None  # an unknown notification is ignored, not answered
    return _err(mid, -32601, f"method not found: {method}")


def _ok(mid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def serve() -> None:
    """Newline-delimited JSON-RPC over stdio — the MCP stdio transport."""
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue  # not our frame; the transport drops it
        resp = handle(msg)
        if resp is not None:
            out.write(json.dumps(resp) + "\n")
            out.flush()


def selftest() -> int:
    """Drive the handler in-process — no KEAP, no stdio. Proves the protocol
    shape: initialize echoes the version, tools/list carries all eight verbs,
    and a bad verb is a fail-soft tool error, not a crash."""
    init = handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["protocolVersion"] == "2025-06-18", init
    assert init["result"]["serverInfo"]["name"] == "nos-tables", init

    assert handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    listed = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = listed["result"]["tools"]
    assert [t["name"] for t in tools] == ["nos_tables", "home"], listed
    enum = tools[0]["inputSchema"]["properties"]["verb"]["enum"]
    assert set(enum) == set(VERBS), enum

    # A routing bad-verb is caught before any HTTP, as a tool error.
    text, is_err = _call_keap({"verb": "drop-everything"})
    assert is_err and "verb must be one of" in text, (text, is_err)

    # Every verb routes to a sane (method, path) without touching the network.
    for verb in VERBS:
        args = {"verb": verb, "table": "roadmap", "id": "r1", "q": "x",
                "field": "status", "value": "done", "values": {"a": 1}}
        method, path, _body, err = _route(args)
        assert err is None, (verb, err)
        assert path.startswith("/agent/v1/"), (verb, path)
        assert method in ("GET", "POST"), (verb, method)

    # An unknown JSON-RPC method for a request gets a -32601; a notification does not.
    assert handle({"jsonrpc": "2.0", "id": 9, "method": "nope"})["error"]["code"] == -32601
    assert handle({"jsonrpc": "2.0", "method": "nope"}) is None

    # `home` answers the imprint, whatever node is asked.
    home = handle({"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                   "params": {"name": "home", "arguments": {"node": "../../etc/passwd"}}})["result"]
    with open(IMPRINT, encoding="utf-8") as fh:
        assert not home["isError"] and home["content"][0]["text"] == fh.read(), home

    print("selftest OK: protocol shape + all 8 verbs route + fail-soft bad verb + home is the imprint")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    serve()

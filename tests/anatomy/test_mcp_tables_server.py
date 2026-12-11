"""Anatomy gate — the external DataTables MCP server (dtt harness, movement 4).

tools/mcp-tables-server.py is the stdio MCP server that hands Cursor / Codex /
Claude Code the same DataTables verbs the in-process McpTablesTool gives
AgentKit. Two consumers, ONE contract — so this gate pins that the two verb
sets are identical, that the server is stdlib-only (the tools/ no-deps
convention), and that its protocol shape holds via the script's own --selftest.

What it cannot see: a live round-trip to KEAP (the selftest routes every verb
without touching the network on purpose). That is the live estate's job, once
the KEAP door changes are committed and converged.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SERVER = REPO / "tools" / "mcp-tables-server.py"
TOOL_PHP = REPO / "files/anatomy/wing/app/AgentKit/Tools/McpTablesTool.php"


def _server_verbs() -> dict[str, str]:
    src = SERVER.read_text(encoding="utf-8")
    block = re.search(r"^VERBS = \{(.*?)^\}", src, re.DOTALL | re.MULTILINE)
    assert block, "mcp-tables-server.py must declare a VERBS map"
    return dict(re.findall(r'"([a-z-]+)": "(read|write)"', block.group(1)))


def _php_verbs() -> dict[str, str]:
    src = TOOL_PHP.read_text(encoding="utf-8")
    block = re.search(r"const VERBS = \[(.*?)\];", src, re.DOTALL)
    assert block, "McpTablesTool must declare a VERBS map"
    return dict(re.findall(r"'([a-z-]+)' => '(read|write)'", block.group(1)))


def test_selftest_passes():
    """The script's own protocol-shape check: initialize echoes the version,
    tools/list carries all eight verbs, a bad verb is a fail-soft tool error."""
    proc = subprocess.run(
        [sys.executable, str(SERVER), "--selftest"],
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, f"selftest failed:\n{proc.stdout}\n{proc.stderr}"


def test_verb_parity_with_the_in_process_tool():
    """One contract, two consumers: the external server and McpTablesTool must
    expose the SAME verbs on the SAME planes, or an agent's habits do not carry
    between the two doors."""
    server, php = _server_verbs(), _php_verbs()
    assert server == php, (
        f"the DataTables verb surface diverged between the external MCP server "
        f"and the in-process tool.\n  server: {sorted(server.items())}\n  tool:   "
        f"{sorted(php.items())}"
    )


def test_the_server_is_stdlib_only():
    """tools/ scripts carry no third-party deps (the estate reader convention),
    and the `mcp` SDK in particular is deliberately not used."""
    src = SERVER.read_text(encoding="utf-8")
    imports = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", src, re.MULTILINE)
    # http.client + socket: the unix-socket transport to the identity outpost
    # (dtt-per-user-tables) — still the standard library, still no `mcp` SDK.
    # keap_api: first-party, ships beside the server (operator ruling 2026-12-11), so
    # get-row/search walk KEAP's pages with the one shared walker, not a copy.
    stdlib_roots = {"json", "os", "sys", "urllib", "__future__", "http", "socket", "keap_api"}
    foreign = [m for m in imports if m.split(".")[0] not in stdlib_roots]
    assert not foreign, (
        f"mcp-tables-server.py imports non-stdlib module(s) {foreign}; the tools/ "
        "readers are stdlib-only, and MCP stdio is small enough to hand-roll"
    )
    # The ruling's premise: keap_api's top-level imports are stdlib (its lazy ones are not).
    helper = (REPO / "tools" / "keap_api.py").read_text(encoding="utf-8")
    top = re.findall(r"^(?:import|from)\s+([\w.]+)", helper, re.MULTILINE)
    assert top and all(m.split(".")[0] in sys.stdlib_module_names for m in top), (
        f"keap_api.py imports {top} at top level; the server may import it only while it is stdlib-only"
    )


def test_a_read_only_caller_cannot_write_through_the_human_door(monkeypatch):
    """OpenHuman reaches KEAP as its person through the receptor (2026-10-11),
    and that person may be an admin. NOS_MCP_READ_ONLY keeps the twin's writes
    refused before any socket is opened (skill nos-for-openhuman: read-only)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("mcp_tables_server", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("KEAP_IDENTITY_URL", "http+unix://%2Fnonexistent%2Fs")
    monkeypatch.setenv("NOS_MCP_READ_ONLY", "1")
    for verb in [v for v, plane in mod.VERBS.items() if plane == "write"]:
        text, err = mod._call_keap({"verb": verb, "table": "roadmap", "id": "x", "field": "f",
                                    "values": {"a": 1}})
        assert err and "read-only" in text, (verb, text)
    text, err = mod._call_keap({"verb": "list-tables"})
    assert err and "unreachable" in text, "a read must still go to the door"
    for on in ("true", "YES", "True"):  # a spelling of "on" is not a silent write grant
        monkeypatch.setenv("NOS_MCP_READ_ONLY", on)
        text, err = mod._call_keap({"verb": "patch-field", "table": "roadmap", "id": "x", "field": "f", "values": {"a": 1}})
        assert err and "read-only" in text, (on, text)


def _mcp(monkeypatch, pages: dict):
    """The server over a fake human door: pages[cursor or ''] = (status, rows, nextCursor)."""
    import importlib.util
    import io
    import json
    import urllib.error
    import urllib.request
    spec = importlib.util.spec_from_file_location("mcp_tables_server", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen = []

    class _Resp(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=None):
        assert "order=stable" in req.full_url, req.full_url
        cur = re.search(r"cursor=([^&]+)", req.full_url)
        seen.append(cur.group(1) if cur else "")
        assert len(seen) < 20, "the walk does not end"
        st, rows, nxt = pages[seen[-1]]
        body = json.dumps({"success": st == 200, "data": {"rows": rows, "nextCursor": nxt}}).encode()
        if st != 200:
            raise urllib.error.HTTPError(req.full_url, st, "x", {}, io.BytesIO(body))
        return _Resp(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return lambda **a: mod._human_call(a, base="http://keap", headers={}), seen


def _row(i):
    return {"id": f"r{i}", "values": {"slug": f"r{i}", "title": f"row {i}"}}


def test_get_row_and_search_walk_every_page(monkeypatch):
    """NF7: an empty page that still carries a cursor is not the end (keap_api.paged)."""
    call, seen = _mcp(monkeypatch, {"": (200, [_row(1)], "a"), "a": (200, [], "b"),
                                    "b": (200, [_row(2)], None)})
    text, err = call(verb="get-row", table="t", id="r2")
    assert not err and '"r2"' in text and seen == ["", "a", "b"], text
    text, err = call(verb="search-rows", table="t", q="row 2")
    assert not err and '"total": 1' in text, text


def test_a_page_that_fails_mid_walk_is_an_error_not_a_miss(monkeypatch):
    call, _ = _mcp(monkeypatch, {"": (200, [_row(1)], "a"), "a": (503, [], None)})
    text, err = call(verb="get-row", table="t", id="r2")
    assert err and text.startswith("HTTP 503"), f"a failed page read as 'no such row': {text}"


def test_a_repeating_cursor_is_refused(monkeypatch):
    """strict paged: a cursor that comes back is a partial table, not the end of it."""
    call, seen = _mcp(monkeypatch, {"": (200, [_row(1)], "a"), "a": (200, [_row(2)], "a")})
    text, err = call(verb="get-row", table="t", id="r2")
    assert err and "partial" in text and seen == ["", "a"], (text, seen)


def test_a_row_read_twice_is_one_hit(monkeypatch):
    call, _ = _mcp(monkeypatch, {"": (200, [_row(2)], "a"), "a": (200, [_row(2)], None)})
    text, err = call(verb="search-rows", table="t", q="row 2")
    assert not err and '"total": 1' in text, text

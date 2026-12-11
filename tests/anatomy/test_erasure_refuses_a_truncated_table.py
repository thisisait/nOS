"""Erasure and absorb refuse a table they could not read to the end.

Agent v1 /rows caps a page at 500; before KEAP KF2 it sent no nextCursor. Teardown
saw 500 of N and erased only those; absorb saw 500 of N slugs and re-posted the
rest over older rows. Both walk keap_api.paged(strict=True): a full page from a
door without the nextCursor key, or a table that 404s, is UNKNOWN, never a plan.
Offline: a fake urlopen.
"""
from __future__ import annotations

import importlib.util
import io
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
TABLES = REPO / "state" / "keap-tables"
sys.path.insert(0, str(REPO / "tools"))


def _table_info(tid: str) -> dict:
    """One item of GET /agent/v1/tables, in KEAP's mapTable shape (server/tables.ts)."""
    return {"id": tid, "title": tid, "driver": "libsql", "schema": {"columns": []}, "ownerId": "nos-agent",
            "visibility": "tier-managers", "sharedWith": [], "rowCount": 0, "createdAt": 0, "updatedAt": 0}


def _teardown():
    spec = importlib.util.spec_from_file_location("digest_teardown", REPO / "tools" / "digest-teardown.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def keap(monkeypatch):
    """pages[table] = [(n_rows, next_cursor), ...] (unlisted: one full page, no
    cursor); records every write."""
    state = {"pages": {}, "writes": [], "missing": set(), "urls": [], "unlisted": set(),
             "list": "ok", "list_calls": 0, "rows": {}, "present": set(), "failing": set()}

    def urlopen(req, timeout=None):
        url, method = req.full_url, req.get_method()
        if method != "GET":
            state["writes"].append((method, url))
            return _Resp(b"{}")
        if url == "http://127.0.0.1:8091/agent/v1/tables":
            state["list_calls"] += 1
            if state["list"] == "500":
                raise urllib.error.HTTPError(url, 500, "boom", {}, io.BytesIO(b""))
            if state["list"] == "garbage":
                return _Resp(b"<html>gateway</html>")
            ids = sorted(p.name[: -len(".table.yml")] for p in TABLES.glob("*.table.yml"))
            return _Resp(json.dumps({"success": True, "data": [_table_info(t) for t in ids
                                                               if t not in state["unlisted"]]}).encode())
        m = re.fullmatch(r"http://127\.0\.0\.1:8091/agent/v1/tables/([^/?]+)/rows(\?.*)?", url)
        if m and m.group(1) in state["missing"] | state["unlisted"]:
            raise urllib.error.HTTPError(url, 404, "no such table", {}, io.BytesIO(b""))
        if m and m.group(1) in state["failing"]:
            raise urllib.error.HTTPError(url, 503, "unavailable", {}, io.BytesIO(b""))
        if m and m.group(1) in state["rows"]:
            state["urls"].append(url)
            rows = state["rows"][m.group(1)]
            body = rows if isinstance(rows, bytes) else json.dumps(
                {"success": True, "data": {"rows": rows, "nextCursor": None}}).encode()
            return _Resp(body)
        if m:
            state["urls"].append(url)
            cur = re.search(r"cursor=(\d+)", url)
            i = int(cur.group(1)) if cur else 0
            pages = state["pages"].get(m.group(1), [(500, None)])
            n, nxt = pages[i]
            off = sum(p[0] for p in pages[:i])
            data = {"rows": [{"slug": f"r{off + k}", "__id": f"r{off + k}"} for k in range(n)]}
            if nxt is not None:
                data["nextCursor"] = str(nxt)
            return _Resp(json.dumps({"success": True, "data": data}).encode())
        r = re.fullmatch(r"http://127\.0\.0\.1:8091/agent/v1/tables/([^/]+)/rows/([^/]+)(/referrers)?", url)
        if r and (r.group(1), r.group(2)) in state["present"]:
            return _Resp(json.dumps({"success": True, "data": {"referrers": []} if r.group(3) else {}}).encode())
        if r:
            raise urllib.error.HTTPError(url, 404, "absent", {}, io.BytesIO(b""))
        raise AssertionError(f"unexpected KEAP call {method} {url}")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    import digest_absorb
    monkeypatch.setattr(digest_absorb, "ro_token", lambda: "ro")
    monkeypatch.setattr(digest_absorb, "rw_token", lambda: "rw")
    monkeypatch.setattr(digest_absorb, "proxy_header", lambda: {})
    return state


def _run_teardown(monkeypatch, *argv):
    td = _teardown()
    monkeypatch.setattr(td, "_ro_token", lambda: "ro")
    monkeypatch.setattr(td, "human_headers", lambda *a, **k: {})
    monkeypatch.setattr(td, "proxy_header", lambda: {})
    monkeypatch.setattr(sys, "argv", ["digest-teardown.py", *argv])
    return td.main()


def test_teardown_refuses_a_full_page_without_a_cursor(keap, monkeypatch, capsys):
    keap["pages"]["engram"] = [(500, None)]
    rc = _run_teardown(monkeypatch, "--tables", "engram")
    err = capsys.readouterr().err
    assert rc != 0 and "UNKNOWN" in err, "teardown planned over 500 of N rows"
    assert keap["writes"] == []


@pytest.mark.parametrize("argv", [["--erase-party", "p1"], ["--merge-party", "p1", "p2"]])
def test_erase_and_merge_refuse_a_truncated_table(keap, monkeypatch, capsys, argv):
    rc = _run_teardown(monkeypatch, *argv)
    assert rc != 0 and "UNKNOWN" in capsys.readouterr().err, f"{argv[0]} planned over 500 of N rows"
    assert keap["writes"] == []


def test_offboard_does_not_read_a_truncated_table_as_empty(keap):
    spec = importlib.util.spec_from_file_location("offboard", REPO / "tools" / "offboard-book-owner.py")
    ob = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ob)
    with pytest.raises(RuntimeError):
        ob.load_live_rows({"keap_delete_order": [{"table": "invoice"}]})


def test_teardown_plan_unchanged_under_500(keap, monkeypatch, capsys):
    keap["pages"]["engram"] = [(499, None)]
    assert _run_teardown(monkeypatch, "--tables", "engram") == 0
    assert "teardown plan: 499 row(s)" in capsys.readouterr().out


def test_teardown_walks_every_page(keap, monkeypatch, capsys):
    keap["pages"]["engram"] = [(500, 1), (7, None)]
    assert _run_teardown(monkeypatch, "--tables", "engram") == 0
    assert "teardown plan: 507 row(s)" in capsys.readouterr().out


def test_absorb_refuses_to_upsert_over_a_truncated_table(keap, monkeypatch):
    import digest_absorb
    keap["pages"]["t-fake"] = [(500, None)]
    monkeypatch.setattr(digest_absorb.nos_digest, "check_bundle", lambda *a: [])
    rc = digest_absorb.absorb({"deterministic": {"t-fake": [{"slug": "r700"}]}})
    assert rc != 0 and keap["writes"] == [], "absorb posted over a table it saw 500 rows of"


def test_absorb_read_walks_every_page(keap):
    import digest_absorb
    keap["pages"]["t-fake"] = [(500, 1), (3, None)]
    assert len(digest_absorb.read_rows("t-fake")) == 503
    keap["pages"]["t-fake"] = [(499, None)]
    assert len(digest_absorb.read_rows("t-fake")) == 499


# KEAP KF2: the door always carries `nextCursor` (null on the last page). strict
# trusts a null cursor; only a full page from a door without the key is UNKNOWN.
def _door(pages):
    def fetch(url):
        cur = re.search(r"cursor=(\d+)", url)
        return {"data": pages[int(cur.group(1)) if cur else 0]}
    return fetch


def test_strict_trusts_a_full_last_page_with_a_null_cursor():
    from keap_api import paged
    out = paged(_door([{"rows": list(range(500)), "nextCursor": None}]), "/t/rows", strict=True)
    assert len(out["data"]["rows"]) == 500


def test_strict_refuses_a_full_page_from_a_door_without_the_key():
    from keap_api import TruncatedTable, paged
    with pytest.raises(TruncatedTable):
        paged(_door([{"rows": list(range(500))}]), "/t/rows", strict=True)


def test_strict_walks_two_pages_joined_by_a_cursor():
    from keap_api import paged
    pages = [{"rows": list(range(500)), "nextCursor": "1"}, {"rows": list(range(500, 503)), "nextCursor": None}]
    assert paged(_door(pages), "/t/rows", strict=True)["data"]["rows"] == list(range(503))


# NF5 (2026-12-11): KF4 adds order=stable; the default walk is at least once, so
# a row rewritten mid-walk comes back. One copy per id; an empty page that still
# carries a cursor is not the end; a 404 table is UNKNOWN, never [].
def test_walk_asks_for_order_stable_on_every_page(keap):
    import digest_absorb
    keap["pages"]["t-fake"] = [(500, 1), (3, None)]
    digest_absorb.read_rows("t-fake")
    assert len(keap["urls"]) == 2 and all("order=stable" in u for u in keap["urls"])


@pytest.mark.parametrize("key", ["__id", "id"])
def test_a_row_read_twice_keeps_one_copy(key):
    from keap_api import paged
    pages = [{"rows": [{key: "a"}, {key: "b", "v": 1}], "nextCursor": "1"},
             {"rows": [{key: "b", "v": 2}], "nextCursor": None}]
    assert paged(_door(pages), "/t/rows", strict=True)["data"]["rows"] == [{key: "a"}, {key: "b", "v": 2}]


def test_an_empty_page_with_a_cursor_is_followed():
    from keap_api import paged
    pages = [{"rows": list(range(500)), "nextCursor": "1"}, {"rows": [], "nextCursor": "2"},
             {"rows": [500, 501], "nextCursor": None}]
    assert paged(_door(pages), "/t/rows", strict=True)["data"]["rows"] == list(range(502))


def test_a_cursor_that_repeats_is_refused_in_strict():
    from keap_api import TruncatedTable, paged
    pages = [{"rows": list(range(500)), "nextCursor": "1"}, {"rows": [], "nextCursor": "1"}]
    with pytest.raises(TruncatedTable):
        paged(_door(pages), "/t/rows", strict=True)


def test_teardown_refuses_a_table_that_404s(keap, monkeypatch, capsys):
    keap["missing"].add("engram")
    rc = _run_teardown(monkeypatch, "--tables", "engram")
    assert rc != 0 and "UNKNOWN" in capsys.readouterr().err, "teardown read a 404 table as empty"
    assert keap["writes"] == []


def test_offboard_refuses_a_table_that_404s(keap):
    keap["missing"].add("invoice")
    keap["pages"]["invoice"] = [(3, None)]
    spec = importlib.util.spec_from_file_location("offboard", REPO / "tools" / "offboard-book-owner.py")
    ob = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ob)
    with pytest.raises(RuntimeError):
        ob.load_live_rows({"keap_delete_order": [{"table": "invoice"}]})


def test_a_caller_that_tolerates_absence_gets_empty(keap):
    import digest_absorb
    keap["missing"].add("party-tax-identity")
    assert digest_absorb.read_rows("party-tax-identity", missing_ok=True) == []


# NF7 (2026-12-11): the party closure reads every committed def that chains rowRefs to
# party, and no estate holds them all. KEAP's table list is asked once: a table not in
# it is not installed here (no rows, logged); a listed table that will not read, or a
# list that will not read, is UNKNOWN and refuses.
def _closure_empty(keap, *, but: dict | None = None):
    for t in (p.name[: -len(".table.yml")] for p in TABLES.glob("*.table.yml")):
        keap["rows"][t] = []
    keap["rows"]["party"] = [{"slug": "p1", "__id": "p1"}, {"slug": "p2", "__id": "p2"}]
    keap["rows"].update(but or {})


def test_erase_skips_closure_tables_this_estate_never_installed(keap, monkeypatch, capsys):
    _closure_empty(keap, but={"party-contact": [{"slug": "c1", "__id": "c1", "party": "p1"}]})
    keap["unlisted"] |= {"apiary-site", "halyard-project"}
    keap["present"].add(("party-contact", "c1"))
    td = _teardown()
    monkeypatch.setattr(td.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "ro"})())
    monkeypatch.setattr(td, "human_headers", lambda *a, **k: {})
    monkeypatch.setattr(td, "proxy_header", lambda: {})
    monkeypatch.setattr(sys, "argv", ["digest-teardown.py", "--erase-party", "p1", "--confirm"])
    assert td.main() == 0
    err = capsys.readouterr().err
    assert "apiary-site: not installed here" in err and "halyard-project: not installed here" in err
    assert keap["writes"] == [("DELETE", "http://127.0.0.1:8091/api/tables/party-contact/rows/c1")]
    assert keap["list_calls"] == 1


def test_merge_skips_closure_tables_this_estate_never_installed(keap, monkeypatch, capsys):
    _closure_empty(keap, but={"party-contact": [{"slug": "c1", "__id": "c1", "party": "p1"}]})
    keap["unlisted"] |= {"apiary-site", "halyard-project"}
    assert _run_teardown(monkeypatch, "--merge-party", "p1", "p2") == 0
    assert "would repoint party-contact/c1.party" in capsys.readouterr().out
    assert keap["list_calls"] == 1


@pytest.mark.parametrize("argv", [["--erase-party", "p1"], ["--merge-party", "p1", "p2"]])
@pytest.mark.parametrize("broken", ["404", "garbage", "500"])
def test_a_listed_closure_table_that_will_not_read_refuses(keap, monkeypatch, capsys, argv, broken):
    _closure_empty(keap)
    if broken == "404":
        keap["missing"].add("party-contact")
    elif broken == "garbage":
        keap["rows"]["party-contact"] = b'{"success": true, "data": {}}'
    else:
        keap["failing"].add("party-contact")
    rc = _run_teardown(monkeypatch, *argv)
    assert rc != 0, f"{argv[0]} planned over a listed table it could not read ({broken})"
    if broken != "500":   # a 5xx refuses as REFUSING/FAILED (KEAP unreadable), not UNKNOWN
        err = capsys.readouterr().err
        assert "UNKNOWN" in err and "party-contact" in err, err
    assert keap["writes"] == []


@pytest.mark.parametrize("argv", [["--erase-party", "p1"], ["--merge-party", "p1", "p2"]])
@pytest.mark.parametrize("broken", ["500", "garbage"])
def test_an_unreadable_table_list_is_unknown(keap, monkeypatch, capsys, argv, broken):
    _closure_empty(keap)
    keap["list"] = broken
    rc = _run_teardown(monkeypatch, *argv)
    assert rc != 0 and "UNKNOWN" in capsys.readouterr().err, f"{argv[0]} read an unreadable list as absent"
    assert keap["writes"] == []


@pytest.mark.parametrize("body", [{"success": True, "data": [{"slug": "party"}]},
                                  {"success": False, "data": []}, {"data": {"tables": []}}])
def test_table_ids_refuses_a_list_it_cannot_read(body):
    from keap_api import TruncatedTable, table_ids
    with pytest.raises(TruncatedTable):
        table_ids(lambda url: body, "/agent/v1/tables")


# The DSAR export (tasks/gdpr-export.yml) writes digest_party.json only on rc 0: party-graph
# reads the closure like the erasure, so a partial footprint is never exported.
def _run_party_graph(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("party_graph", REPO / "tools" / "party-graph.py")
    pg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pg)
    monkeypatch.setattr(pg, "_ro_token", lambda: "ro")
    monkeypatch.setattr(pg, "proxy_header", lambda: {})
    monkeypatch.setattr(sys, "argv", ["party-graph.py", "p1", "--dump", "json"])
    rc = pg.main()
    return rc, capsys.readouterr()


def test_party_graph_skips_tables_this_estate_never_installed(keap, monkeypatch, capsys):
    _closure_empty(keap, but={"party-contact": [{"slug": "c1", "__id": "c1", "party": "p1"}]})
    keap["unlisted"] |= {"apiary-site", "halyard-project"}
    rc, out = _run_party_graph(monkeypatch, capsys)
    assert rc == 0 and "apiary-site: not installed here" in out.err
    assert "party-contact:c1" in {n["id"] for n in json.loads(out.out)["nodes"]}


@pytest.mark.parametrize("broken", ["404", "garbage", "500", "truncated", "list"])
def test_party_graph_exports_nothing_over_a_table_it_could_not_read(keap, monkeypatch, capsys, broken):
    _closure_empty(keap)
    if broken == "404":
        keap["missing"].add("party-contact")
    elif broken == "garbage":
        keap["rows"]["party-contact"] = b'{"success": true, "data": {}}'
    elif broken == "500":
        keap["failing"].add("party-contact")
    elif broken == "truncated":
        del keap["rows"]["party-contact"]          # one full page, no nextCursor key
    else:
        keap["list"] = "garbage"
    rc, out = _run_party_graph(monkeypatch, capsys)
    assert rc == 2 and out.out == "", f"party-graph exported a footprint over an unread table ({broken})"

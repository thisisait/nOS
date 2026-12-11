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
sys.path.insert(0, str(REPO / "tools"))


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
    state = {"pages": {}, "writes": [], "missing": set(), "urls": []}

    def urlopen(req, timeout=None):
        url, method = req.full_url, req.get_method()
        if method != "GET":
            state["writes"].append((method, url))
            return _Resp(b"{}")
        m = re.fullmatch(r"http://127\.0\.0\.1:8091/agent/v1/tables/([^/?]+)/rows(\?.*)?", url)
        if m and m.group(1) in state["missing"]:
            raise urllib.error.HTTPError(url, 404, "no such table", {}, io.BytesIO(b""))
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
        if re.fullmatch(r"http://127\.0\.0\.1:8091/agent/v1/tables/[^/]+/rows/[^/]+", url):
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

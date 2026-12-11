"""An Art. 15 export that lost the party footprint fails, naming the table.

party-graph refuses (rc 2, nothing on stdout) over a listed table it could not read;
tasks/gdpr-export.yml ran it with failed_when: false, so the bundle silently lacked
digest_party.json. The task's own conditions are evaluated over a real party-graph
run against a fake KEAP; an unlisted (not installed) table stays a clean export.
"""
from __future__ import annotations

import jinja2
import pytest
from test_erasure_refuses_a_truncated_table import _closure_empty, _run_party_graph
from test_erasure_refuses_a_truncated_table import keap  # noqa: F401  (fixture)
from test_gdpr_party_subject import _task

ENV = jinja2.Environment(undefined=jinja2.StrictUndefined)
ENV.filters["bool"] = bool


def _cond(src, reg) -> bool:
    src = src if isinstance(src, list) else [src]
    return all(ENV.compile_expression(str(c))(_party_graph=reg, _export_party=True, _export_confirm=True)
               for c in src)


def _graph(monkeypatch, capsys) -> dict:
    rc, out = _run_party_graph(monkeypatch, capsys)
    return {"rc": rc, "stdout": out.out, "stderr": out.err}


@pytest.mark.parametrize("broken", ["missing", "failing"])   # 404 / 503
def test_a_listed_table_that_will_not_read_fails_the_export_naming_it(keap, monkeypatch, capsys, broken):  # noqa: F811
    _closure_empty(keap)
    keap[broken].add("party-contact")
    reg = _graph(monkeypatch, capsys)
    run = _task("export", "Party subject — digest footprint")
    assert _cond(run["failed_when"], reg), "the export went on without the party footprint"
    assert "party-contact" in reg["stderr"], "the failure must name the table"
    assert not _cond(_task("export", "write footprint")["when"], reg), "a partial digest_party.json"


def test_a_table_not_installed_here_exports_cleanly(keap, monkeypatch, capsys):  # noqa: F811
    _closure_empty(keap)
    keap["unlisted"].add("party-contact")
    reg = _graph(monkeypatch, capsys)
    assert reg["rc"] == 0
    assert not _cond(_task("export", "Party subject — digest footprint")["failed_when"], reg)
    assert _cond(_task("export", "write footprint")["when"], reg)


@pytest.mark.parametrize("rc", [1, 2, 3])
def test_no_rc_but_zero_is_swallowed(rc):
    assert _cond(_task("export", "Party subject — digest footprint")["failed_when"],
                 {"rc": rc, "stdout": "", "stderr": "x"})

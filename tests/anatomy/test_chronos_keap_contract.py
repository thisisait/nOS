"""chronos -> KEAP: the consumer's gate over the producer's bytes.

WHY. chronos's stories reach Iris as two KEAP DataTables. The table definitions
were first copied from the chronos repo, and each side checked only its own
copy, so nothing could go red when the two drifted
(ssot/doctrine/cross-repo-contracts.md §1). Now chronos owns a fixture and
asserts its digest still emits it (chronos-timeline server/digest.contract.test.ts);
this asserts the same bytes, vendored at fixture_pin,
fit both tables and that the sync plans nothing on a second run.
Spec: files/anatomy/contracts/chronos-keap.yml.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib

import pytest
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
SPEC = yaml.safe_load((REPO / "files/anatomy/contracts/chronos-keap.yml").read_text(encoding="utf-8"))
FIXTURE = json.loads((REPO / SPEC["fixture"]).read_text(encoding="utf-8"))
TABLES = {"stories": "chronos-story", "pivots": "chronos-pivot"}


def _columns(table: str) -> dict[str, dict]:
    d = yaml.safe_load((REPO / f"state/keap-tables/{table}.table.yml").read_text(encoding="utf-8"))
    return {c["key"]: c for c in d["schema"]["columns"]}


def test_the_spec_and_the_fixture_are_one_version() -> None:
    assert FIXTURE["contract_version"] == SPEC["contract_version"]


def _dtt():
    spec = importlib.util.spec_from_file_location("chronos_dtt", REPO / "tools/chronos-dtt.py")
    dtt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dtt)
    return dtt


@pytest.mark.parametrize("spoken", [None, SPEC["contract_version"] + 1])
def test_the_mirror_refuses_a_chronos_of_another_contract(spoken, monkeypatch) -> None:
    """The version an estate runs is in its config.yml (microbiome), so the running chronos is asked, not a file."""
    dtt = _dtt()
    assert dtt.CONTRACT_VERSION == SPEC["contract_version"]
    monkeypatch.setattr(dtt, "chronos_rows", lambda: {**FIXTURE, "contract_version": spoken})
    monkeypatch.setattr(dtt, "keap_rows", lambda t: pytest.fail("KEAP was reached"))
    assert dtt.main(["--absorb"]) == 1


def test_the_fixture_is_not_empty() -> None:
    # a gate over no rows passes without checking
    assert FIXTURE["stories"] and FIXTURE["pivots"]
    assert any(s["pivot"] for s in FIXTURE["stories"]) and any(not s["pivot"] for s in FIXTURE["stories"])


@pytest.mark.parametrize("rows", TABLES)
def test_every_row_fits_its_table(rows: str) -> None:
    cols = _columns(TABLES[rows])
    pivots = {p["slug"] for p in FIXTURE["pivots"]}
    for row in FIXTURE[rows]:
        assert set(row) == set(cols), f"{rows} {row.get('slug')}: {sorted(set(row) ^ set(cols))}"
        for key, col in cols.items():
            v, kind = row[key], col["kind"]
            if col.get("required"):
                assert v not in ("", None), f"{rows} {row['slug']}.{key} is required"
            ok = {
                "text": lambda: isinstance(v, str),
                "date": lambda: isinstance(v, int) and not isinstance(v, bool),
                "number": lambda: isinstance(v, (int, float)) and not isinstance(v, bool),
                "select": lambda: isinstance(v, str) and v in col.get("options", []),
                "json": lambda: isinstance(v, list),
                "rowRef": lambda: v == "" or v in pivots,
            }.get(kind, lambda: False)()
            assert ok, f"{rows} {row['slug']}.{key} = {v!r} does not fit kind {kind}"
    assert len({r["slug"] for r in FIXTURE[rows]}) == len(FIXTURE[rows]), "a slug twice"


@pytest.mark.parametrize("table", TABLES.values())
def test_the_topic_options_are_chronos_vocabulary(table: str) -> None:
    assert _columns(table)["topic"]["options"] == FIXTURE["topics"]


def test_a_second_sync_plans_nothing_and_a_gone_row_is_deleted() -> None:
    dtt = _dtt()
    for rows in TABLES:
        want = FIXTURE[rows]
        assert dtt.plan(want, {}) == (want, [])
        have = {r["slug"]: json.loads(json.dumps(r)) for r in want}  # as KEAP returns them: parsed JSON
        assert dtt.plan(want, have) == ([], [])
        assert dtt.plan(want[1:], have) == ([], [want[0]["slug"]])

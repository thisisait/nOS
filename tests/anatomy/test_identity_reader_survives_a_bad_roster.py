"""A broken actor roster is UNKNOWN in tools/identity-status.py, never a traceback.

nos_identity.actors() raises on a name declared twice or an unknown kind (the
roster gate wants that), and the reader called it bare: one duplicate in
nos_actors and the reader died, so every other section went unseen. Readers
exit 0 and say UNKNOWN. Every live source is stubbed: no HTTP, no secrets, no wing.db.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import nos_identity  # noqa: E402


@pytest.fixture
def reader(monkeypatch):
    spec = importlib.util.spec_from_file_location("identity_status_bad_roster", REPO / "tools/identity-status.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "declared_roster", lambda: ([], {}))
    monkeypatch.setattr(mod, "_yaml", lambda path: {})  # SECRETS
    monkeypatch.setattr(mod, "realm_accounts", lambda merged, secrets: {})
    monkeypatch.setattr(mod, "tier_bindings", lambda merged, secrets: None)
    monkeypatch.setattr(mod, "wing_tokens", lambda: ([{"name": "face-bff", "scopes": "wing.read",
                                                        "last_used_at": None}], ""))
    monkeypatch.setattr(mod, "trust_domain", lambda paths=None: ("nos.test", True))
    nos_identity.actors.cache_clear()
    yield mod
    monkeypatch.undo()
    nos_identity.actors.cache_clear()


@pytest.mark.parametrize("extra", [{"conductor": "organ"}, {"stranger": "robot"}, {"a/b": "organ"}],
                         ids=["duplicate", "unknown-kind", "not-a-uri-segment"])
def test_a_bad_roster_prints_unknown_and_exits_zero(reader, monkeypatch, capsys, extra):
    real = nos_identity.default_config()
    monkeypatch.setattr(nos_identity, "default_config",
                        lambda: {**real, "nos_actors": {**real["nos_actors"], **extra}})
    assert reader.main() == 0
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if ln.startswith("? actors"))
    assert "roster unreadable" in line and "UNKNOWN" in line, line
    assert "actor roster UNKNOWN" in out  # the face-bff token row says it cannot tell
    assert "retired or parked" not in out  # an unread roster cannot call face-bff an orphan


def test_a_non_mapping_nos_actors_is_a_value_error(monkeypatch):
    monkeypatch.setattr(nos_identity, "default_config", lambda: {"nos_actors": ["face-bff"]})
    nos_identity.actors.cache_clear()
    try:
        with pytest.raises(ValueError, match="nos_actors"):
            nos_identity.actors()
    finally:
        monkeypatch.undo()
        nos_identity.actors.cache_clear()

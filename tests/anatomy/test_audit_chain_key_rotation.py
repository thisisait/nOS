"""The chain key can be rotated without throwing away the history it signed.

WHY THIS EXISTS. `AuditChain::chainKey()` derives from
`WING_EVENTS_HMAC_SECRET`, so changing that secret used to invalidate every row
ever signed — 140,758 on this estate. A credential that cannot be rotated is
one you keep forever, and on 2026-08-05 that one leaked into a public commit
(a live value pasted into a test fixture). The choice was "rotate and lose the
tamper-evident log" or "keep a published key". Neither is acceptable, so the
third option got built.

THE DESIGN, and it needed no schema change because the seam already existed.
The verifier already walks SEGMENTS and already refuses a segment that does not
start at GENESIS or a recorded anchor. So:

    rotation == start a new segment
    a key change is allowed exactly where a segment change is allowed

Each segment elects the ring member that verifies its FIRST row, and that
member must then verify every remaining row of the segment. A leaked retired
key therefore cannot re-sign a suffix: the forged rows sit mid-segment, where
the elected key is the only one accepted.

WHAT IT DOES NOT DO. The class docblock's threat model is unchanged — an
attacker who can write wing.db and read the CURRENT secret can recompute
everything, anchors included. This restores verifiability across a rotation,
which is what was lost. It does not make a tamper-evident log tamper-proof.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
WING = REPO / "files" / "anatomy" / "wing"
VERIFY = WING / "bin" / "verify-audit-chain.php"

OLD_SECRET = "rotation-test-secret-OLD-0123456789"
NEW_SECRET = "rotation-test-secret-NEW-9876543210"
CHAIN_LABEL = b"wing-events-chain-v1"

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php not installed")

sys.path.insert(0, str(REPO / "files" / "anatomy" / "bone"))


@pytest.fixture(autouse=True)
def _isolate_env():
    keys = ("WING_DB_PATH", "WING_AUDIT_CHAIN_ENABLED",
            "WING_EVENTS_HMAC_SECRET", "WING_EVENTS_HMAC_SECRET_RETIRED",
            "WING_AUDIT_CHAIN_KEY_FILE")
    saved = {k: os.environ.get(k) for k in keys}
    yield
    for k, v in saved.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def _fresh_db(tmp_path) -> pathlib.Path:
    r = subprocess.run(
        ["php", str(WING / "bin" / "init-db.php"), f"--data-dir={tmp_path}"],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, f"init-db failed: {r.stderr}"
    return tmp_path / "wing.db"


def _write_events(db: pathlib.Path, secret: str, count: int, tag: str) -> None:
    """Write through the REAL Bone writer, so the rows are signed the way
    production signs them rather than the way this test imagines."""
    os.environ["WING_DB_PATH"] = str(db)
    os.environ["WING_EVENTS_HMAC_SECRET"] = secret
    os.environ["WING_AUDIT_CHAIN_ENABLED"] = "1"
    import clients.wing as W
    for i in range(count):
        W.insert_event({"ts": f"2026-08-06T0{i}:00:00Z", "type": f"{tag}.{i}",
                        "run_id": f"run-{tag}", "source": "test"})


def _head_hash(db: pathlib.Path) -> str:
    con = sqlite3.connect(str(db))
    try:
        row = con.execute(
            "SELECT row_hash FROM events WHERE row_hash IS NOT NULL "
            "ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        con.close()
    assert row and row[0], "no signed rows to anchor"
    return row[0]


def _record_anchor(db: pathlib.Path, head: str) -> None:
    """What the rotation procedure does: seal the current head as an authorized
    segment start, so the next row may legitimately open a new segment."""
    con = sqlite3.connect(str(db))
    try:
        con.execute("INSERT OR REPLACE INTO audit_chain_meta (k, v) VALUES (?, ?)",
                    (f"chain_segment_anchor_{head}", head))
        con.commit()
    finally:
        con.close()


def _verify(db: pathlib.Path, secret: str, retired: str = "",
            key_file: pathlib.Path | None = None, *args: str) -> subprocess.CompletedProcess:
    return _wing_bin(VERIFY, [f"--db={db}", *args], secret, key_file, retired)


def _wing_bin(script: pathlib.Path, args: list[str], secret: str,
              key_file: pathlib.Path | None, retired: str = "") -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["WING_EVENTS_HMAC_SECRET"] = secret
    env["WING_EVENTS_HMAC_SECRET_RETIRED"] = retired
    env.pop("WING_AUDIT_CHAIN_KEY_FILE", None)
    if key_file is not None:
        env["WING_AUDIT_CHAIN_KEY_FILE"] = str(key_file)
    return subprocess.run(["php", str(script), *args], capture_output=True, text=True, env=env)


def _rotated_db(tmp_path) -> pathlib.Path:
    db = _fresh_db(tmp_path)
    _write_events(db, OLD_SECRET, 3, "before")
    _record_anchor(db, _head_hash(db))
    _write_events(db, NEW_SECRET, 3, "after")
    return db


# ── control ─────────────────────────────────────────────────────────────────

def test_an_unrotated_chain_still_verifies(tmp_path):
    """Counterweight: without this, a verifier hard-wired to fail would satisfy
    every negative case below."""
    db = _fresh_db(tmp_path)
    _write_events(db, OLD_SECRET, 3, "plain")
    result = _verify(db, OLD_SECRET)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"


# ── the property that was missing ───────────────────────────────────────────

def test_history_signed_by_the_retired_key_still_verifies(tmp_path):
    db = _rotated_db(tmp_path)
    result = _verify(db, NEW_SECRET, retired=OLD_SECRET)
    assert result.returncode == 0, (
        "a rotated chain does not verify with the retired key on the ring — "
        f"rotation still destroys the audit history.\n{result.stdout}\n{result.stderr}"
    )


def test_without_the_retired_key_the_old_segment_fails(tmp_path):
    """The measurement that motivated the ring, kept as a test.

    This is what rotating WITHOUT a ring does to 140,758 rows.
    """
    db = _rotated_db(tmp_path)
    result = _verify(db, NEW_SECRET)
    assert result.returncode != 0, (
        "the pre-rotation segment verified under a key that never signed it — "
        "the ring is accepting anything, which is worse than losing history"
    )


# ── the property that makes the ring safe ───────────────────────────────────

def test_a_retired_key_cannot_sign_new_history(tmp_path):
    """A leaked retired key must not let an attacker extend the chain.

    The forged row sits MID-SEGMENT, where the elected key is the only one
    accepted — so the ring buys verifiability of the past without granting the
    old key any authority over the present.
    """
    db = _rotated_db(tmp_path)
    head = _head_hash(db)

    # Craft a row signed with the RETIRED key, chained onto the current head.
    row = {"ts": "2026-08-06T23:00:00Z", "run_id": "forged", "type": "forged.row",
           "playbook": None, "play": None, "task": None, "role": None, "host": None,
           "duration_ms": None, "changed": None, "result_json": None,
           "migration_id": None, "upgrade_id": None, "patch_id": None,
           "coexist_svc": None, "source": "test", "actor_id": None,
           "acted_at": "2026-08-06T23:00:00Z"}
    canon = json.dumps(row, separators=(",", ":"), ensure_ascii=False)
    old_key = hmac.new(OLD_SECRET.encode(), CHAIN_LABEL, hashlib.sha256).hexdigest()
    forged = hmac.new(old_key.encode(), (head + canon).encode(), hashlib.sha256).hexdigest()

    con = sqlite3.connect(str(db))
    try:
        con.execute(
            "INSERT INTO events (ts, run_id, type, source, acted_at, prev_hash, row_hash) "
            "VALUES (?,?,?,?,?,?,?)",
            (row["ts"], row["run_id"], row["type"], row["source"], row["acted_at"],
             head, forged))
        con.commit()
    finally:
        con.close()

    result = _verify(db, NEW_SECRET, retired=OLD_SECRET)
    assert result.returncode != 0, (
        "a row signed with the RETIRED key was accepted mid-segment — the ring "
        "has handed the leaked key authority to write new history"
    )


def test_the_ring_is_ordered_current_first(tmp_path):
    """The writer must never reach for a retired key."""
    env = dict(os.environ)
    env["WING_EVENTS_HMAC_SECRET"] = NEW_SECRET
    env["WING_EVENTS_HMAC_SECRET_RETIRED"] = f"{OLD_SECRET}, {OLD_SECRET}"
    probe = (
        'require "' + str(WING / "app" / "Model" / "AuditChain.php") + '";'
        'echo json_encode(["one" => \\App\\Model\\AuditChain::chainKey(),'
        '"ring" => \\App\\Model\\AuditChain::chainKeys()]);'
    )
    result = subprocess.run(["php", "-r", probe], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["ring"][0] == data["one"], "chainKeys() does not lead with the writer's key"
    # duplicates collapse — a retired list that repeats a value must not grow
    assert len(data["ring"]) == 2, f"ring did not dedupe: {len(data['ring'])} entries"


# ── the re-key boundary (operator ruling 2026-12-11, A2) ────────────────────
#
# After the signed audit.chain_rekey row, legacy keys verify nothing and an anchor
# needs a file-key tag. (d)-(f) are the forgeries that closes (exit 0 on dev); the
# WORM trigger blocks the row_hash UPDATE, so each attack drops it first.

FILE_KEY = hashlib.sha256(b"rotation-file-key").hexdigest()
PURGE = WING / "bin" / "purge-events.php"
BACKFILL = WING / "bin" / "backfill-event-chain.php"
FIELDS = ["ts", "run_id", "type", "playbook", "play", "task", "role", "host",
          "duration_ms", "changed", "result_json", "migration_id", "upgrade_id",
          "patch_id", "coexist_svc", "source", "actor_id", "acted_at"]


def _legacy_key(secret: str = OLD_SECRET) -> str:
    return hmac.new(secret.encode(), CHAIN_LABEL, hashlib.sha256).hexdigest()


def _key_id(key: str) -> str:
    return hmac.new(key.encode(), b"nos-audit-chain-key-id-v1", hashlib.sha256).hexdigest()[:16]


def _sign(key: str, prev: str, row: dict) -> str:
    canon = json.dumps({f: row.get(f) for f in FIELDS}, separators=(",", ":"), ensure_ascii=False)
    return hmac.new(key.encode(), (prev + canon).encode(), hashlib.sha256).hexdigest()


def _rekeyed_db(tmp_path) -> tuple[pathlib.Path, pathlib.Path]:
    """3 legacy rows, then 3 rows written with the key file: on this branch the
    4th row is the boundary, on dev the env is ignored and all six are legacy."""
    db = _fresh_db(tmp_path)
    os.environ.pop("WING_AUDIT_CHAIN_KEY_FILE", None)
    _write_events(db, OLD_SECRET, 3, "legacy")
    kf = tmp_path / "chain.key"
    kf.write_text(FILE_KEY + "\n")
    kf.chmod(0o600)
    os.environ["WING_AUDIT_CHAIN_KEY_FILE"] = str(kf)
    _write_events(db, OLD_SECRET, 3, "keyed")
    os.environ.pop("WING_AUDIT_CHAIN_KEY_FILE")
    return db, kf


def _attack(db: pathlib.Path, *statements: tuple) -> None:
    con = sqlite3.connect(str(db))
    try:
        con.execute("DROP TRIGGER events_worm_update")
        for sql, params in statements:
            con.execute(sql, params)
        con.commit()
    finally:
        con.close()


def _rows(db: pathlib.Path) -> list[dict]:
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM events ORDER BY id")]
    finally:
        con.close()


def test_the_worm_trigger_blocks_the_row_hash_update(tmp_path):
    """Recorded for the commit: the trigger stops the edit, not an attacker who drops it."""
    db, _kf = _rekeyed_db(tmp_path)
    con = sqlite3.connect(str(db))
    try:
        with pytest.raises(sqlite3.Error):
            con.execute("UPDATE events SET row_hash = NULL WHERE id = 5")
    finally:
        con.close()


def test_history_resigned_with_the_legacy_key_breaks_at_the_boundary(tmp_path):
    """(d) An ingest-secret holder rewrites rows 1-2, re-signs them, nulls the old
    head and anchors its hash. The boundary row committed to that head."""
    db, kf = _rekeyed_db(tmp_path)
    rows, key, prev, edits = _rows(db), _legacy_key(), "nos-audit-chain-genesis-v1", []
    for r in rows[:2]:
        r["task"] = "FORGED"
        h = _sign(key, prev, r)
        edits.append(("UPDATE events SET task = ?, prev_hash = ?, row_hash = ? WHERE id = ?",
                      (r["task"], prev, h, r["id"])))
        prev = h
    old_head = rows[2]["row_hash"]
    _attack(db, *edits,
            ("UPDATE events SET row_hash = NULL WHERE id = 3", ()),
            ("INSERT INTO audit_chain_meta (k, v) VALUES (?, ?)", (f"chain_segment_anchor_{old_head}", old_head)))
    result = _verify(db, OLD_SECRET, "", kf)
    assert result.returncode == 2, f"re-signed history verified\n{result.stdout}\n{result.stderr}"


def test_a_db_only_anchor_cannot_reopen_a_segment_after_the_boundary(tmp_path):
    """(e) No key at all: null a post-boundary row, edit it, anchor its old hash."""
    db, kf = _rekeyed_db(tmp_path)
    victim = _rows(db)[-2]
    _attack(db, ("UPDATE events SET row_hash = NULL, task = 'EDITED' WHERE id = ?", (victim["id"],)),
            ("INSERT INTO audit_chain_meta (k, v) VALUES (?, ?)",
             (f"chain_segment_anchor_{victim['row_hash']}", victim["row_hash"])))
    result = _verify(db, OLD_SECRET, "", kf)
    assert result.returncode == 2, f"an unkeyed anchor reopened the chain\n{result.stdout}\n{result.stderr}"


@pytest.mark.parametrize("tagged", [False, True], ids=["forged-anchor", "keyed-anchor"])
def test_a_legacy_signed_row_after_the_boundary_breaks(tmp_path, tagged):
    """(f) A row signed with the ingest-derived key, behind an anchor at the head.
    Even an anchor carrying a valid tag does not re-admit the legacy key."""
    db, kf = _rekeyed_db(tmp_path)
    head = _head_hash(db)
    row = {"ts": "2026-12-11T23:00:00Z", "run_id": "forged", "type": "task_ok", "source": "test"}
    stmts = [("INSERT INTO events (ts, run_id, type, source, prev_hash, row_hash) VALUES (?,?,?,?,?,?)",
              (row["ts"], row["run_id"], row["type"], row["source"], head, _sign(_legacy_key(), head, row))),
             ("INSERT INTO audit_chain_meta (k, v) VALUES (?, ?)", (f"chain_segment_anchor_{head}", head))]
    if tagged:
        tag = hmac.new(FILE_KEY.encode(), f"nos-audit-anchor-v2:{head}".encode(), hashlib.sha256).hexdigest()
        stmts.append(("INSERT INTO audit_chain_meta (k, v) VALUES (?, ?)", (f"chain_anchor_tag_{head}", tag)))
    _attack(db, *stmts)
    result = _verify(db, OLD_SECRET, "", kf)
    assert result.returncode == 2, f"a legacy-signed row extended a re-keyed chain\n{result.stdout}\n{result.stderr}"


def test_an_untouched_rekeyed_chain_verifies_and_names_its_boundary(tmp_path):
    """(g) The counterweight: the honest chain is green, and says where it re-keyed."""
    db, kf = _rekeyed_db(tmp_path)
    result = _verify(db, OLD_SECRET, "", kf, "--json")
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    out = json.loads(result.stdout)
    assert out["boundary_id"] == 4 and out["tail_key_id"] == _key_id(FILE_KEY), out


def test_a_chain_without_a_boundary_verifies_as_before(tmp_path):
    """(g) No key file anywhere: the live shape today, unchanged."""
    db = _fresh_db(tmp_path)
    _write_events(db, OLD_SECRET, 3, "plain")
    result = _verify(db, OLD_SECRET, "", None, "--json")
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    out = json.loads(result.stdout)
    assert out["boundary_id"] is None and out["tail_key_id"] == _key_id(_legacy_key()), out


def test_a_posted_rekey_row_moves_nothing(tmp_path):
    """audit.chain_rekey is a valid POST type; a row of that type the writer signs
    for a caller is an ordinary row, before the boundary and after it."""
    db = _fresh_db(tmp_path)
    os.environ.pop("WING_AUDIT_CHAIN_KEY_FILE", None)
    _write_events(db, OLD_SECRET, 2, "legacy")
    import clients.wing as W
    fake = {"ts": "2026-12-11T00:00:00Z", "run_id": "x", "type": "audit.chain_rekey",
            "result": {"to_key_id": _key_id(FILE_KEY), "old_head_id": 1}}
    W.insert_event(fake)
    kf = tmp_path / "chain.key"
    kf.write_text(FILE_KEY)
    kf.chmod(0o600)
    os.environ["WING_AUDIT_CHAIN_KEY_FILE"] = str(kf)
    _write_events(db, OLD_SECRET, 1, "keyed")
    W.insert_event(fake)
    result = _verify(db, OLD_SECRET, "", kf, "--json")
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert json.loads(result.stdout)["boundary_id"] == 4, result.stdout


def test_retention_purges_across_the_boundary_and_the_chain_still_verifies(tmp_path):
    db = _fresh_db(tmp_path)
    os.environ.pop("WING_AUDIT_CHAIN_KEY_FILE", None)
    os.environ.update(WING_DB_PATH=str(db), WING_EVENTS_HMAC_SECRET=OLD_SECRET, WING_AUDIT_CHAIN_ENABLED="1")
    import clients.wing as W
    for i in range(2):
        W.insert_event({"ts": "2024-01-01T00:00:00Z", "run_id": "r", "type": "task_ok", "task": f"old{i}"})
    kf = tmp_path / "chain.key"
    kf.write_text(FILE_KEY)
    kf.chmod(0o600)
    os.environ["WING_AUDIT_CHAIN_KEY_FILE"] = str(kf)
    W.insert_event({"ts": "2024-01-02T00:00:00Z", "run_id": "r", "type": "task_ok", "task": "old-keyed"})
    for i in range(2):
        W.insert_event({"ts": "2026-12-01T00:00:00Z", "run_id": "r", "type": "task_ok", "task": f"new{i}"})

    blind = _wing_bin(PURGE, [f"--db={db}", "--older-than-days=365"], OLD_SECRET, None)
    assert blind.returncode == 3, "a purge that cannot tag its anchor must refuse on a re-keyed chain"
    p = _wing_bin(PURGE, [f"--db={db}", "--older-than-days=365"], OLD_SECRET, kf)
    assert p.returncode == 0, p.stderr
    assert [r["task"] for r in _rows(db)] == ["new0", "new1"], "the boundary row was not purged"
    result = _verify(db, OLD_SECRET, "", kf, "--json")
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert json.loads(result.stdout)["boundary_id"] == 3


def test_a_chain_off_window_after_the_boundary_reopens_only_with_a_keyed_anchor(tmp_path):
    db, kf = _rekeyed_db(tmp_path)
    os.environ["WING_AUDIT_CHAIN_ENABLED"] = ""
    import clients.wing as W
    W.insert_event({"ts": "2026-12-11T01:00:00Z", "run_id": "r", "type": "task_ok", "task": "unsigned"})
    blind = _wing_bin(BACKFILL, [f"--data-dir={db.parent}"], OLD_SECRET, None)
    assert blind.returncode == 2, "an untagged anchor after the boundary would break the chain"
    b = _wing_bin(BACKFILL, [f"--data-dir={db.parent}"], OLD_SECRET, kf)
    assert b.returncode == 0, b.stderr
    os.environ["WING_AUDIT_CHAIN_KEY_FILE"] = str(kf)
    _write_events(db, OLD_SECRET, 1, "reopened")
    result = _verify(db, OLD_SECRET, "", kf)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"

    # A DB-only attacker reuses that honest tagged anchor: un-sign and edit the
    # last row before the gap, so the restart skips it.
    victim = [r for r in _rows(db) if r["row_hash"]][-2]
    _attack(db, ("UPDATE events SET row_hash = NULL, task = 'EDITED' WHERE id = ?", (victim["id"],)))
    result = _verify(db, OLD_SECRET, "", kf)
    assert result.returncode == 2, f"a tagged anchor let a signed row be un-signed\n{result.stdout}\n{result.stderr}"


def test_retention_that_stops_at_the_boundary_row_still_verifies(tmp_path):
    """The purge kept the rekey row but deleted the old head it commits to."""
    db = _fresh_db(tmp_path)
    os.environ.pop("WING_AUDIT_CHAIN_KEY_FILE", None)
    os.environ.update(WING_DB_PATH=str(db), WING_EVENTS_HMAC_SECRET=OLD_SECRET, WING_AUDIT_CHAIN_ENABLED="1")
    import clients.wing as W
    for i in range(2):
        W.insert_event({"ts": "2024-01-01T00:00:00Z", "run_id": "r", "type": "task_ok", "task": f"old{i}"})
    kf = tmp_path / "chain.key"
    kf.write_text(FILE_KEY)
    kf.chmod(0o600)
    os.environ["WING_AUDIT_CHAIN_KEY_FILE"] = str(kf)
    W.insert_event({"ts": "2026-12-01T00:00:00Z", "run_id": "r", "type": "task_ok", "task": "new"})
    p = _wing_bin(PURGE, [f"--db={db}", "--older-than-days=365"], OLD_SECRET, kf)
    assert p.returncode == 0, p.stderr
    assert [r["type"] for r in _rows(db)] == ["audit.chain_rekey", "task_ok"]
    result = _verify(db, OLD_SECRET, "", kf, "--json")
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert json.loads(result.stdout)["boundary_id"] == 3


# ── IF1 (review of A2-CHAIN): file key -> file key, and the pin ─────────────
# The verifier admits boundaries in order (legacy -> A -> B), each listed in the
# pin beside the key file; a chain whose boundaries disagree with the pin breaks.

NEXT_KEY = hashlib.sha256(b"rotation-file-key-next").hexdigest()


def _rotate_key_file(kf: pathlib.Path) -> None:
    shutil.copy2(kf, str(kf) + ".retired-1")
    kf.write_text(NEXT_KEY + "\n")
    kf.chmod(0o600)


def _write_keyed(db: pathlib.Path, kf: pathlib.Path, count: int, tag: str) -> None:
    os.environ["WING_AUDIT_CHAIN_KEY_FILE"] = str(kf)
    try:
        _write_events(db, OLD_SECRET, count, tag)
    finally:
        os.environ.pop("WING_AUDIT_CHAIN_KEY_FILE")


def test_a_chain_of_boundaries_verifies_in_order(tmp_path):
    """legacy -> A -> B. RED on the A2 base: no writer could move from A to B."""
    db, kf = _rekeyed_db(tmp_path)
    _rotate_key_file(kf)
    _write_keyed(db, kf, 2, "next")
    result = _verify(db, OLD_SECRET, "", kf, "--json")
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    out = json.loads(result.stdout)
    handover = [r for r in _rows(db) if r["type"] == "audit.chain_rekey"][-1]
    assert out["boundary_id"] == handover["id"] and out["tail_key_id"] == _key_id(NEXT_KEY), out

    # Counterweight: once A has handed over, a row A signs is a break.
    head = _head_hash(db)
    row = {"ts": "2026-12-11T23:00:00Z", "run_id": "forged", "type": "task_ok", "source": "test"}
    _attack(db, ("INSERT INTO events (ts, run_id, type, source, prev_hash, row_hash) VALUES (?,?,?,?,?,?)",
                 (row["ts"], row["run_id"], row["type"], row["source"], head, _sign(FILE_KEY, head, row))))
    result = _verify(db, OLD_SECRET, "", kf)
    assert result.returncode == 2, f"the retired file key extended the chain\n{result.stdout}\n{result.stderr}"


def test_retention_and_a_rotation_together_still_verify(tmp_path):
    """The purge tags its anchor with A and deletes the first boundary; after the
    rotation to B the pin says the survivors start under A, and A's tag still counts."""
    db = _fresh_db(tmp_path)
    os.environ.update(WING_DB_PATH=str(db), WING_EVENTS_HMAC_SECRET=OLD_SECRET, WING_AUDIT_CHAIN_ENABLED="1")
    import clients.wing as W
    W.insert_event({"ts": "2024-01-01T00:00:00Z", "run_id": "r", "type": "task_ok", "task": "legacy"})
    kf = tmp_path / "chain.key"
    kf.write_text(FILE_KEY)
    kf.chmod(0o600)
    os.environ["WING_AUDIT_CHAIN_KEY_FILE"] = str(kf)
    for task in ("old-a", "new-a"):
        W.insert_event({"ts": "2024-01-02T00:00:00Z" if task == "old-a" else "2026-12-01T00:00:00Z",
                        "run_id": "r", "type": "task_ok", "task": task})
    p = _wing_bin(PURGE, [f"--db={db}", "--older-than-days=365"], OLD_SECRET, kf)
    assert p.returncode == 0, p.stderr
    _rotate_key_file(kf)
    W.insert_event({"ts": "2026-12-02T00:00:00Z", "run_id": "r", "type": "task_ok", "task": "b"})
    assert [r["task"] or r["type"] for r in _rows(db)] == ["new-a", "audit.chain_rekey", "b"]
    result = _verify(db, OLD_SECRET, "", kf, "--json")
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert json.loads(result.stdout)["tail_key_id"] == _key_id(NEXT_KEY)


def test_a_boundary_the_pin_does_not_hold_breaks(tmp_path):
    """(2) The DB-only attacker removes the boundary and what follows; an older writer
    (no pin check) then crosses again. The chain is self-consistent, the pin is not.
    RED on the A2 base: exit 0."""
    db, kf = _rekeyed_db(tmp_path)
    pin = pathlib.Path(str(kf) + ".pin")
    honest = pin.read_bytes() if pin.exists() else None
    boundary = [r for r in _rows(db) if r["type"] == "audit.chain_rekey"][0]["id"]
    _attack(db, ("DROP TRIGGER events_worm_delete", ()), ("DELETE FROM events WHERE id >= ?", (boundary,)),
            ("DELETE FROM audit_chain_meta WHERE k LIKE 'chain_%'", ()))
    if honest is not None:
        pin.unlink()              # what a writer without the pin check would not have looked at
    _write_keyed(db, kf, 1, "recrossed")
    if honest is not None:
        pin.write_bytes(honest)
        pin.chmod(0o600)
    result = _verify(db, OLD_SECRET, "", kf, "--json")
    assert result.returncode == 2, f"a re-crossed boundary verified against the pin\n{result.stdout}\n{result.stderr}"
    assert "pin" in json.loads(result.stdout)["first_break"]["why"], result.stdout


def test_a_key_file_no_write_has_crossed_to_reads_stale_and_says_why(tmp_path):
    """(3) Between rendering the key file and the first chained write. Exit 2 stays
    (the 2026-08-08 blind spot), but the reason names the step that clears it.
    RED on the A2 base: it blamed a retired key and the Wing plist."""
    db = _fresh_db(tmp_path)
    _write_events(db, OLD_SECRET, 2, "legacy")
    kf = tmp_path / "chain.key"
    kf.write_text(FILE_KEY)
    kf.chmod(0o600)
    result = _verify(db, OLD_SECRET, "", kf, "--json")
    assert result.returncode == 2, result.stdout
    out = json.loads(result.stdout)
    assert "re-key boundary" in out["stale_key"] and _key_id(FILE_KEY) in out["stale_key"], out


def test_a_retired_key_cannot_purge_into_the_era_after_its_handover(tmp_path):
    """A leaked retired key (the usual reason to rotate) plus DB write: delete every row
    through the A->B handover and record a purge anchor tagged with A. A purge under A
    ran while A was current, so it could never have reached past A's own handover."""
    db, kf = _rekeyed_db(tmp_path)
    _rotate_key_file(kf)
    _write_keyed(db, kf, 2, "next")
    handover = [r for r in _rows(db) if r["type"] == "audit.chain_rekey"][-1]
    h = handover["row_hash"]
    tag = hmac.new(FILE_KEY.encode(), f"nos-audit-anchor-v2:{h}".encode(), hashlib.sha256).hexdigest()
    _attack(db, ("DROP TRIGGER events_worm_delete", ()), ("DELETE FROM events WHERE id <= ?", (handover["id"],)),
            ("INSERT OR REPLACE INTO audit_chain_meta (k, v) VALUES ('last_purged_hash', ?)", (h,)),
            ("INSERT OR REPLACE INTO audit_chain_meta (k, v) VALUES ('last_purged_tag', ?)", (tag,)))
    result = _verify(db, OLD_SECRET, "", kf)
    assert result.returncode == 2, f"a retired key's tag reopened the era after it\n{result.stdout}\n{result.stderr}"

    # Counterweight: the same deletion with the anchor tagged by the current key verifies.
    tag = hmac.new(NEXT_KEY.encode(), f"nos-audit-anchor-v2:{h}".encode(), hashlib.sha256).hexdigest()
    con = sqlite3.connect(str(db))
    con.execute("INSERT OR REPLACE INTO audit_chain_meta (k, v) VALUES ('last_purged_tag', ?)", (tag,))
    con.commit()
    con.close()
    result = _verify(db, OLD_SECRET, "", kf)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"


# ── F1 (final review 2026-12-11): the legacy segment below a boundary ───────
# Once the pin shows a boundary, a segment start below it counts only at GENESIS or
# at an anchor a file key tagged, and a restart resumes at the last verified row.
# Both runs exit 0 on the integrate base: the anchor they add is unkeyed.

def _legacy5_db(tmp_path) -> tuple[pathlib.Path, pathlib.Path]:
    """5 legacy rows, then the boundary (id 6) and 2 keyed rows."""
    db = _fresh_db(tmp_path)
    os.environ.pop("WING_AUDIT_CHAIN_KEY_FILE", None)
    _write_events(db, OLD_SECRET, 5, "legacy")
    kf = tmp_path / "chain.key"
    kf.write_text(FILE_KEY + "\n")
    kf.chmod(0o600)
    _write_keyed(db, kf, 2, "keyed")
    return db, kf


def _first_break(db: pathlib.Path, kf: pathlib.Path) -> dict | None:
    result = _verify(db, OLD_SECRET, "", kf, "--json")
    out = json.loads(result.stdout)
    assert (result.returncode == 0) == out["ok"], result.stdout
    return out["first_break"] if result.returncode == 2 else None


def test_the_legacy_prefix_cannot_be_rewritten_behind_an_unkeyed_anchor(tmp_path):
    """(a) An ingest-secret holder re-signs rows 1-3 from GENESIS, un-signs row 4 and
    anchors row 5's prev_hash; row 5 (the head the boundary commits to) is untouched."""
    db, kf = _legacy5_db(tmp_path)
    assert _first_break(db, kf) is None, "the honest chain must verify first"
    rows, key, prev, edits = _rows(db), _legacy_key(), "nos-audit-chain-genesis-v1", []
    for r in rows[:3]:
        r["task"] = "FORGED"
        h = _sign(key, prev, r)
        edits.append(("UPDATE events SET task = ?, prev_hash = ?, row_hash = ? WHERE id = ?",
                      (r["task"], prev, h, r["id"])))
        prev = h
    a = rows[4]["prev_hash"]
    _attack(db, *edits, ("UPDATE events SET row_hash = NULL WHERE id = 4", ()),
            ("INSERT INTO audit_chain_meta (k, v) VALUES (?, ?)", (f"chain_segment_anchor_{a}", a)))
    brk = _first_break(db, kf)
    assert brk and brk["id"] == 5, f"the legacy prefix was rewritten unseen: {brk}"


def test_the_legacy_prefix_cannot_be_dropped_behind_an_unkeyed_anchor(tmp_path):
    """(b) No key at all: delete rows 1-3, un-sign row 4, anchor row 5's prev_hash."""
    db, kf = _legacy5_db(tmp_path)
    a = _rows(db)[4]["prev_hash"]
    _attack(db, ("DROP TRIGGER events_worm_delete", ()), ("DELETE FROM events WHERE id <= 3", ()),
            ("UPDATE events SET row_hash = NULL WHERE id = 4", ()),
            ("INSERT INTO audit_chain_meta (k, v) VALUES (?, ?)", (f"chain_segment_anchor_{a}", a)))
    brk = _first_break(db, kf)
    assert brk and brk["id"] == 5, f"the legacy prefix was dropped unseen: {brk}"


def test_legacy_anchors_and_a_purge_before_the_crossing_still_verify(tmp_path):
    """Counterweight: an honest rotation anchor and retention purge before the crossing.
    The crossing writer tags them, so the stricter legacy segment still verifies."""
    db = _fresh_db(tmp_path)
    os.environ.pop("WING_AUDIT_CHAIN_KEY_FILE", None)
    os.environ.update(WING_DB_PATH=str(db), WING_EVENTS_HMAC_SECRET=OLD_SECRET, WING_AUDIT_CHAIN_ENABLED="1")
    import clients.wing as W
    for i in range(2):
        W.insert_event({"ts": "2024-01-01T00:00:00Z", "run_id": "r", "type": "task_ok", "task": f"old{i}"})
    W.insert_event({"ts": "2026-12-01T00:00:00Z", "run_id": "r", "type": "task_ok", "task": "kept"})
    _record_anchor(db, _head_hash(db))
    os.environ["WING_EVENTS_HMAC_SECRET"] = NEW_SECRET
    W.insert_event({"ts": "2026-12-01T00:00:01Z", "run_id": "r", "type": "task_ok", "task": "rotated"})
    p = _wing_bin(PURGE, [f"--db={db}", "--older-than-days=365"], NEW_SECRET, None, OLD_SECRET)
    assert p.returncode == 0, p.stderr
    kf = tmp_path / "chain.key"
    kf.write_text(FILE_KEY)
    kf.chmod(0o600)
    os.environ["WING_EVENTS_HMAC_SECRET_RETIRED"] = OLD_SECRET
    _write_keyed(db, kf, 1, "keyed")
    result = _verify(db, NEW_SECRET, OLD_SECRET, kf, "--json")
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"


def test_an_unsigned_row_after_the_boundary_breaks_at_that_row(tmp_path):
    """A DB writer appends an unsigned row at the tail. Without a keyed anchor at the
    last verified row it is the break, not the honest write that follows it."""
    db, kf = _legacy5_db(tmp_path)
    _attack(db, ("INSERT INTO events (ts, run_id, type, source) VALUES (?,?,?,?)",
                 ("2026-12-11T23:00:00Z", "forged", "task_ok", "test")))
    forged = _rows(db)[-1]["id"]
    brk = _first_break(db, kf)
    assert brk and brk["id"] == forged, f"an unsigned tail row after the boundary verified: {brk}"
    _write_keyed(db, kf, 1, "honest")
    brk = _first_break(db, kf)
    assert brk and brk["id"] == forged, f"the break is not at the forged row: {brk}"

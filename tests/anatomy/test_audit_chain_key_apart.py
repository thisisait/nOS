"""The chain key lives apart from the ingest secret (operator ruling 2026-12-11, A2).

WHY. Every row was signed with HMAC(WING_EVENTS_HMAC_SECRET, 'wing-events-chain-v1'),
and that secret is the one every event producer holds in order to POST. Holding it
meant being able to re-sign history. With WING_AUDIT_CHAIN_KEY_FILE set, Bone and
Wing sign with a key read from a 0600 file, and the switch is itself a signed
audit.chain_rekey row that commits to the old head.

THE CHECKS. (a) a Bone row signed with the file key does not verify under the
ingest-derived key; (b) the PHP and Python writers cross the boundary byte-identically;
(c) a writer holding a different key, or none it can use, refuses and writes nothing.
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
MODEL = WING / "app" / "Model"
SECRET = "key-apart-test-secret-0123456789"
LEGACY = hmac.new(SECRET.encode(), b"wing-events-chain-v1", hashlib.sha256).hexdigest()
KEY_A = hashlib.sha256(b"chain-key-a").hexdigest()
KEY_B = hashlib.sha256(b"chain-key-b").hexdigest()
FIELDS = ["ts", "run_id", "type", "playbook", "play", "task", "role", "host",
          "duration_ms", "changed", "result_json", "migration_id", "upgrade_id",
          "patch_id", "coexist_svc", "source", "actor_id", "acted_at"]
ENV = ("WING_DB_PATH", "WING_AUDIT_CHAIN_ENABLED", "WING_EVENTS_HMAC_SECRET",
       "WING_EVENTS_HMAC_SECRET_RETIRED", "WING_AUDIT_CHAIN_KEY_FILE")

pytestmark = pytest.mark.skipif(shutil.which("php") is None, reason="php not installed")
sys.path.insert(0, str(REPO / "files" / "anatomy" / "bone"))

# The PHP writer's chained-append seam, driven the way EventRepository drives it.
_PHP_WRITER = r"""<?php declare(strict_types=1);
require getenv('MODEL') . '/UnchainedAuditWrite.php';
require getenv('MODEL') . '/AuditChain.php';
use App\Model\AuditChain;
$row = json_decode(file_get_contents('php://stdin'), true);
$pdo = new PDO('sqlite:' . $argv[1]);
$pdo->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
$pdo->exec('BEGIN IMMEDIATE');
try {
    $key = AuditChain::writerKey();
    if ($key === null) { throw new \App\Model\UnchainedAuditWrite('no usable key'); }
    $prev = AuditChain::appendTail($pdo, $key, $row['ts']);
    $row['prev_hash'] = $prev;
    $row['row_hash'] = AuditChain::rowHash($prev, $row, $key);
    $cols = array_keys($row);
    $pdo->prepare('INSERT INTO events (' . implode(',', $cols) . ') VALUES ('
        . implode(',', array_fill(0, count($cols), '?')) . ')')->execute(array_values($row));
    $pdo->exec('COMMIT');
} catch (\Throwable $e) {
    $pdo->exec('ROLLBACK');
    fwrite(STDERR, get_class($e) . ': ' . $e->getMessage());
    exit(4);
}
"""


@pytest.fixture(autouse=True)
def _isolate_env():
    saved = {k: os.environ.get(k) for k in ENV}
    yield
    for k, v in saved.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def _key_file(tmp_path: pathlib.Path, key: str, name: str) -> pathlib.Path:
    p = tmp_path / name
    p.write_text(key + "\n")
    p.chmod(0o600)
    return p


def _fresh_db(tmp_path: pathlib.Path) -> pathlib.Path:
    r = subprocess.run(["php", str(WING / "bin" / "init-db.php"), f"--data-dir={tmp_path}"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return tmp_path / "wing.db"


def _bone(db: pathlib.Path, key_file: pathlib.Path | None):
    os.environ.update(WING_DB_PATH=str(db), WING_EVENTS_HMAC_SECRET=SECRET,
                      WING_AUDIT_CHAIN_ENABLED="1")
    os.environ.pop("WING_AUDIT_CHAIN_KEY_FILE", None)
    if key_file is not None:
        os.environ["WING_AUDIT_CHAIN_KEY_FILE"] = str(key_file)
    import clients.wing as W
    return W


def _php_write(db: pathlib.Path, key_file: pathlib.Path | None, row: dict, tmp_path) -> subprocess.CompletedProcess:
    harness = tmp_path / "writer.php"
    harness.write_text(_PHP_WRITER)
    env = {k: v for k, v in os.environ.items() if k not in ENV}
    env.update(MODEL=str(MODEL), WING_EVENTS_HMAC_SECRET=SECRET, WING_AUDIT_CHAIN_ENABLED="1")
    if key_file is not None:
        env["WING_AUDIT_CHAIN_KEY_FILE"] = str(key_file)
    return subprocess.run(["php", str(harness), str(db)], input=json.dumps(row),
                          capture_output=True, text=True, env=env)


def _rows(db: pathlib.Path) -> list[dict]:
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM events ORDER BY id")]
    finally:
        con.close()


def _meta(db: pathlib.Path) -> dict:
    con = sqlite3.connect(db)
    try:
        return dict(con.execute("SELECT k, v FROM audit_chain_meta WHERE k LIKE 'chain_%'"))
    finally:
        con.close()


def _signs(key: str, row: dict) -> bool:
    canon = json.dumps({f: row[f] for f in FIELDS}, separators=(",", ":"), ensure_ascii=False)
    return hmac.compare_digest(
        hmac.new(key.encode(), (row["prev_hash"] + canon).encode(), hashlib.sha256).hexdigest(),
        row["row_hash"])


def _event(i: int) -> dict:
    return {"ts": f"2026-12-11T00:00:0{i}Z", "run_id": "r", "type": "task_ok",
            "task": f"t{i}", "source": "test"}


def test_a_bone_row_is_not_signed_by_the_ingest_secret(tmp_path):
    """(a) RED on dev: the env var was ignored and the row verified under HMAC(ingest)."""
    db = _fresh_db(tmp_path)
    _bone(db, None).insert_event(_event(1))
    _bone(db, _key_file(tmp_path, KEY_A, "a.key")).insert_event(_event(2))
    legacy, keyed = _rows(db)[0], _rows(db)[1:]
    assert _signs(LEGACY, legacy), "positive control: the pre-key row is ingest-signed"
    assert [r["type"] for r in keyed] == ["audit.chain_rekey", "task_ok"], keyed
    for r in keyed:
        assert not _signs(LEGACY, r), f"row {r['id']} verifies under the ingest-derived key"
        assert _signs(KEY_A, r), f"row {r['id']} is not signed by the file key"
    result = json.loads(keyed[0]["result_json"])
    assert result["old_head_id"] == legacy["id"] and result["old_head_hash"] == legacy["row_hash"]
    assert keyed[0]["prev_hash"] == legacy["row_hash"]
    assert _meta(db)["chain_rekey_boundary_id"] == str(keyed[0]["id"])


def test_php_and_python_cross_the_boundary_byte_identically(tmp_path):
    """(b) Both writers append the same boundary row and record the same meta."""
    seed = _fresh_db(tmp_path)
    for i in (1, 2):
        _bone(seed, None).insert_event(_event(i))
    py_db, php_db = tmp_path / "py.db", tmp_path / "php.db"
    shutil.copy(seed, py_db)
    shutil.copy(seed, php_db)
    kf = _key_file(tmp_path, KEY_A, "a.key")

    ev = _event(3)
    _bone(py_db, kf).insert_event(ev)
    row = {f: None for f in FIELDS} | {k: ev[k] for k in ("ts", "run_id", "type", "task", "source")}
    r = _php_write(php_db, kf, row, tmp_path)
    assert r.returncode == 0, r.stderr

    strip = lambda rows: [{k: v for k, v in x.items() if k != "created_at"} for x in rows]  # noqa: E731
    assert strip(_rows(py_db)) == strip(_rows(php_db)), "the two writers signed different rows"
    assert _meta(py_db) == _meta(php_db) and "chain_key_id" in _meta(py_db)


def test_a_writer_holding_another_key_refuses_and_writes_nothing(tmp_path):
    """(c) Once the chain is re-keyed, a stale writer must not extend it."""
    db = _fresh_db(tmp_path)
    W = _bone(db, _key_file(tmp_path, KEY_A, "a.key"))
    W.insert_event(_event(1))
    before = _rows(db)
    for key_file in (_key_file(tmp_path, KEY_B, "b.key"), None):   # another file key, then the legacy writer
        W = _bone(db, key_file)
        with pytest.raises(W.WingDBNotReady):
            W.insert_event(_event(2))
    r = _php_write(db, _key_file(tmp_path, KEY_B, "b2.key"),
                   {f: None for f in FIELDS} | {"ts": "2026-12-11T00:00:09Z", "run_id": "r", "type": "task_ok"},
                   tmp_path)
    assert r.returncode == 4 and "UnchainedAuditWrite" in r.stderr, (r.returncode, r.stderr)
    assert _rows(db) == before, "a refused writer still changed the events table"


@pytest.mark.parametrize("damage", ["mode", "content"])
def test_an_unusable_key_file_refuses_instead_of_falling_back(tmp_path, damage):
    """The env names a key file this writer cannot use: falling back to the ingest
    key (or to an unsigned row) would sign history with the wrong key."""
    db = _fresh_db(tmp_path)
    _bone(db, None).insert_event(_event(1))
    kf = _key_file(tmp_path, KEY_A if damage == "mode" else "not-hex", "a.key")
    if damage == "mode":
        kf.chmod(0o644)
    before = _rows(db)
    W = _bone(db, kf)
    with pytest.raises(W.WingDBNotReady):
        W.insert_event(_event(2))
    assert _rows(db) == before

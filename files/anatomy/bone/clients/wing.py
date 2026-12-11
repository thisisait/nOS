"""Wing client for Bone — centralized wing.db access.

Anatomy P0.1b (2026-05-04). Before this refactor Bone had two
independent direct-sqlite hits to wing.db:

  - events.py::insert_event()  — POST callback ingestion
  - main.py /api/v1/events     — paginated read for CLI users

Each instance opened its own connection, with its own copy of the
(eventually drift-prone) WING_DB_PATH default. The CI lint added in
this commit forbids ``sqlite3.connect.*wing\\.db`` anywhere outside
this module so future audit-trail / conductor / agent work can swap
the underlying transport (potentially to HTTP-via-Wing) by editing
ONE file.

Behaviour-equivalent to the pre-refactor state — same SQL, same
result shape, same WingDBNotReady semantics. Architecture change
(Bone → HTTP POST → Wing → SQLite) is a follow-up; scoped out of
P0.1b to keep the change reviewable.
"""
from __future__ import annotations

import glob
import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import stat
from pathlib import Path
from typing import Any

# ── Tamper-evident audit hash-chain (gov P1) ──────────────────────────────
# Python mirror of app/Model/AuditChain.php (Wing is the other writer into the
# same events table; the PHP verifier must recompute Bone-written rows). Byte
# parity of _canonical() vs PHP AuditChain::canonical() is the load-bearing
# invariant, pinned by tests/anatomy/test_audit_chain.py.
_log = logging.getLogger(__name__)

_CHAIN_LABEL = b"wing-events-chain-v1"
_GENESIS = "nos-audit-chain-genesis-v1"
_CANON_FIELDS = [
    "ts", "run_id", "type", "playbook", "play", "task", "role", "host",
    "duration_ms", "changed", "result_json", "migration_id", "upgrade_id",
    "patch_id", "coexist_svc", "source", "actor_id", "acted_at",
]


def _chain_key() -> str | None:
    s = os.getenv("WING_EVENTS_HMAC_SECRET", "")
    if not s:
        return None
    return hmac.new(s.encode(), _CHAIN_LABEL, hashlib.sha256).hexdigest()


# Key apart (operator ruling 2026-12-11, A2): mirror of AuditChain::fileKey /
# keyId / writerKey / appendTail. Same bytes, same refusals.
_KEY_FILE_ENV = "WING_AUDIT_CHAIN_KEY_FILE"
_REKEY_TYPE = "audit.chain_rekey"
_PIN_CEILING = ("pinned beside the key file; a same-uid attacker can rewrite wing.db and the pin "
                "alike (ceiling: nos-user-macos, audit-log-merkle-anchor)")
_HEX64 = re.compile(r"[0-9a-f]{64}")


def _file_key() -> str | None:
    path = os.getenv(_KEY_FILE_ENV, "")
    return _read_key(path) if path else None


def _read_key(path: str) -> str | None:
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o777 != 0o600:
            return None
        k = Path(path).read_bytes().decode("latin-1").strip(" \t\n\r\0\x0b").lower()
    except OSError:
        return None
    return k if _HEX64.fullmatch(k) else None


def _file_ring() -> dict[str, str]:
    """AuditChain::fileRing: the current key file, then its `.retired-*` siblings, by id."""
    path = os.getenv(_KEY_FILE_ENV, "")
    ring: dict[str, str] = {}
    for p in [path, *sorted(glob.glob(glob.escape(path) + ".retired-*"))] if path else []:
        k = _read_key(p)
        if k is not None:
            ring.setdefault(_key_id(k), k)
    return ring


def _pin_path() -> str:
    return os.getenv(_KEY_FILE_ENV, "") + ".pin"


def _read_pin(path: str) -> list[str] | None:
    """AuditChain::readPin: [] when absent, None when unusable."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return []
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o777 != 0o600:
        return None
    lines = [ln for ln in Path(path).read_text(encoding="utf-8").split("\n") if ln]
    try:
        return lines if all(isinstance(json.loads(ln), dict) for ln in lines) else None
    except ValueError:
        return None


def _pin_line(boundary_id: int, row_hash: str, frm: str | None, to: str) -> str:
    return json.dumps({"boundary_id": boundary_id, "row_hash": row_hash,
                       "from_key_id": frm, "to_key_id": to}, separators=(",", ":"))


def _pin_boundary(line: str, have_kid: str, have_boundary: str) -> None:
    """AuditChain::pinBoundary: append only onto a pin that agrees with the meta; never rebuild it."""
    path = _pin_path()
    lines = _read_pin(path)
    if lines is None:
        raise WingDBNotReady(f"refusing to re-key: {path} is not a 0600 file of JSON lines")
    if lines and lines[-1] == line:
        lines.pop()
    last = json.loads(lines[-1]) if lines else None
    agrees = (last is None) if not have_kid else (
        last is not None and last["to_key_id"] == have_kid and str(last["boundary_id"]) == have_boundary)
    if not agrees:
        raise WingDBNotReady(
            f"refusing to re-key: the pin {path} disagrees with wing.db's re-key meta. Either wing.db "
            "was edited, or a write rolled back after pinning; compare the pin's last line with the "
            "audit.chain_rekey rows before removing anything.")
    tmp = path + ".tmp"
    try:
        Path(tmp).unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join([*lines, line]) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as exc:
        raise WingDBNotReady(f"refusing to re-key: could not write the pin {path}: {exc}") from exc


def _key_id(key: str) -> str:
    return hmac.new(key.encode(), b"nos-audit-chain-key-id-v1", hashlib.sha256).hexdigest()[:16]


def _writer_key() -> str | None:
    return _file_key() if os.getenv(_KEY_FILE_ENV) else _chain_key()


def _row_hash(key: str, prev: str, values: dict[str, Any]) -> str:
    return hmac.new(key.encode(), (prev + _canonical(values)).encode(), hashlib.sha256).hexdigest()


def _append_tail(conn: sqlite3.Connection, key: str, ts: str) -> str:
    """Inside BEGIN IMMEDIATE: refuse a stale key, cross a boundary once, return prev."""
    head = conn.execute(
        "SELECT id, row_hash FROM events WHERE row_hash IS NOT NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    prev = head[1] if head else _GENESIS
    kid = _key_id(key)
    meta = dict(conn.execute("SELECT k, v FROM audit_chain_meta "
                             "WHERE k IN ('chain_key_id','chain_rekey_boundary_id')").fetchall())
    have = meta.get("chain_key_id") or ""
    if have and hmac.compare_digest(have, kid):
        return prev
    if not have and not os.getenv(_KEY_FILE_ENV):
        return prev
    if have:
        signer = _file_ring().get(have)
        if signer is None:
            raise WingDBNotReady(
                f"refusing to sign: the audit chain was re-keyed to {have}, this Bone holds {kid} and "
                f"not {have} (a {_KEY_FILE_ENV}.retired-* sibling) to hand it over. Restart Bone so it "
                f"reads {_KEY_FILE_ENV}.")
        frm: str | None = have
    else:
        signer = key
        legacy = _chain_key()
        frm = _key_id(legacy) if legacy else None
    values = {f: None for f in _CANON_FIELDS} | {
        "ts": ts, "acted_at": ts, "run_id": "audit-chain-rekey", "type": _REKEY_TYPE,
        "source": "audit-chain",
        "result_json": json.dumps({
            "from_key_id": frm, "to_key_id": kid,
            "old_head_id": head[0] if head else None, "old_head_hash": prev,
            "ceiling": _PIN_CEILING,
        }, separators=(",", ":")),
    }
    row_hash = _row_hash(signer, prev, values)
    cols = list(values) + ["prev_hash", "row_hash"]
    cur = conn.execute(
        f"INSERT INTO events ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [*values.values(), prev, row_hash])
    _pin_boundary(_pin_line(int(cur.lastrowid or 0), row_hash, frm, kid), have,
                  meta.get("chain_rekey_boundary_id") or "")
    for k, v in (("chain_key_id", kid), ("chain_rekey_boundary_id", str(cur.lastrowid))):
        conn.execute("INSERT INTO audit_chain_meta (k,v) VALUES (?,?) "
                     "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
    if not have:  # the legacy segment's anchors now need this key's tag (AuditChain::appendTail)
        for (h,) in conn.execute("SELECT v FROM audit_chain_meta WHERE (k LIKE 'chain_segment_anchor_%' "
                                 "OR k = 'last_purged_hash') AND v <> '' ORDER BY k").fetchall():
            tag = hmac.new(key.encode(), f"nos-audit-anchor-v2:{h}".encode(), hashlib.sha256).hexdigest()
            conn.execute("INSERT INTO audit_chain_meta (k,v) VALUES (?,?) "
                         "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (f"chain_anchor_tag_{h}", tag))
    _log.warning("audit-chain: re-key boundary at event %s: %s", cur.lastrowid, values["result_json"])
    return row_hash


def _canonical(values: dict[str, Any]) -> str:
    ordered = {f: values.get(f) for f in _CANON_FIELDS}
    return json.dumps(ordered, separators=(",", ":"), ensure_ascii=False)


# Mirror of AuditChain::isIsoTs — same pattern as _canonical vs PHP.
# ponytail: leave the six live malformed rows; chain orders by id.
_ISO_TS = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)


def _require_iso_ts(ts: str) -> None:
    if _ISO_TS.match(ts):
        return
    _log.warning("refusing insert, invalid ts: %s", ts)
    raise ValueError(f"invalid ts: {ts}")


# Default fallback path mirrors files/anatomy/bone/events.py's default
# (post-A2/A3.5 layout). The WING_DB_PATH env var (set by bone.plist)
# wins at runtime; the default just keeps unit tests / local dev
# tolerable.
def _wing_db_path() -> Path:
    return Path(
        os.getenv(
            "WING_DB_PATH",
            os.path.expanduser("~/wing/app/data/wing.db"),
        )
    )


class WingDBNotReady(Exception):
    """Raised when Wing's SQLite DB hasn't been initialised yet.

    Mirrors the exception class the previous events.py exposed —
    callback plugin and route handlers already catch this to translate
    into HTTP 503 so transient pre-init states stay distinguishable
    from real INSERT failures.
    """


def _open() -> sqlite3.Connection:
    db = _wing_db_path()
    if not db.parent.exists() or not db.is_file():
        raise WingDBNotReady(
            f"Wing DB not initialised yet at {db}; "
            "pazny.wing/init-db.php hasn't run on this host"
        )
    return sqlite3.connect(str(db))


def open_connection() -> sqlite3.Connection:
    """Public handle on the single wing.db seam.

    Added for ``bone/ledger.py`` (agentic-loop ledger, ssot/doctrine/
    loop-contract.md §3): the ledger owns three more tables in the
    same database and must NOT grow a second ``sqlite3.connect(... wing.db)``
    — the P0.1b lint in tests/callback/test_bone_insert_event.py forbids it,
    and the point of that lint is that a future transport swap edits ONE file.
    Callers get the raw connection and are expected to install their own
    authorizer / row_factory on top.
    """
    return _open()


def anchor_wal() -> sqlite3.Connection:
    """An idle connection Bone holds for life, so wing.db's -wal/-shm survive.

    Wing's PHP last-close deletes them and `mode=ro` readers (Grafana, tools/)
    then CANTOPEN; NO_CKPT_ON_CLOSE keeps this one's own close from doing it.
    Gate: tests/anatomy/test_wing_db_ro_open_survives_missing_shm.py.
    """
    conn = _open()
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
    conn.execute("SELECT 1 FROM sqlite_master").fetchall()   # creates the sidecars
    return conn


# ── Writes ────────────────────────────────────────────────────────────


def insert_event(payload: dict[str, Any]) -> int:
    """Insert an event row. Returns new row id.

    Column list mirrors files/anatomy/wing/db/schema-extensions.sql
    events table. Field-name mapping notes:

    - payload['result']  → result_json (JSON-encoded if dict)
    - payload['coexistence_service'] → coexist_svc column (verbose
      key name in payload, short column name in schema; intentional)
    - payload['patch_id'] → patch_id (P0.1 fix; was previously
      missing entirely)
    - payload['source'] → source column (Anatomy P1, 2026-05-05).
      Closes CLAUDE.md "Wing /events table schema mismatch" tech debt:
      Bone's POST handler had been accepting `source` in JSON for ages
      but dropping it silently on INSERT. Free-text hint-level
      attribution ("callback" / "operator" / "agent:<name>") complements
      A10 actor_id below.
    - payload['actor_id'] / payload['actor_action_id'] / payload['acted_at']
      → A10 actor audit (2026-05-08). actor_id = Authentik client_id of
      the writer; actor_action_id = UUID grouping events of one logical
      action (e.g. agent_run_start + agent_run_end share one); acted_at =
      wall-clock time of the action (usually = ts). Pre-A10 callbacks
      leave these NULL — backwards compatible.
    """
    # Materialize the STORED values once (int-cast duration_ms to match PHP's
    # (int) so the verifier recomputes byte-identically — a stored float would
    # diverge). The hash, when chained, is computed over exactly these.
    values = {
        "ts": payload["ts"],
        "run_id": payload["run_id"],
        "type": payload["type"],
        "playbook": payload.get("playbook"),
        "play": payload.get("play"),
        "task": payload.get("task"),
        "role": payload.get("role"),
        "host": payload.get("host"),
        "duration_ms": int(payload["duration_ms"]) if payload.get("duration_ms") is not None else None,
        "changed": 1 if payload.get("changed") else (0 if "changed" in payload else None),
        "result_json": json.dumps(payload["result"]) if isinstance(payload.get("result"), dict) else None,
        "migration_id": payload.get("migration_id"),
        "upgrade_id": payload.get("upgrade_id"),
        "patch_id": payload.get("patch_id"),
        "coexist_svc": payload.get("coexistence_service"),
        "source": payload.get("source"),
        "actor_id": payload.get("actor_id"),
        "acted_at": payload.get("acted_at"),
    }
    # TYPE-STABILIZE before hashing (2026-08-19). The hash covers canonical
    # JSON of these values AS THE WRITER HOLDS THEM; the verifier recomputes it
    # from values AS SQLITE HANDS THEM BACK. A TEXT column returns a string, so
    # a writer that hashed an int has signed bytes (`0`) the verifier can never
    # rebuild (`"0"`) — measured live: events row 339176, an agent_tool_result
    # whose result_json arrived as int 0, reported nightly as "content
    # tampered" when nothing was tampered. Every TEXT-column field is cast to
    # str here so write-time bytes and read-back bytes cannot disagree
    # (duration_ms/changed are INTEGER columns and stay ints, same as PHP).
    for _f, _v in values.items():
        if _f not in ("duration_ms", "changed") and _v is not None and not isinstance(_v, str):
            values[_f] = str(_v)
    _require_iso_ts(values["ts"])
    key = _writer_key()
    if os.getenv("WING_AUDIT_CHAIN_ENABLED") == "1" and os.getenv(_KEY_FILE_ENV) and key is None:
        raise WingDBNotReady(f"{_KEY_FILE_ENV} is not a 0600 file of 64 hex characters; "
                             "refusing to write rather than sign with the wrong key")
    chain_on = os.getenv("WING_AUDIT_CHAIN_ENABLED") == "1" and key is not None

    with _open() as conn:
        if chain_on:
            # Serialize the tail read + sign + insert in one write txn so the
            # prev_hash can't race against the PHP writer. BEGIN IMMEDIATE takes
            # the write lock before the tail SELECT.
            conn.execute("BEGIN IMMEDIATE")
            try:
                prev = _append_tail(conn, key, values["ts"])
                row_hash = _row_hash(key, prev, values)
                cur = conn.execute(
                    "INSERT INTO events "
                    "(ts, run_id, type, playbook, play, task, role, host, duration_ms, changed, "
                    "result_json, migration_id, upgrade_id, patch_id, coexist_svc, source, "
                    "actor_id, actor_action_id, acted_at, prev_hash, row_hash) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        values["ts"], values["run_id"], values["type"], values["playbook"],
                        values["play"], values["task"], values["role"], values["host"],
                        values["duration_ms"], values["changed"], values["result_json"],
                        values["migration_id"], values["upgrade_id"], values["patch_id"],
                        values["coexist_svc"], values["source"], values["actor_id"],
                        payload.get("actor_action_id"), values["acted_at"], prev, row_hash,
                    ),
                )
                conn.commit()
                return int(cur.lastrowid or 0)
            except Exception:
                conn.rollback()
                raise

        # Default chain-off path — byte-identical to the pre-feature INSERT
        # (prev_hash/row_hash left NULL by column default).
        cur = conn.execute(
            """
            INSERT INTO events
              (ts, run_id, type, playbook, play, task, role, host,
               duration_ms, changed, result_json,
               migration_id, upgrade_id, patch_id, coexist_svc, source,
               actor_id, actor_action_id, acted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                values["ts"], values["run_id"], values["type"], values["playbook"],
                values["play"], values["task"], values["role"], values["host"],
                values["duration_ms"], values["changed"], values["result_json"],
                values["migration_id"], values["upgrade_id"], values["patch_id"],
                values["coexist_svc"], values["source"], values["actor_id"],
                payload.get("actor_action_id"), values["acted_at"],
            ),
        )
        conn.commit()
        return int(cur.lastrowid or 0)


# ── Reads ─────────────────────────────────────────────────────────────


def query_events(
    *,
    run_id: str | None = None,
    type: str | None = None,
    since: str | None = None,
    migration_id: str | None = None,
    upgrade_id: str | None = None,
    patch_id: str | None = None,
    coexist_svc: str | None = None,
    source: str | None = None,
    actor_id: str | None = None,
    actor_action_id: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Paginated event query. Returns rows as dicts (cursor-style).

    Filters with None are skipped. ``limit`` is clamped to [1, 500].
    SQL is parameterized — every filter goes through ``?`` placeholders.

    Free-text ``source`` filter (Anatomy P1) splits callback-driven from
    operator/agent events at the channel level. ``actor_id`` /
    ``actor_action_id`` (A10, 2026-05-08) provide cryptographic
    attribution: actor_id = Authentik client_id; actor_action_id = UUID
    grouping multi-event logical actions (e.g. agent_run_start +
    agent_run_end of one conductor pulse run share an actor_action_id).
    """
    clauses: list[str] = []
    params: list[Any] = []
    if run_id is not None:
        clauses.append("run_id = ?")
        params.append(run_id)
    if type is not None:
        clauses.append("type = ?")
        params.append(type)
    if since is not None:
        clauses.append("ts >= ?")
        params.append(since)
    if migration_id is not None:
        clauses.append("migration_id = ?")
        params.append(migration_id)
    if upgrade_id is not None:
        clauses.append("upgrade_id = ?")
        params.append(upgrade_id)
    if patch_id is not None:
        clauses.append("patch_id = ?")
        params.append(patch_id)
    if coexist_svc is not None:
        clauses.append("coexist_svc = ?")
        params.append(coexist_svc)
    if source is not None:
        clauses.append("source = ?")
        params.append(source)
    if actor_id is not None:
        clauses.append("actor_id = ?")
        params.append(actor_id)
    if actor_action_id is not None:
        clauses.append("actor_action_id = ?")
        params.append(actor_action_id)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    limit = max(1, min(500, int(limit)))

    with _open() as conn:
        cur = conn.execute(
            "SELECT id, ts, run_id, type, playbook, play, task, role, host, "
            "duration_ms, changed, result_json, migration_id, upgrade_id, "
            "patch_id, coexist_svc, source, actor_id, actor_action_id, acted_at "
            f"FROM events {where} ORDER BY id DESC LIMIT ?",
            (*params, limit),
        )
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


# ── Notifications (Anatomy A9, 2026-05-16) ─────────────────────────────
#
# Mirrors the events shape: insert + query, single-seam access to
# wing.db.notifications. Bone /api/v1/notifications POST inserts here;
# the dispatch worker (Wing CLI bin/dispatch-notifications.php) does the
# per-channel flush directly against wing.db so there's no Bone round-trip
# for ntfy/mail delivery.


def _new_uuid4() -> str:
    """UUID4 — local helper so Bone's only crypto dep stays hmac/random."""
    import uuid
    return str(uuid.uuid4())


_VALID_SEVERITIES = {"critical", "high", "medium", "low", "info"}
_VALID_CHANNELS = {"wing-inbox", "ntfy", "mail"}

# Fallback routing for an origin with NO entry in the aggregator sidecar.
#
# Used to be a flat ["wing-inbox"] for every severity — that's how six
# consecutive nights of `Backup FAILED for 7 source(s)` at severity=high
# reached nobody (2026-07-25..30, all six unread): `~/.nos/backup.sh` posts
# `origin_plugin: "backup"`, but roles/pazny.backup is a host role with no
# plugin manifest, so it matched nothing and silently lost every channel but
# an inbox no one opens. An unresolved origin is the case where we know
# least, so these values mirror what all 56 registered plugins already
# declare — an unrouted HIGH now behaves like a routed HIGH, not worse.
_DEFAULT_CHANNELS_BY_SEVERITY = {
    "critical": ["wing-inbox", "ntfy"],
    "high": ["wing-inbox", "ntfy"],
    "medium": ["wing-inbox"],
    "low": ["wing-inbox"],
    "info": ["wing-inbox"],
}


def _default_channels(severity: str) -> list[str]:
    """Channels for an origin the routing sidecar does not know."""
    return list(_DEFAULT_CHANNELS_BY_SEVERITY.get(severity, ["wing-inbox"]))


def _routing_path() -> Path:
    """Sidecar location for the plugin-aggregator-rendered routing map."""
    return _wing_db_path().parent / "notification-routing.json"


def _load_routing() -> dict[str, dict[str, list[str]]]:
    """Read the routing sidecar produced by wing-base post_compose.

    Returns a dict keyed by plugin slug; missing file = empty map (callers
    fall through to _default_channels(severity)).
    """
    p = _routing_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text())
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    return data.get("entries") or {}


def _lookup_channels(origin_plugin: str | None, origin_agent: str | None, severity: str) -> list[str] | None:
    """Look up channel routing for (origin, severity). Returns None when
    no entry matches — caller falls back to _default_channels(severity),
    which keeps ntfy for critical/high rather than dropping to inbox-only.
    """
    key = None
    if origin_plugin:
        # Match plugin.yml names like "gitleaks" or "wing-base"; aggregator
        # stores both `plugin_name` (e.g. "wing-base") and `slug`
        # (e.g. "wing") — match by whichever the caller passed.
        key = origin_plugin
    elif origin_agent:
        # Agent profiles' notification routing also lands in the routing
        # JSON; aggregator key is the agent name (e.g. "conductor").
        key = origin_agent
    if not key:
        return None
    entries = _load_routing()
    entry = entries.get(key) or entries.get(f"{key}-base")
    if not isinstance(entry, dict):
        return None
    field = f"on_{severity}"
    channels = entry.get(field)
    if not isinstance(channels, list):
        return None
    return [c for c in channels if isinstance(c, str)]


def _lookup_template(origin_plugin: str | None, origin_agent: str | None, name: str) -> dict[str, str] | None:
    """Look up `templates[name]` for the emitter's origin. Returns
    `{"title": "...", "body": "..."}` or None if no match.

    Used by `insert_notification` when the payload carries
    `template: <name>` + `context: <dict>` instead of literal
    `title` + `body`. The two strings get string.Template-rendered
    against `context` at insert time.
    """
    import string
    key = origin_plugin or origin_agent
    if not key:
        return None
    entries = _load_routing()
    entry = entries.get(key) or entries.get(f"{key}-base")
    if not isinstance(entry, dict):
        return None
    templates = entry.get("templates")
    if not isinstance(templates, dict):
        return None
    tpl = templates.get(name)
    if not isinstance(tpl, dict):
        return None
    return tpl


def _render_template_string(s: str, context: dict[str, Any]) -> str:
    """Render `$var` / `${var}` placeholders via string.Template.safe_substitute
    (missing keys remain as the literal `${missing}` rather than raising).
    Returns the rendered string. Returns the input unchanged if `s` is
    falsy."""
    import string
    if not s:
        return s
    return string.Template(s).safe_substitute(context or {})


def insert_notification(payload: dict[str, Any]) -> tuple[int, str]:
    """Insert a notification row. Returns (id, uuid).

    Caller (Bone POST handler) does the HMAC + schema check; this is the
    last-defense whitelist (severity + channels). Title required (either
    literal or via template), body optional.

    Channel resolution order:
      1. Explicit ``channels:`` in payload (always wins)
      2. Aggregator-rendered routing for the emitter's origin_plugin /
         origin_agent + severity (read from notification-routing.json)
      3. _default_channels(severity) — inbox for medium/low/info,
         inbox + ntfy for critical/high (an unrouted alarm must still land)

    Title/body resolution order (2026-05-17):
      1. Explicit ``title`` + ``body`` in payload (literal strings)
      2. ``template: <name>`` + ``context: <dict>`` → resolve via plugin
         manifest's notification.templates.<name> rendered with context
         using string.Template ($var / ${var} syntax). Originating from
         the emitter's plugin/agent (via origin_plugin/origin_agent).
      Either path is acceptable; the second avoids per-emitter title-body
      string-building boilerplate.

    A10 actor audit: actor_id + actor_action_id are stored as-passed.
    source_event_id (soft FK events.id) lets /inbox deep-link the
    originating event row when a notification is event-derived.
    """
    severity = payload.get("severity") or "info"
    if severity not in _VALID_SEVERITIES:
        raise ValueError(f"invalid severity: {severity}")

    # Title/body resolution — literal wins; otherwise resolve from
    # plugin manifest's notification.templates map via origin_plugin /
    # origin_agent + context dict.
    title = payload.get("title")
    body = payload.get("body")
    template_name = payload.get("template")
    if not title and template_name:
        ctx = payload.get("context") or {}
        if not isinstance(ctx, dict):
            raise ValueError("context must be an object")
        tpl = _lookup_template(
            payload.get("origin_plugin"),
            payload.get("origin_agent"),
            template_name,
        )
        if tpl is None:
            raise ValueError(
                f"template {template_name!r} not found in routing sidecar "
                f"for origin_plugin/origin_agent — emitter must either "
                f"supply title+body literally or declare the template in "
                f"the plugin manifest's notification.templates map"
            )
        title = _render_template_string(tpl.get("title", ""), ctx)
        body = _render_template_string(tpl.get("body", ""), ctx)
        # Carry the rendered values back into payload for the INSERT below.
        payload = {**payload, "title": title, "body": body}

    channels = payload.get("channels")
    if channels is None or (isinstance(channels, list) and not channels):
        # Aggregator-fallback: ask the routing sidecar before defaulting.
        routed = _lookup_channels(
            payload.get("origin_plugin"),
            payload.get("origin_agent"),
            severity,
        )
        channels = routed if routed else _default_channels(severity)

    if not isinstance(channels, list) or not channels:
        channels = _default_channels(severity)
    channels = list(dict.fromkeys(channels))  # de-dupe preserving order
    for ch in channels:
        if ch not in _VALID_CHANNELS:
            raise ValueError(f"invalid channel: {ch}")

    title = payload.get("title") or ""
    if not title:
        raise ValueError("title is required")

    metadata = payload.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be an object")

    uuid_ = payload.get("uuid") or _new_uuid4()
    target = payload.get("target_actor_id") or "operator"

    # A successor retires its predecessors (2026-08-23). Opt-in and
    # emitter-declared: with no supersede_key nothing is touched, because only
    # the sender knows whether its new message REPLACES the old one or joins
    # it — two gitleaks findings are two different secrets, two prometheus
    # alerts two different alarms, but two `os-resume` rows are one fact
    # stated twice.
    #
    # SAME TRANSACTION as the insert, deliberately. Retiring first and
    # crashing would empty the inbox of a live class; inserting first and
    # crashing would leave the duplicate this exists to remove. Both halves
    # or neither.
    #
    # The key is the emitter's own: one shared HMAC signs every sender, so a key
    # another emitter reuses must not retire its rows. origin_plugin is that
    # emitter (row batch-1128-review-tail, ruled 1(a)); `IS` matches NULL to NULL.
    supersede_key = payload.get("supersede_key")
    superseded = 0

    with _open() as conn:
        if supersede_key:
            cur0 = conn.execute(
                """
                UPDATE notifications
                   SET superseded_at = datetime('now'), superseded_by = ?
                 WHERE supersede_key = ?
                   AND target_actor_id = ?
                   AND origin_plugin IS ?
                   AND superseded_at IS NULL
                   AND wing_inbox_read_at IS NULL
                """,
                (uuid_, supersede_key, target, payload.get("origin_plugin")),
            )
            superseded = int(cur0.rowcount or 0)
        cur = conn.execute(
            """
            INSERT INTO notifications
              (uuid, severity, title, body,
               actor_id, actor_action_id, target_actor_id,
               origin_plugin, origin_agent, source_event_id,
               channels_json, metadata_json, supersede_key)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uuid_,
                severity,
                title,
                payload.get("body"),
                payload.get("actor_id"),
                payload.get("actor_action_id"),
                target,
                payload.get("origin_plugin"),
                payload.get("origin_agent"),
                int(payload["source_event_id"]) if payload.get("source_event_id") is not None else None,
                json.dumps(channels),
                json.dumps(metadata),
                supersede_key,
            ),
        )
        conn.commit()
        if superseded:
            _log.info("notification %s superseded %d predecessor(s) of class %r",
                      uuid_, superseded, supersede_key)
        return int(cur.lastrowid or 0), uuid_


def query_notifications(
    *,
    target_actor_id: str = "operator",
    severity: str | None = None,
    unread_only: bool = False,
    include_superseded: bool = False,
    since: str | None = None,
    actor_action_id: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Paginated notification query. Same shape as query_events.

    Filters with None/False are skipped. ``limit`` is clamped to [1, 500].
    Parameterized — all filters go through ``?`` placeholders.
    """
    clauses: list[str] = ["target_actor_id = ?"]
    params: list[Any] = [target_actor_id]

    if severity is not None:
        clauses.append("severity = ?")
        params.append(severity)
    if unread_only:
        # Unread means unread WORK. A superseded row's successor already said
        # the newer version of the same thing, so counting it would be the
        # inbox reporting one fact as N — which is what 60 of 76 unread rows
        # were on 2026-08-23. include_superseded=True is the audit view.
        clauses.append("wing_inbox_read_at IS NULL")
        if not include_superseded:
            clauses.append("superseded_at IS NULL")
    if since is not None:
        clauses.append("created_at >= ?")
        params.append(since)
    if actor_action_id is not None:
        clauses.append("actor_action_id = ?")
        params.append(actor_action_id)

    where = f"WHERE {' AND '.join(clauses)}"
    limit = max(1, min(500, int(limit)))

    with _open() as conn:
        cur = conn.execute(
            "SELECT id, uuid, severity, title, body, "
            "actor_id, actor_action_id, target_actor_id, "
            "origin_plugin, origin_agent, source_event_id, "
            "channels_json, wing_inbox_read_at, "
            "supersede_key, superseded_at, superseded_by, "
            "ntfy_dispatched_at, ntfy_error, "
            "mail_dispatched_at, mail_error, "
            "metadata_json, created_at "
            f"FROM notifications {where} ORDER BY id DESC LIMIT ?",
            (*params, limit),
        )
        cols = [c[0] for c in cur.description]
        rows = []
        for raw in cur.fetchall():
            row = dict(zip(cols, raw))
            # Decode JSON columns for convenience.
            try:
                row["channels"] = json.loads(row.pop("channels_json") or "[]")
            except json.JSONDecodeError:
                row["channels"] = []
            try:
                row["metadata"] = json.loads(row.pop("metadata_json") or "{}")
            except json.JSONDecodeError:
                row["metadata"] = {}
            rows.append(row)
        return rows

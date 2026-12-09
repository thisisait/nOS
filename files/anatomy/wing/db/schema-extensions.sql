-- Wing schema extensions for the nOS State & Migration Framework.
-- Applied idempotently by bin/init-db.php after the base schema. Safe to
-- re-run: all statements use CREATE ... IF NOT EXISTS.

-- Events from the Ansible callback plugin (agent 3).
-- NOTE: for already-initialized DBs, bin/init-db.php performs an idempotent
-- ALTER TABLE ADD COLUMN sweep to add patch_id / any future typed ids.
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT NOT NULL,           -- ISO-8601
    run_id        TEXT NOT NULL,
    type          TEXT NOT NULL,
    playbook      TEXT,
    play          TEXT,
    task          TEXT,
    role          TEXT,
    host          TEXT,
    duration_ms   INTEGER,
    changed       INTEGER,                 -- 0/1
    result_json   TEXT,                    -- JSON blob
    migration_id  TEXT,
    upgrade_id    TEXT,
    patch_id      TEXT,
    coexist_svc   TEXT,
    -- source: who wrote this event. Anatomy P1 (2026-05-05) closes the
    -- pre-A8 attribution gap noted in CLAUDE.md "Wing /events table
    -- schema mismatch" tech debt. Bone's POST handler accepted `source`
    -- in JSON but silently dropped it on insert; analysts had to guess
    -- attribution from `task` text prefixes. Common values:
    --   "callback" — Ansible callback plugin (default for playbook runs)
    --   "operator" — manual curl/API hit
    --   "agent:<name>" — A8 conductor + future agent runs (with run id)
    -- Pre-A10 `source` was hint-level free text; A10 (2026-05-08) adds
    -- `actor_id` (Authentik client_id of the writer) + `actor_action_id`
    -- (UUID per logical action — same UUID across multiple events that
    -- belong to one logical operation, e.g. agent_run_start + run_end).
    -- `source` stays as a coarse channel label; `actor_id` is the
    -- cryptographic identity. Pulse runs that span multiple events
    -- emit a stable actor_action_id from pulse-run-agent.sh.
    source        TEXT,
    actor_id          TEXT,                  -- Authentik client_id (operator/agent/plugin)
    actor_action_id   TEXT,                  -- UUID grouping events of one logical action
    acted_at          TEXT,                  -- ISO-8601; usually = ts, kept separate for backfilled rows
    prev_hash     TEXT,                    -- HMAC chain: previous chained row's row_hash (NULL = unsigned legacy/chain-off row)
    row_hash      TEXT,                    -- HMAC chain: HMAC(chainKey, prev_hash || canonical(immutable fields)); see app/Model/AuditChain.php
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_events_run_id    ON events(run_id);
CREATE INDEX IF NOT EXISTS idx_events_ts        ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_type      ON events(type);
CREATE INDEX IF NOT EXISTS idx_events_migration ON events(migration_id);
CREATE INDEX IF NOT EXISTS idx_events_upgrade   ON events(upgrade_id);
-- idx_events_{patch,source,actor_id,actor_action_id} live in bin/init-db.php,
-- beside the ALTER sweeps that add their columns — an index here on a swept-in
-- column aborts this whole script on any pre-existing database (see the
-- notifications scar comment below). Deduplicated 2026-08-23.

-- Audit-chain metadata singleton (k/v). Keys:
--   purge_unlocked              '0'/'1' guard the WORM DELETE trigger checks
--   last_purged_hash / _cutoff  retention boundary (survivor's prev_hash anchor)
--   chain_last_anchor           current tail recorded by backfill-event-chain.php
--   chain_segment_anchor_<hash> a re-enable boundary the verifier accepts
--   last_verify_ok / _at        cached /audit badge verdict (future Pulse job)
CREATE TABLE IF NOT EXISTS audit_chain_meta (
    k  TEXT PRIMARY KEY,
    v  TEXT
);
INSERT OR IGNORE INTO audit_chain_meta (k, v) VALUES ('purge_unlocked', '0');

-- NOTE: idx_events_row_hash + the events WORM triggers (events_worm_update /
-- events_worm_delete) are NOT created here. They reference events.row_hash,
-- but on a PRE-EXISTING wing.db `CREATE TABLE IF NOT EXISTS events` above is a
-- no-op, so row_hash does not exist until bin/init-db.php's ALTER-column sweep
-- adds it. Creating them in this file would therefore fail ("no such column:
-- row_hash") on every existing install. init-db.php creates both the index and
-- the triggers immediately AFTER that sweep, so row_hash is guaranteed present
-- on fresh AND existing DBs. (The contracts artifact still captures them — it
-- is dumped from a fully init-db'd schema.)

-- Migration history mirror. Source of truth lives in ~/.nos/state.yml; this
-- table is a read cache populated via BoxAPI /api/state pushes.
CREATE TABLE IF NOT EXISTS migrations_applied (
    id                TEXT PRIMARY KEY,
    title             TEXT NOT NULL,
    severity          TEXT NOT NULL,
    applied_at        TEXT NOT NULL,
    success           INTEGER NOT NULL,    -- 0/1
    duration_sec      INTEGER,
    steps_applied     INTEGER,
    steps_total       INTEGER,
    rolled_back_from  TEXT,
    event_run_id      TEXT,
    raw_record_json   TEXT                  -- full migration record
);
CREATE INDEX IF NOT EXISTS idx_migrations_applied_at ON migrations_applied(applied_at);
CREATE INDEX IF NOT EXISTS idx_migrations_severity   ON migrations_applied(severity);

-- Upgrade history. Each apply/rollback produces one row.
CREATE TABLE IF NOT EXISTS upgrades_applied (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    service           TEXT NOT NULL,
    recipe_id         TEXT NOT NULL,
    from_version      TEXT,
    to_version        TEXT,
    severity          TEXT,
    applied_at        TEXT NOT NULL,
    success           INTEGER NOT NULL,
    duration_sec      INTEGER,
    rolled_back       INTEGER NOT NULL DEFAULT 0,
    event_run_id      TEXT,
    raw_record_json   TEXT
);
CREATE INDEX IF NOT EXISTS idx_upgrades_service ON upgrades_applied(service);
CREATE INDEX IF NOT EXISTS idx_upgrades_applied_at ON upgrades_applied(applied_at);

-- Coexistence tracks mirror (shape matches ~/.nos/state.yml coexistence block).
CREATE TABLE IF NOT EXISTS coexistence_tracks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    service       TEXT NOT NULL,
    tag           TEXT NOT NULL,
    version       TEXT,
    port          INTEGER,
    data_path     TEXT,
    active        INTEGER NOT NULL DEFAULT 0,
    read_only     INTEGER NOT NULL DEFAULT 0,
    started_at    TEXT,
    cutover_at    TEXT,
    ttl_until     TEXT,
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(service, tag)
);
CREATE INDEX IF NOT EXISTS idx_coexist_service ON coexistence_tracks(service);
CREATE INDEX IF NOT EXISTS idx_coexist_active  ON coexistence_tracks(active);

-- Patch apply history. Each apply/rollback produces one row. Mirrors
-- upgrades_applied so the UI can render a unified "maintenance timeline".
-- Source of truth is ~/.nos/state.yml patches_applied[] populated by the
-- apply-patches engine; this table is a BoxAPI-pushed read cache.
CREATE TABLE IF NOT EXISTS patches_applied (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    patch_id          TEXT NOT NULL,           -- PATCH-NNN (FK to patches.id)
    component_id      TEXT,
    finding_ref       TEXT,
    applied_at        TEXT NOT NULL,
    success           INTEGER NOT NULL,
    duration_sec      INTEGER,
    rolled_back       INTEGER NOT NULL DEFAULT 0,
    event_run_id      TEXT,
    raw_record_json   TEXT
);
CREATE INDEX IF NOT EXISTS idx_patches_applied_patch ON patches_applied(patch_id);
CREATE INDEX IF NOT EXISTS idx_patches_applied_at    ON patches_applied(applied_at);
CREATE INDEX IF NOT EXISTS idx_patches_applied_comp  ON patches_applied(component_id);

-- ── GDPR Article 30 register (Track D, 2026-04-26) ─────────────────────
-- Each row is one entry in the "register of processing activities" required
-- of EU operators by GDPR Art. 30. Wing's /gdpr UI renders these as a CSV-
-- exportable table. Authoritative seed data ships in
-- files/project-wing/db/gdpr-seed.sql; operators add custom processing
-- activities by inserting more rows.
CREATE TABLE IF NOT EXISTS gdpr_processing (
    id                  TEXT PRIMARY KEY,           -- stable slug (auth, telemetry, …)
    name                TEXT NOT NULL,              -- human-readable
    purpose             TEXT NOT NULL,              -- why we process this data
    legal_basis         TEXT NOT NULL,              -- contract | consent | legitimate-interest | …
    data_categories     TEXT NOT NULL,              -- JSON array of names
    data_subjects       TEXT NOT NULL,              -- JSON array (operators, end-users, …)
    retention_days      INTEGER,                    -- NULL = indefinite (justify in notes)
    storage_location    TEXT NOT NULL,              -- where the data physically lives
    transfers_outside_eu INTEGER NOT NULL DEFAULT 0, -- 0/1
    processors          TEXT NOT NULL DEFAULT '[]', -- JSON array of third-party processors
    security_measures   TEXT NOT NULL DEFAULT '[]', -- JSON array of mitigations
    notes               TEXT,                       -- free-form
    active              INTEGER NOT NULL DEFAULT 1, -- 0 = its owner switch is off or nothing serves it here
    served_by           TEXT,                       -- llm-backends rows serving an agent row here (gdpr-records --resolved)
    updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Data Subject Access Request log. CNIL inspections check that DSAR responses
-- are tracked. Each row records an incoming request and its disposition.
CREATE TABLE IF NOT EXISTS gdpr_dsar (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at         TEXT NOT NULL,
    subject_email       TEXT NOT NULL,
    request_type        TEXT NOT NULL,              -- access | rectify | erase | portability | object
    status              TEXT NOT NULL,              -- received | in-progress | completed | rejected
    completed_at        TEXT,
    rejection_reason    TEXT,
    processing_ids      TEXT NOT NULL DEFAULT '[]', -- JSON array of gdpr_processing.id touched
    notes               TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_gdpr_dsar_email  ON gdpr_dsar(subject_email);
CREATE INDEX IF NOT EXISTS idx_gdpr_dsar_status ON gdpr_dsar(status);

-- Personal data breach register (GDPR Art. 33-34). Inspectors expect a log
-- even if zero entries — proves the operator considered the question.
CREATE TABLE IF NOT EXISTS gdpr_breaches (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    detected_at         TEXT NOT NULL,
    notified_supervisor_at TEXT,                    -- 72h deadline tracker
    notified_subjects_at   TEXT,                    -- when "high risk"
    nature              TEXT NOT NULL,              -- short headline
    affected_subjects   INTEGER,
    likely_consequences TEXT,
    measures_taken      TEXT,
    status              TEXT NOT NULL,              -- detected | notified | resolved | non-reportable
    -- Breach-notification engine (gov P1, 2026-05-31): GDPR Art-33/34 + NIS2/ZKB
    -- (NÚKIB) deadline columns. *_due_at are stamped once at file-time by
    -- App\Model\BreachDeadlines; NULL = stage not applicable (risk/scope gate).
    aware_at                   TEXT,                -- ISO-8601 UTC; Art-33 72h anchor ('became aware'); defaults to detected_at
    risk_level                 TEXT NOT NULL DEFAULT 'none',  -- none|low|medium|high (Art-33 gate: !=none; Art-34 gate: ==high)
    data_categories            TEXT,                -- Art-33(3)(a)
    affected_records           INTEGER,             -- Art-33(3)(a) approx record count
    art33_due_at               TEXT,                -- aware_at + 72h (NULL when not reportable)
    art34_due_at               TEXT,                -- report-only marker; never escalated by the scan
    art34_exception            TEXT,                -- NULL | encryption | risk_mitigated | disproportionate_effort (Art-34(3))
    nis2_in_scope              INTEGER NOT NULL DEFAULT 0,    -- 0/1; cyber-incident owes NÚKIB notifications
    nis2_regime                TEXT,                -- higher | lower | critical_infra
    nis2_cross_border          INTEGER NOT NULL DEFAULT 0,
    nis2_intentional_suspected INTEGER NOT NULL DEFAULT 0,
    nis2_early_warning_due_at  TEXT,                -- detected_at + 24h
    nis2_early_warning_done_at TEXT,
    nis2_notification_due_at   TEXT,                -- detected_at + 72h (NÚKIB, distinct from GDPR 72h)
    nis2_notification_done_at  TEXT,
    nis2_final_report_due_at   TEXT,                -- detected_at + 1 month (end-of-month clamped)
    nis2_final_report_done_at  TEXT,
    regulator_ref              TEXT,                -- UOOU/NÚKIB case id returned after filing
    escalated_stages_json      TEXT NOT NULL DEFAULT '[]',  -- de-dup stamp of stages already alerted
    notes               TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_gdpr_breaches_status ON gdpr_breaches(status, detected_at);

-- ── GDPR consent registry (Art. 6(1)(a) + Art. 7) ──────────────────────
-- Each row is ONE consent lifecycle for one (subject, activity): a grant
-- (granted_at set) that may later be withdrawn (withdrawn_at set). Art. 7(1)
-- requires the controller to DEMONSTRATE consent was given; Art. 7(3)
-- requires withdrawal to be as easy as granting and to be recorded. This
-- table is that demonstrable ledger. SCOPE IS Art-6(1)(a)+Art-7 ONLY — this
-- is NOT a data-portability surface (Art-20 lives in a separate backlog,
-- tasks/gdpr-export.yml; do not read portability into this table).
--
-- DECOUPLED from SSO: a row here means "this subject actively consented to
-- this activity" — NOT "this subject logged in via Authentik". SSO
-- enrollment is authentication; consent is a separate, explicit act recorded
-- by record-consent.php (operator/UI/API), never inferred from a login. See
-- nos_app_parser.gate_sso_required (no longer a consent proxy) +
-- nos_app_parser.consent_capture_satisfied.
--
-- processing_id soft-FKs the Art-30 register's id (gdpr_processing.id) so a
-- withdrawal/erasure can be correlated to the activity it covers. NOTE the id
-- shapes that processing_id may hold: the seeded register (db/gdpr-seed.sql)
-- uses bare slugs ('tenant-vault','collab-docs','project-knowledge'); the
-- plugin-derived register (nos_gdpr.records_from_plugins) uses 'svc_<slug>';
-- Tier-2 manifests use 'app_<name>'. processing_id is a free TEXT soft-FK, so
-- any of these is valid; NULL = a cross-cutting consent not tied to one row.
-- lawful_basis is recorded per-row (almost always 'consent' here, but kept
-- explicit so a mis-filed non-consent row is visible, not silent).
--
-- tos_version_hash records WHICH terms text was presented to the subject (a
-- hash, never a secret). It is EVIDENCE OF THE TERMS SHOWN, not proof that the
-- consent act was freely-given / specific / informed / unambiguous
-- (Art-4(11)/Art-7(2)) — those qualities depend on HOW consent was solicited,
-- which this ledger does not itself attest. source records HOW consent arrived
-- (operator | ui | api | import) for the audit trail.
--
-- NO active-consent partial index here: it would reference withdrawn_at, which
-- on a PRE-EXISTING DB does not exist until init-db.php's ALTER sweep adds it
-- (CREATE TABLE IF NOT EXISTS is a no-op on an existing table). init-db.php
-- creates the active-consent partial index immediately AFTER that sweep — same
-- discipline as idx_events_row_hash + the WORM triggers.
CREATE TABLE IF NOT EXISTS gdpr_consent (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_email       TEXT NOT NULL,                    -- the data subject
    processing_id       TEXT,                             -- soft FK gdpr_processing.id; NULL = cross-cutting
    activity            TEXT NOT NULL,                    -- consented-to activity slug (e.g. "marketing-email")
    lawful_basis        TEXT NOT NULL DEFAULT 'consent',  -- Art. 6(1) basis; normally 'consent'
    tos_version_hash    TEXT,                             -- hash of the terms presented (NOT a secret, NOT proof of valid consent)
    source              TEXT NOT NULL DEFAULT 'operator', -- operator | ui | api | import — how consent arrived
    granted_at          TEXT NOT NULL,                    -- ISO-8601; when consent was given
    withdrawn_at        TEXT,                             -- ISO-8601; NULL = still active (Art. 7(3))
    notes               TEXT,                             -- free-form (e.g. UI request id, operator note)
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
-- idx_gdpr_consent_{subject,activity,processing} live in bin/init-db.php,
-- after the gdpr_consent ALTER sweep (same rule as the active-consent
-- partial index, which was born there). Deduplicated 2026-08-23.

-- ============================================================================
-- Pulse — scheduled-job catalog + run history (Anatomy A4, 2026-05-03)
-- ============================================================================
-- pulse_jobs: registered jobs (one row per (plugin_name, job_name)).
-- Owned by plugin loader (files/anatomy/module_utils/load_plugins.py); operators
-- may pause/resume via the Wing UI without touching the playbook.
--
-- Pulse polls /api/v1/pulse_jobs/due (server computes next_fire_at from
-- schedule + jitter) — Pulse itself stays dumb about cron syntax.

CREATE TABLE IF NOT EXISTS pulse_jobs (
    id              TEXT PRIMARY KEY,                 -- e.g. "wing-base:rotate-wing-db-backup"
    plugin_name     TEXT NOT NULL,                    -- owning plugin (FK soft)
    job_name        TEXT NOT NULL,                    -- unique within plugin
    runner          TEXT NOT NULL DEFAULT 'subprocess', -- subprocess | agent (A8)
    command         TEXT NOT NULL,
    args_json       TEXT NOT NULL DEFAULT '[]',       -- JSON array
    env_json        TEXT NOT NULL DEFAULT '{}',       -- JSON map (string→string)
    schedule        TEXT NOT NULL,                    -- cron expression
    jitter_min      INTEGER NOT NULL DEFAULT 0,
    max_runtime_s   INTEGER NOT NULL DEFAULT 300,
    max_concurrent  INTEGER NOT NULL DEFAULT 1,
    -- Exit codes that mean "this job ran correctly AND found something", as a
    -- JSON array. NULL/[] keeps the old rule: anything non-zero is a failure.
    --
    -- MEASURED 2026-08-06: gitleaks:nightly-scan and discovery:contradiction-scan
    -- both exit 1 to say "findings present" — their whole purpose — and Wing
    -- raised a HIGH "job failing" for each. A successful night with findings was
    -- indistinguishable from a broken job at the scheduler layer, which trains
    -- an operator to skim exactly the notifications that carry news.
    -- Vocabulary borrowed from state/judge-sets.yml, which already learned that
    -- exit codes disagree between tools and must be declared, not guessed.
    findings_exit_codes TEXT,
    -- Purpose grouping for the operator-facing catalog (security | compliance |
    -- knowledge | platform | agents | notification). NULL renders as
    -- "uncategorised" and is never silently bucketed — an unclassified job is a
    -- thing to notice, not to hide among the others.
    category        TEXT,
    paused          INTEGER NOT NULL DEFAULT 0,       -- 0/1; manual operator pause
    paused_reason   TEXT,                             -- nullable
    next_fire_at    TEXT,                             -- ISO-8601; computed Wing-side
    last_fired_at   TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    removed_at      TEXT                              -- soft-delete (plugin removal)
);
CREATE INDEX IF NOT EXISTS idx_pulse_jobs_plugin     ON pulse_jobs(plugin_name);
CREATE INDEX IF NOT EXISTS idx_pulse_jobs_due        ON pulse_jobs(paused, next_fire_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_pulse_jobs_name ON pulse_jobs(plugin_name, job_name);

-- pulse_runs: per-execution history. Pulse POSTs run_start (creates row)
-- + run_finish (UPDATE on run_id). Audit-relevant — actor_id-tagged for
-- the per-actor identity work in §11 of the refactor doc.
CREATE TABLE IF NOT EXISTS pulse_runs (
    run_id          TEXT PRIMARY KEY,                 -- UUID4
    job_id          TEXT NOT NULL,                    -- FK soft → pulse_jobs.id
    fired_at        TEXT NOT NULL,                    -- ISO-8601
    finished_at     TEXT,                             -- nullable until finish
    exit_code       INTEGER,                          -- nullable until finish (-9 = SIGKILL/timeout, 127 = no such command)
    duration_ms     INTEGER,                          -- nullable until finish
    stdout_tail     TEXT,                             -- last 2000 chars
    stderr_tail     TEXT,
    actor_id        TEXT,                             -- Authentik client_id of pulse instance
    actor_action_id TEXT,                             -- A10: UUID grouping start/finish events with this run
    acted_at        TEXT,                             -- A10: wall-clock time the action was initiated (usually = fired_at)
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_pulse_runs_job_id            ON pulse_runs(job_id);
CREATE INDEX IF NOT EXISTS idx_pulse_runs_fired_at          ON pulse_runs(fired_at);
-- idx_pulse_runs_actor_action_id lives in bin/init-db.php, after the
-- pulse_runs ALTER sweep that adds the column. Deduplicated 2026-08-23.

-- gitleaks_findings: secret-scanning findings ingested by the gitleaks plugin.
-- Anatomy A7 (2026-05-06). The gitleaks plugin (files/anatomy/plugins/gitleaks/)
-- runs nightly via Pulse (runner=subprocess) and POSTs findings in batch to
-- /api/v1/gitleaks_findings. Wing deduplicates on fingerprint (gitleaks'
-- unique key per commit+file+line+rule); resolved_at is preserved across
-- re-scans. scan_id soft-FK → pulse_runs.run_id (NULL for ad-hoc runs).

CREATE TABLE IF NOT EXISTS gitleaks_findings (
    id            TEXT PRIMARY KEY,             -- UUID4 generated Wing-side
    fingerprint   TEXT NOT NULL,                -- gitleaks key: commit_sha:file:line:rule_id
    rule_id       TEXT NOT NULL,                -- e.g. "generic-api-key", "aws-access-token"
    description   TEXT,                         -- human-readable from gitleaks rule
    secret_masked TEXT,                         -- first 4 + "…" + last 4 (never full secret)
    file_path     TEXT NOT NULL,
    line_start    INTEGER NOT NULL,
    commit_sha    TEXT,                         -- git SHA of introducing commit
    author        TEXT,                         -- git author name/email
    date          TEXT,                         -- ISO-8601 commit date
    severity      TEXT NOT NULL DEFAULT 'high', -- critical|high|medium|low|info
    repo_path     TEXT NOT NULL,                -- absolute path to scanned repo
    scan_id       TEXT,                         -- soft FK → pulse_runs.run_id; NULL = ad-hoc
    resolved_at   TEXT,                         -- NULL = open; set by operator action
    resolved_by   TEXT,                         -- Authentik client_id or free-text note
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_gitleaks_fingerprint ON gitleaks_findings(fingerprint);
CREATE INDEX IF NOT EXISTS idx_gitleaks_rule_id           ON gitleaks_findings(rule_id);
CREATE INDEX IF NOT EXISTS idx_gitleaks_severity          ON gitleaks_findings(severity, resolved_at);
CREATE INDEX IF NOT EXISTS idx_gitleaks_scan_id           ON gitleaks_findings(scan_id);

-- ============================================================================
-- Notifications — operator-attention fanout (Anatomy A9, 2026-05-16)
-- ============================================================================
-- One row per notification. Wing /inbox renders unread rows for the target
-- actor; the dispatch worker (bin/dispatch-notifications.php) reads pending
-- rows where the channel is listed but the *_dispatched_at column is NULL,
-- delivers per channel, and writes back the timestamp.
--
-- Severity routing comes from the originating plugin/agent manifest's
-- `notification:` block; the aggregator (A9.5) precomputes the channel list
-- at emission time so the dispatcher stays dumb. Default for any emission
-- without a manifest mapping is wing-inbox-only (severity-agnostic).
--
-- A10 actor audit: actor_id + actor_action_id mirror events; a single
-- agent_action_id groups the source event (e.g. gitleaks_finding_high) with
-- its derived notification(s) so /audit reconstructs the lineage.

CREATE TABLE IF NOT EXISTS notifications (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid                TEXT NOT NULL UNIQUE,           -- UUID4 minted at insert
    severity            TEXT NOT NULL,                  -- critical|high|medium|low|info
    title               TEXT NOT NULL,                  -- one-line subject (shown in inbox list)
    body                TEXT,                           -- markdown / plain text detail
    actor_id            TEXT,                           -- A10: who emitted (operator / agent:<name> / plugin:<slug>)
    actor_action_id     TEXT,                           -- A10: groups with source event
    target_actor_id     TEXT NOT NULL DEFAULT 'operator', -- whom to notify (Authentik client_id or 'operator')
    origin_plugin       TEXT,                           -- plugin slug if plugin-emitted
    origin_agent        TEXT,                           -- agent name if agent-emitted
    source_event_id     INTEGER,                        -- soft FK events.id for audit deep-link
    channels_json       TEXT NOT NULL DEFAULT '["wing-inbox"]',  -- JSON array: subset of [wing-inbox, ntfy, mail]
    wing_inbox_read_at  TEXT,                           -- NULL = unread; mark-read action sets this
    -- *_dispatched_at means DELIVERED, never merely ATTEMPTED (2026-08-01).
    -- It used to be stamped in BOTH branches of mark_dispatched(), so a failed
    -- send was permanently excluded from fetch_pending (WHERE … IS NULL) and
    -- was indistinguishable in the DB from a delivered one. A momentarily
    -- unreachable ntfy or SMTP host lost the message for good — including the
    -- CRITICAL "GDPR breach OVERDUE" rows — and the failing run's own alarm
    -- self-healed the next minute, because by then the row was stamped.
    -- The attempt counters below are what allows giving up without lying.
    ntfy_dispatched_at  TEXT,                           -- NULL = still pending (only meaningful if "ntfy" in channels)
    ntfy_error          TEXT,
    ntfy_attempts       INTEGER NOT NULL DEFAULT 0,
    mail_dispatched_at  TEXT,
    mail_error          TEXT,
    mail_attempts       INTEGER NOT NULL DEFAULT 0,
    -- A9 daily-digest mail (2026-05-17): when the per-minute worker decides
    -- a row belongs in the digest queue (severity ≤ DISPATCH_MAIL_DIGEST_FLOOR
    -- AND `mail` ∈ channels), it stamps this column with the queue-entry time
    -- and leaves mail_dispatched_at NULL. The daily digest worker batches
    -- every row where mail_digest_window IS NOT NULL AND mail_dispatched_at
    -- IS NULL into ONE summary email and sets mail_dispatched_at for the
    -- whole batch at once. Immediate-dispatch rows (severity > floor) leave
    -- this NULL and get stamped directly.
    mail_digest_window  TEXT,
    metadata_json       TEXT NOT NULL DEFAULT '{}',     -- per-channel hints (ntfy click URL, mail recipients override, ...)
    -- Supersession (2026-08-23). A notification is an EVENT; the inbox was
    -- treating it as a STATE, so 60 of 76 unread rows were repeating classes
    -- whose successor had already made them false — os-resume 27, backup 19,
    -- prometheus-alert-relay 7, security-drift 4, oldest 29 days.
    --
    -- NOT `read`: nobody read them, and stamping wing_inbox_read_at would be
    -- the estate telling itself a lie about a human. This is a third state.
    --
    -- OPT-IN AND EMITTER-DECLARED. supersede_key is written by the sender;
    -- absent, a row is never superseded. Inferring the class from
    -- origin_plugin would be wrong for exactly the emitters that most need
    -- the inbox: two gitleaks findings are about two different secrets, and
    -- two prometheus alerts about two different alarms. Only the sender knows
    -- whether its new message REPLACES the old one or joins it.
    supersede_key       TEXT,                           -- emitter's class id; NULL = never superseded
    superseded_at       TEXT,                           -- when a successor replaced it
    superseded_by       TEXT,                           -- uuid of that successor (audit lineage)
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_notifications_unread       ON notifications(target_actor_id, wing_inbox_read_at);
-- The supersede lookup index is NOT here, deliberately, and this comment is
-- the scar. `CREATE TABLE IF NOT EXISTS` is a no-op on an existing database,
-- so on the live 979 MB one the three supersede columns do not exist when this
-- file runs — they arrive from init-db.php's ALTER sweep AFTERWARDS. An index
-- placed here therefore aborts the whole script with
--     no such column: supersede_key
-- which is what killed a converge on 2026-08-23 at `[pazny.wing] Initialize
-- SQLite schema BEFORE daemon start`. The index lives beside its sweep, in
-- bin/init-db.php, where the columns are guaranteed to exist.
--
-- Gate: tests/anatomy/test_a_successor_retires_its_predecessors.py
--       ::test_no_index_here_depends_on_a_swept_in_column
CREATE INDEX IF NOT EXISTS idx_notifications_severity     ON notifications(severity);
CREATE INDEX IF NOT EXISTS idx_notifications_actor_action ON notifications(actor_action_id);
CREATE INDEX IF NOT EXISTS idx_notifications_created_at   ON notifications(created_at);
CREATE INDEX IF NOT EXISTS idx_notifications_ntfy_pending ON notifications(ntfy_dispatched_at) WHERE ntfy_dispatched_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_notifications_mail_pending ON notifications(mail_dispatched_at) WHERE mail_dispatched_at IS NULL;
-- idx_notifications_mail_digest lives in bin/init-db.php, after the
-- mail_digest_window ALTER sweep — same rule as the supersede index above.
-- Deduplicated 2026-08-23.

-- ============================================================================
-- User invitations (Anatomy A15, 2026-05-17)
-- ============================================================================
-- Operator-issued Authentik invitations with per-invite app + tier metadata.
-- One row per invite minted from Wing's /users/invite UI. The invite is
-- created on the Authentik side via POST /api/v3/stages/invitation/invitations/;
-- the Authentik-side primary-key (UUID) lives in invitation_pk and the
-- shareable URL in invitation_url. fixed_data on the Authentik invitation
-- carries the target_groups list so the enrollment flow's group-bind
-- expression policy can attach the new user to the right RBAC tier(s) +
-- per-tenant scopes during signup.
--
-- target_apps_json + target_groups_json are persisted here separately
-- (rather than only on the Authentik side) so /users/invitations can
-- show an operator-readable audit trail even if the invite was redeemed,
-- expired, or revoked on the Authentik side. actor_id holds the
-- operator's Authentik client_id (from forward-auth headers); A10
-- lineage applies.

CREATE TABLE IF NOT EXISTS user_invitations (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid                TEXT NOT NULL UNIQUE,           -- local UUID4 minted at insert
    invitation_pk       TEXT NOT NULL UNIQUE,           -- Authentik invitation primary key (UUID)
    invitation_url      TEXT NOT NULL,                  -- full https://auth.<tld>/if/flow/.../?itoken=<pk>
    email_hint          TEXT,                           -- optional recipient hint (display only)
    name_hint           TEXT,                           -- optional display name for the invite (UI surface)
    tenant              TEXT NOT NULL DEFAULT 'default',-- multi-tenant slug; one Authentik install can host multiple
    target_groups_json  TEXT NOT NULL DEFAULT '[]',     -- JSON array of Authentik group names (RBAC tier(s))
    target_apps_json    TEXT NOT NULL DEFAULT '[]',     -- JSON array of {slug, role} objects; informational
    expires_at          TEXT NOT NULL,                  -- ISO8601 absolute expiry; Authentik enforces
    single_use          INTEGER NOT NULL DEFAULT 1,     -- mirrors Authentik invitation.single_use
    redeemed_at         TEXT,                           -- NULL until /api/v3 webhook (or operator) marks redeemed
    redeemed_user_pk    TEXT,                           -- Authentik user PK of the redeemer (if known)
    revoked_at          TEXT,                           -- NULL until operator revokes (deletes Authentik side)
    actor_id            TEXT NOT NULL,                  -- A10: operator who issued the invite
    actor_action_id     TEXT,                           -- A10: groups with /events row of the issue action
    metadata_json       TEXT NOT NULL DEFAULT '{}',     -- free-form (e.g. inviter note, source presenter)
    provisioning_json   TEXT NOT NULL DEFAULT '{}',     -- A18 Cesta B: Infisical + Stalwart provisioning result snapshot
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_user_inv_actor       ON user_invitations(actor_id);
CREATE INDEX IF NOT EXISTS idx_user_inv_tenant      ON user_invitations(tenant);
CREATE INDEX IF NOT EXISTS idx_user_inv_expires     ON user_invitations(expires_at) WHERE redeemed_at IS NULL AND revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_user_inv_redeemed    ON user_invitations(redeemed_at);
CREATE INDEX IF NOT EXISTS idx_user_inv_created     ON user_invitations(created_at);

-- ============================================================================
-- AgentKit — AIT runtime (Anatomy A14, 2026-05-07)
-- ============================================================================
-- Five tables for the platform-agnostic, audit-first agent runtime. Every row
-- here corresponds to a real LLM-call lineage: who decided, what they decided,
-- what they did, what came out. Joinable to events.actor_action_id so the
-- A10 actor audit story stays unified across operator + agent + Pulse runs.
--
-- Naming convention (locked by tests/anatomy/test_agentkit_naming.py):
--   * Tables prefixed agent_*
--   * UUIDs in `uuid` columns; integer PKs everywhere for join speed
--   * trace_id / span_id columns are W3C Trace Context (32-hex / 16-hex)
--   * actor_id mirrors events.actor_id; actor_action_id groups all events
--     emitted within one agent session

-- agent_sessions: one row per agent invocation (Pulse-fired, webhook-fired,
-- operator-fired). Mirrors Anthropic Managed Agents `session` semantics but
-- everything stays in wing.db so OpenClaw / future local LLMs slot in.
CREATE TABLE IF NOT EXISTS agent_sessions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid            TEXT NOT NULL UNIQUE,             -- A10 actor_action_id
    agent_name      TEXT NOT NULL,                    -- matches files/anatomy/agents/<name>/
    agent_version   INTEGER NOT NULL,                 -- pinned at session start
    status          TEXT NOT NULL,                    -- pending | running | idle | terminated
    trigger         TEXT NOT NULL,                    -- pulse | webhook | operator
    trigger_id      TEXT,                             -- pulse_run_id or webhook event uuid
    actor_id        TEXT NOT NULL,                    -- 'agent:<name>' for self, else operator
    trace_id        TEXT NOT NULL,                    -- W3C Trace Context (32 hex chars)
    model_uri       TEXT NOT NULL,                    -- e.g. anthropic-claude-opus-4-7
    outcome_id      TEXT,                             -- present iff outcome-driven session
    parent_ref      TEXT,                             -- run that asked for it: a session uuid, or thalamus:<uuid>
    outcome_result  TEXT,                             -- satisfied | needs_revision | max_iterations_reached | indeterminate | failed | interrupted
    -- 1 iff ANY structured output this session was repaired before a consumer
    -- read it — by the deterministic shape parser or by the one format-only
    -- re-ask. Silent repair is a success marker written by the thing that
    -- failed. Swept in by bin/init-db.php for pre-existing DBs.
    output_repaired INTEGER NOT NULL DEFAULT 0,
    -- per-run bounds the starter asked for ({max_calls, wall_clock_s, token_ceiling}, each <= the
    -- estate ceiling); NULL = the estate's. Swept in by bin/init-db.php for pre-existing DBs.
    limits_json     TEXT,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    stop_reason     TEXT,                             -- end_turn | max_tokens | tool_use | error | interrupted
    tokens_input    INTEGER,
    tokens_output   INTEGER,
    tokens_cache_read INTEGER,
    result_json     TEXT,                             -- terminal payload + summary
    error_json      TEXT,                             -- present iff status=terminated with error
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_agent_sessions_agent_name ON agent_sessions(agent_name);
CREATE INDEX IF NOT EXISTS idx_agent_sessions_status     ON agent_sessions(status);
CREATE INDEX IF NOT EXISTS idx_agent_sessions_trigger    ON agent_sessions(trigger, trigger_id);
CREATE INDEX IF NOT EXISTS idx_agent_sessions_started_at ON agent_sessions(started_at);
CREATE INDEX IF NOT EXISTS idx_agent_sessions_trace_id   ON agent_sessions(trace_id);

-- agent_threads: child threads spawned by a coordinator. Solo agents have one
-- thread (the primary); coordinators may spawn multiple. Mirrors Anthropic's
-- session_thread; parent_thread_uuid is null for the primary thread.
CREATE TABLE IF NOT EXISTS agent_threads (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid                TEXT NOT NULL UNIQUE,
    session_uuid        TEXT NOT NULL,
    parent_thread_uuid  TEXT,                         -- null for primary
    agent_name          TEXT NOT NULL,
    agent_version       INTEGER NOT NULL,
    role                TEXT NOT NULL,                -- primary | child
    status              TEXT NOT NULL,                -- pending | running | idle | terminated
    trace_id            TEXT NOT NULL,
    span_id             TEXT NOT NULL,                -- 16 hex chars, parent for all LLM-call spans
    started_at          TEXT NOT NULL,
    ended_at            TEXT,
    stop_reason         TEXT,
    tokens_input        INTEGER,
    tokens_output       INTEGER,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_agent_threads_session ON agent_threads(session_uuid);
CREATE INDEX IF NOT EXISTS idx_agent_threads_parent  ON agent_threads(parent_thread_uuid);
CREATE INDEX IF NOT EXISTS idx_agent_threads_status  ON agent_threads(status);

-- agent_iterations: outcome-driven iteration loop. One row per grader call.
-- Empty for non-outcome sessions. iteration is 0-indexed; max defined by
-- agent.yml::outcomes.max_iterations.
CREATE TABLE IF NOT EXISTS agent_iterations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_uuid    TEXT NOT NULL,
    iteration       INTEGER NOT NULL,                 -- 0-indexed
    grader_result   TEXT NOT NULL,                    -- satisfied | needs_revision | failed
    grader_feedback TEXT,                             -- markdown bullets
    grader_model    TEXT NOT NULL,
    -- The gate-set run that decided this iteration: GateSetVerdict.digest().
    -- 'satisfied' without one is refused by the agent_iterations_satisfied_*
    -- triggers in bin/init-db.php — satisfaction is an oracle's verdict, never
    -- the proposer's opinion of its own work.
    gate_run_id     TEXT,
    duration_ms     INTEGER,
    tokens_input    INTEGER,
    tokens_output   INTEGER,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_iterations    ON agent_iterations(session_uuid, iteration);
CREATE INDEX IF NOT EXISTS idx_agent_iterations_result   ON agent_iterations(grader_result);

-- agent_vaults: per-purpose credential bag. Borrowed from Anthropic Managed
-- Agents pattern, scoped to nOS. Plaintext NEVER stored here — secret_ref
-- is a pointer (Infisical path or env var name) resolved at session-open
-- time by App\AgentKit\Vault\CredentialResolver.
CREATE TABLE IF NOT EXISTS agent_vaults (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid            TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL UNIQUE,             -- e.g. "conductor-default", "code-reviewer-org-acme"
    display_name    TEXT NOT NULL,
    metadata_json   TEXT NOT NULL DEFAULT '{}',
    archived_at     TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS agent_credentials (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    vault_id        INTEGER NOT NULL,
    scope           TEXT NOT NULL,                    -- anthropic-api | mcp-wing | mcp-bone | infisical | …
    display_name    TEXT NOT NULL,
    secret_ref      TEXT NOT NULL,                    -- "env:ANTHROPIC_API_KEY" or "infisical:/wing/anthropic-api"
    expires_at      TEXT,
    archived_at     TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (vault_id) REFERENCES agent_vaults(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_credentials   ON agent_credentials(vault_id, scope);
CREATE INDEX IF NOT EXISTS idx_agent_credentials_scope    ON agent_credentials(scope);

-- agent_subscriptions: outbound webhook receivers. Wing fires HMAC-signed
-- POSTs on agent lifecycle events; subscribers acknowledge with 2xx.
-- Mirrors Anthropic webhooks shape (event.id / event.type / data.id /
-- data.type) so external tooling that supports Anthropic webhooks already
-- understands ours.
CREATE TABLE IF NOT EXISTS agent_subscriptions (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid                    TEXT NOT NULL UNIQUE,
    url                     TEXT NOT NULL,            -- HTTPS only at runtime gate
    event_types             TEXT NOT NULL,            -- comma-separated whitelist
    signing_secret          TEXT NOT NULL,            -- whsec_... 32 random bytes hex
    enabled                 INTEGER NOT NULL DEFAULT 1,
    consecutive_failures    INTEGER NOT NULL DEFAULT 0,
    last_attempted_at       TEXT,
    last_succeeded_at       TEXT,
    disabled_reason         TEXT,
    created_at              TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at              TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_agent_subscriptions_enabled ON agent_subscriptions(enabled);

-- ── Upgrade pipeline (W5-B, 2026-05-26) ─────────────────────────────────────
-- upgrade_recipes: the version-transition catalog, ingested from
-- upgrades/*.yml by bin/ingest-upgrade-recipes.php (offline / deterministic —
-- no upstream calls). Feeds the /upgrades version matrix.
CREATE TABLE IF NOT EXISTS upgrade_recipes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    service       TEXT NOT NULL,
    recipe_id     TEXT NOT NULL,
    from_pattern  TEXT,                     -- from_regex in the recipe
    to_version    TEXT,                     -- the target version
    severity      TEXT,                     -- patch | minor | breaking
    docs_url      TEXT,
    title         TEXT,
    coexistence_supported INTEGER NOT NULL DEFAULT 0,  -- the recipe's coexistence_supported flag (B4b plan-choice option (b) gate)
    reset_json    TEXT,                     -- AUTHORED reset block JSON (scope/estimated_sec/affected_services/...) from upgrades/<svc>.yml, stored verbatim; NOT derived — the engine's resolve_reset derives the floor at apply time. NULL = no authored reset (UI shows 'container' floor). Mirrors coexistence_supported.
    ingested_at   TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (service, recipe_id)
);
CREATE INDEX IF NOT EXISTS idx_upgrade_recipes_service ON upgrade_recipes (service);

-- upgrades_planned: operator/agent-queued upgrades. The upgrade-engine
-- (tasks/upgrade-engine.yml) consumes status='planned' rows ONLY under
-- --tags upgrade (never on a normal run), applies the recipe, then flips the
-- row to 'applied'. planned_by carries the attribution (operator/agent name).
CREATE TABLE IF NOT EXISTS upgrades_planned (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    service       TEXT NOT NULL,
    recipe_id     TEXT NOT NULL,
    target_version TEXT,
    planned_by    TEXT NOT NULL DEFAULT 'operator',
    status        TEXT NOT NULL DEFAULT 'planned',   -- planned | applied | cancelled
    notes         TEXT,
    reset_scope   TEXT,                                 -- resolved reset.scope at plan time (none|container|stack|host_app|host_reboot)
    session_risk  INTEGER NOT NULL DEFAULT 0,           -- derived: reset_scope in {host_app,host_reboot}
    run_mode      TEXT NOT NULL DEFAULT 'attached',     -- attached | detached | stage_then_reboot
    planned_at    TEXT NOT NULL DEFAULT (datetime('now')),
    applied_at    TEXT,
    UNIQUE (service, recipe_id, status)
);
CREATE INDEX IF NOT EXISTS idx_upgrades_planned_status ON upgrades_planned (status);

-- coexistence_planned: operator/agent-queued coexistence provisions (W5-B5).
-- The upgrade-architect agent queues a parallel-track provision for a
-- breaking / whole-new-version upgrade; the consumer applies it ONLY under
-- --tags coexistence (never on a normal run), then flips to 'applied'.
CREATE TABLE IF NOT EXISTS coexistence_planned (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    service       TEXT NOT NULL,
    tag           TEXT NOT NULL DEFAULT 'new',
    target_version TEXT,
    port_offset   INTEGER DEFAULT 10,
    reason        TEXT,
    planned_by    TEXT NOT NULL DEFAULT 'operator',
    status        TEXT NOT NULL DEFAULT 'planned',   -- planned | applied | cancelled
    planned_at    TEXT NOT NULL DEFAULT (datetime('now')),
    applied_at    TEXT,
    UNIQUE (service, tag, status)
);
CREATE INDEX IF NOT EXISTS idx_coexistence_planned_status ON coexistence_planned (status);

-- migrations_authored: the recipe→migration promotion record (agentic
-- upgrade→migration→coexistence epic, Phase B / B1). The hub that joins all
-- three islands — distinct from migrations_applied (the runtime execution
-- mirror); THIS is the authoring/review artifact the migration-author agent
-- writes when it promotes a merged upgrade recipe into a real committed
-- migration record + version bump. `review_status` reaches 'merged' ONLY
-- through the operator's local-forge MR merge (GATE 2) — no agent / Wing API
-- can flip it. The UNIQUE(service, recipe_id, review_status) mirrors
-- upgrades_planned.UNIQUE(service,recipe_id,status) so the repo uses the same
-- delete-prior pattern to flip draft → in_review → merged without a collision.
-- NEW table → lives here (CREATE TABLE IF NOT EXISTS); columns on EXISTING
-- coexistence/upgrade tables go in bin/init-db.php's ALTER sweep instead.
CREATE TABLE IF NOT EXISTS migrations_authored (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid            TEXT NOT NULL UNIQUE,            -- UUID4 == authoring agent_sessions.uuid / actor_action_id
    service         TEXT NOT NULL,                  -- soft FK upgrade_recipes.service
    recipe_id       TEXT NOT NULL,                  -- soft FK upgrade_recipes.recipe_id (the promoted recipe)
    migration_id    TEXT,                           -- files/anatomy/migrations/<ISO>-<slug>.yml id (== filename)
    plan_mode       TEXT NOT NULL DEFAULT 'migration', -- migration | coexist (carried from the plan-choice)
    from_version    TEXT,
    to_version      TEXT,
    severity        TEXT,                           -- patch | minor | breaking | security (mirrors recipe)
    title           TEXT NOT NULL,
    artifact_kind   TEXT NOT NULL DEFAULT 'migration_yaml', -- migration_yaml | recipe_apply_body | role_task
    artifact_path   TEXT,                           -- repo-relative path the MR touches
    forge           TEXT,                           -- gitlab | gitea
    mr_url          TEXT,                           -- LOCAL forge MR/PR URL (NEVER GitHub)
    forge_branch    TEXT,                           -- fix/migration-<svc>-<ts>
    committed_sha   TEXT,                           -- set once review_status=merged
    review_status   TEXT NOT NULL DEFAULT 'draft',  -- draft | in_review | merged | rejected | superseded
    rejected_reason TEXT,
    author_agent    TEXT NOT NULL DEFAULT 'migration-author', -- == actor_id minus "agent:"
    session_uuid    TEXT,                           -- soft FK agent_sessions.uuid (lineage deep-link)
    actor_id        TEXT,                           -- agent:migration-author (or operator on manual promote)
    actor_action_id TEXT,                           -- == session_uuid
    applied_migration_id TEXT,                       -- soft FK migrations_applied.id once it RUNS
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (service, recipe_id, review_status)       -- one live draft/in_review per (svc,recipe); delete-prior to flip
);
CREATE INDEX IF NOT EXISTS idx_mig_authored_service ON migrations_authored (service);
CREATE INDEX IF NOT EXISTS idx_mig_authored_status  ON migrations_authored (review_status);
CREATE INDEX IF NOT EXISTS idx_mig_authored_session ON migrations_authored (session_uuid);

-- ─────────────────────────────────────────────────────────────────────────────
-- agent_questions — the write half of the notification spine (2026-08-08).
--
-- WHY IT EXISTS. A9 fanout is ONE-WAY: an agent can tell the operator
-- something and cannot ask them anything. So an unattended AgentKit run has
-- exactly two options at a decision it is not authorised to make — guess, or
-- die — and neither is what a supervised estate wants. Three independent
-- technology audits (openworker, cloudflare-os, channels-sdk; see the
-- TechNosIdeas table, decision=implement) converged on this same missing
-- organ without being pointed at it.
--
-- THE THREE PROPERTIES THAT ARE THE WHOLE DESIGN, and each is enforced here
-- rather than in the caller:
--
--   RESOLVE-ONCE. A question is answered at most once, ever. Enforced by
--   `UPDATE ... WHERE status='open'` + affected-row count, never by reading
--   then writing — two operators replying at the same moment on two channels
--   is the NORMAL case for this table, not the exotic one.
--
--   FIRST-RESPONDER-WINS. The loser of that race is told so (409 + the answer
--   that won), rather than silently overwriting or silently no-op-ing. A
--   second answer that vanishes is worse than one that is refused.
--
--   ANSWERABLE FROM ANY CHANNEL. `reply_token` authorises answering WITHOUT a
--   Wing session, because the operator is in Telegram at 23:00, not in a
--   browser. It is single-use by construction: the same UPDATE that records
--   the answer is the one that closes the question.
--
-- EXPIRY IS EVALUATED AT ANSWER TIME, not by a sweeper. A sweeper leaves a
-- window in which a question is expired in fact and open in the table, and an
-- answer landing in that window would be accepted against a run that had
-- already given up. The WHERE clause carries the deadline.
--
-- WHAT THIS TABLE DELIBERATELY IS NOT: a ticket queue. It holds decisions a
-- RUNNING agent is blocked on. Durable work items belong in the KEAP roadmap
-- table, human support belongs in FreeScout, and conflating any two of those
-- three is how an estate ends up with a seventh place work hides.
CREATE TABLE IF NOT EXISTS agent_questions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid            TEXT NOT NULL UNIQUE,             -- public id, safe to put in a URL
    session_uuid    TEXT,                             -- soft FK agent_sessions.uuid; NULL = asked outside a session
    agent_name      TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'approval', -- approval | question | choice
    prompt          TEXT NOT NULL,                    -- what the operator is being asked
    context_json    TEXT,                             -- what the agent was doing; rendered, never executed
    options_json    TEXT,                             -- choice: the allowed answers. NULL = free text
    severity        TEXT NOT NULL DEFAULT 'medium',   -- A9 severities; drives the notification floor
    -- The token is stored HASHED. A questions list is readable by any Tier-1
    -- caller, and a plaintext token in a list is a bearer credential handed to
    -- every reader of that list.
    reply_token_sha TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open',     -- open | answered | expired | cancelled
    answer          TEXT,                             -- NULL until answered
    answered_by     TEXT,                             -- operator identity, or 'channel:telegram'
    answered_via    TEXT,                             -- face | medulla | wing | token (never a ruling)
    answered_at     TEXT,
    expires_at      TEXT,                             -- NULL = no deadline; else ISO-8601 UTC
    default_on_expiry TEXT,                           -- what the agent should assume if nobody answers
    actor_id        TEXT,                             -- agent:<name>
    actor_action_id TEXT,                             -- == session_uuid; A10 lineage
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Intents (row wing-apply-through-medulla, rulings 2026-11-11/13/14): an operator's apply that Wing
-- FILES and the medulla EXECUTES under its own Bone token, so Wing never holds an apply scope. The
-- RESOLUTION table, like agent_questions: picked_at and outcome_at are each set once by a conditional
-- UPDATE (IntentRepository); events (intent_filed, intent_executed) are the lineage. Only Wing writes
-- it: the medulla asks to pick and reports the outcome over the wing.intents door.
CREATE TABLE IF NOT EXISTS intents (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid         TEXT NOT NULL UNIQUE,
    verb         TEXT NOT NULL CHECK (verb IN ('upgrade.apply')),
    target_json  TEXT NOT NULL,                       -- {service, recipe}
    dry_run      INTEGER NOT NULL DEFAULT 1 CHECK (dry_run IN (0, 1)),
    actor_id     TEXT NOT NULL,                       -- the person Wing identified (getActorId)
    tier         INTEGER NOT NULL,
    filed_at     TEXT NOT NULL,
    picked_at    TEXT,
    picked_by    TEXT,                                -- the token that won the pick
    outcome_rc   INTEGER,
    outcome_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_intents_due ON intents(picked_at, id);
CREATE INDEX IF NOT EXISTS idx_agent_questions_status  ON agent_questions (status, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_questions_session ON agent_questions (session_uuid);
CREATE INDEX IF NOT EXISTS idx_agent_questions_expiry  ON agent_questions (status, expires_at);

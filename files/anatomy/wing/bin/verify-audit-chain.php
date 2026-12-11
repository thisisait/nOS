#!/usr/bin/env php
<?php

declare(strict_types=1);

/**
 * Wing — verify the tamper-evident audit hash-chain over wing.db `events`.
 *
 * Usage:
 *   php bin/verify-audit-chain.php --db=<path> [--json]
 *
 * Exit codes: 0 chain intact · 1 bad args · 2 chain BROKEN · 3 DB/secret error.
 *
 * Reuses App\Model\AuditChain verbatim (same canonicalization the writer signs
 * with) so writer + verifier can never drift. Segment-aware: tolerates an
 * unsigned (NULL row_hash) run — legacy prefix or a chain-off maintenance
 * window — and resumes at a row whose prev_hash is GENESIS, a recorded
 * re-enable anchor, or the retention-purge survivor boundary.
 */

require __DIR__ . '/../app/Model/AuditChain.php';

$db = null;
$json = false;
$writeVerdict = false;
foreach ($argv as $a) {
    if (str_starts_with($a, '--db=')) {
        $db = substr($a, 5);
    } elseif ($a === '--json') {
        $json = true;
    } elseif ($a === '--write-verdict') {
        $writeVerdict = true;
    }
}
if ($db === null || $db === '') {
    fwrite(STDERR, "Usage: php bin/verify-audit-chain.php --db=<path> [--json]\n");
    exit(1);
}
if (!is_file($db)) {
    fwrite(STDERR, "DB not found: {$db}\n");
    exit(3);
}
// The key RING, not one key (2026-08-06). Current first, then retired. A
// segment is verified by whichever ring member matches its FIRST row, and that
// member must then verify every remaining row of the segment — so a key change
// is possible only where a new segment is possible, i.e. at a recorded anchor.
// Without that constraint a leaked retired key could re-sign a suffix.
//
// KEY APART (A2, 2026-12-11): the file key leads the ring (so the stale-tail check
// uses it) but enters only at a signed audit.chain_rekey row committing to the old
// head. After it legacy keys verify nothing; only a tagged anchor reopens a segment.
$fileKey = \App\Model\AuditChain::fileKey();
$legacyRing = \App\Model\AuditChain::chainKeys();
$keyRing = $fileKey === null ? $legacyRing : array_merge([$fileKey], $legacyRing);
if ($keyRing === []) {
    fwrite(STDERR, "WING_EVENTS_HMAC_SECRET not set\n");
    exit(3);
}
$key = $keyRing[0];

$s = new SQLite3($db, SQLITE3_OPEN_READONLY);
$s->enableExceptions(true);

$boundaryMeta = $s->querySingle("SELECT v FROM audit_chain_meta WHERE k='chain_rekey_boundary_id'");
$boundaryMeta = ($boundaryMeta === null || $boundaryMeta === '') ? null : (int) $boundaryMeta;
if ($boundaryMeta !== null && $fileKey === null) {
    fwrite(STDERR, "the chain was re-keyed at event {$boundaryMeta} but WING_AUDIT_CHAIN_KEY_FILE "
        . "is not a usable key file here\n");
    exit(3);
}
// Retention may have purged the boundary row itself; every survivor is then post-boundary.
$minId = $s->querySingle('SELECT MIN(id) FROM events');
$crossed = $boundaryMeta !== null && $minId !== null && (int) $minId > $boundaryMeta;
$boundaryId = $crossed ? $boundaryMeta : null;
if ($crossed) {
    $key = $fileKey;
}
$keyedAnchors = [];
if ($fileKey !== null) {
    $tags = [];
    $tr = $s->query("SELECT k, v FROM audit_chain_meta WHERE k LIKE 'chain_anchor_tag_%' OR k IN ('last_purged_hash','last_purged_tag')");
    while ($t = $tr->fetchArray(SQLITE3_ASSOC)) {
        $tags[(string) $t['k']] = (string) $t['v'];
    }
    if (isset($tags['last_purged_hash'], $tags['last_purged_tag'])) {
        $tags['chain_anchor_tag_' . $tags['last_purged_hash']] = $tags['last_purged_tag'];
    }
    foreach ($tags as $k => $tag) {
        if (str_starts_with($k, 'chain_anchor_tag_')) {
            $h = substr($k, strlen('chain_anchor_tag_'));
            if (hash_equals(\App\Model\AuditChain::anchorTag($fileKey, $h), $tag)) {
                $keyedAnchors[$h] = true;
            }
        }
    }
}

// Authorized segment-start hashes: GENESIS, every recorded re-enable anchor,
// and the retention purge survivor boundary.
$anchors = [\App\Model\AuditChain::GENESIS => true];
$lastPurged = $s->querySingle("SELECT v FROM audit_chain_meta WHERE k='last_purged_hash'");
if ($lastPurged) {
    $anchors[(string) $lastPurged] = true;
}
$ar = $s->query("SELECT v FROM audit_chain_meta WHERE k LIKE 'chain_segment_anchor_%'");
while ($a = $ar->fetchArray(SQLITE3_ASSOC)) {
    if (!empty($a['v'])) {
        $anchors[(string) $a['v']] = true;
    }
}

$res = $s->query('SELECT * FROM events ORDER BY id ASC');
$prev = null;
$lastHash = null;   // the last row that verified; an unsigned row does not clear it
$segmentOpen = false;
$checked = 0;
$typeCoerced = 0;   // rows verified only via the strict int-retype retry below
$skipped = 0;
$break = null;
while ($row = $res->fetchArray(SQLITE3_ASSOC)) {
    if ($row['row_hash'] === null) {     // unsigned: legacy prefix or chain-off window
        $segmentOpen = false;
        $prev = null;
        $skipped++;
        continue;
    }
    // A key may be re-elected at exactly two places: the first row of a
    // segment, and any row whose prev_hash is a recorded anchor.
    //
    // THE SECOND CLAUSE IS LOAD-BEARING and the first draft omitted it. A
    // rotation on a LIVE chain produces no gap — the next row's prev_hash is
    // simply the sealed head — so `!$segmentOpen` never fires again and the
    // ring was never consulted. Measured: the very first post-rotation row
    // failed as "content tampered". An anchor is the authorization to change
    // keys; whether a row happens to also start a segment is incidental.
    $atAnchor = $crossed
        ? isset($keyedAnchors[(string) $row['prev_hash']])
        : isset($anchors[(string) $row['prev_hash']]);
    if (!$segmentOpen) {                  // first chained row of a (possibly new) segment
        if (!$atAnchor) {
            $break = ['id' => $row['id'], 'why' => $crossed
                ? 'segment start after the re-key boundary has no keyed anchor'
                : 'segment start prev_hash neither genesis nor recorded anchor'];
            break;
        }
        // After the boundary a restart must resume at the last row that verified:
        // a tagged anchor is no licence to un-sign the rows before it.
        if ($crossed && $lastHash !== null && $row['prev_hash'] !== $lastHash) {
            $break = ['id' => $row['id'], 'why' => 'segment restart after the re-key boundary skips signed rows'];
            break;
        }
        $prev = (string) $row['prev_hash'];
        $segmentOpen = true;
    }
    // The boundary: a rekey row the FILE key signs. A row of that type any
    // other key signs (a POSTed one) is an ordinary row and moves nothing.
    if (!$crossed && $fileKey !== null && $row['type'] === \App\Model\AuditChain::REKEY_TYPE
        && hash_equals(\App\Model\AuditChain::rowHash((string) $prev, $row, $fileKey), (string) $row['row_hash'])) {
        $r = json_decode((string) $row['result_json'], true);
        $oldId = is_array($r) ? ($r['old_head_id'] ?? null) : null;
        $oldHash = $oldId === null ? \App\Model\AuditChain::GENESIS
            : $s->querySingle('SELECT row_hash FROM events WHERE id = ' . (int) $oldId);
        if ($oldHash === null && (int) $minId > (int) $oldId && isset($keyedAnchors[$r['old_head_hash'] ?? ''])) {
            $oldHash = $r['old_head_hash'];   // retention purged the old head and tagged its hash
        }
        $why = match (true) {
            !is_array($r) || ($r['to_key_id'] ?? null) !== \App\Model\AuditChain::keyId($fileKey)
                => 're-key row names another key',
            ($r['old_head_hash'] ?? null) !== (string) $row['prev_hash'] || $oldHash !== $r['old_head_hash']
                => 're-key row does not commit to the old head it chains onto',
            $boundaryMeta !== (int) $row['id'] => 'meta chain_rekey_boundary_id disagrees with the signed re-key row',
            default => null,
        };
        if ($why !== null) {
            $break = ['id' => $row['id'], 'why' => $why];
            break;
        }
        $crossed = true;
        $boundaryId = (int) $row['id'];
        $key = $fileKey;
    } elseif (!$crossed && ($atAnchor || $key === null)) {
        // Elect the ring member that verifies THIS row. Between anchors the
        // elected key is the only one accepted, so a suffix re-signed with a
        // leaked retired key breaks at the row where the key changes.
        $elected = null;
        foreach ($legacyRing as $candidate) {
            $probe = \App\Model\AuditChain::rowHash((string) $prev, $row, $candidate);
            if (hash_equals($probe, (string) $row['row_hash'])) {
                $elected = $candidate;
                break;
            }
        }
        if ($elected === null) {
            $break = ['id' => $row['id'], 'why' => 'row at key-rotation point verifies under no key in the ring'];
            break;
        }
        $key = $elected;
    }
    if (!hash_equals((string) $prev, (string) $row['prev_hash'])) {
        $break = ['id' => $row['id'], 'why' => 'prev_hash break'];
        break;
    }
    $expect = \App\Model\AuditChain::rowHash((string) $prev, $row, $key);
    if (!hash_equals($expect, (string) $row['row_hash'])) {
        // KNOWN writer-side type instabilities, retried strictly before the
        // tamper verdict (2026-08-19). Writers used to hash whatever type the
        // caller passed; SQLite TEXT columns hand back strings; so a row
        // signed over `0` (int) or `false` (bool — PDO stores it as "0") can
        // never be rebuilt from its own read-back (`"0"`). Measured live: row
        // 339176, ONE row in 339k — an agent_tool_result whose result_json was
        // PHP false at write time — reported nightly as "content tampered"
        // when nothing was.
        //
        // The retry substitutes ONE field at a time, and only the exact bytes
        // the pre-fix writer could have signed: a strict-round-trip integer
        // ((string)(int)$v === $v, so '00', '0.0', '1e3' still refuse), plus
        // bool false/true for the two values PDO collapses them to ("0"/"1").
        // Both writers now cast to string before signing (EventRepository /
        // clients/wing.py), so these variants can only match historical rows.
        $verified = false;
        foreach (\App\Model\AuditChain::CANON_FIELDS as $f) {
            if ($f === 'duration_ms' || $f === 'changed') {
                continue;
            }
            $v = $row[$f] ?? null;
            if (!is_string($v) || $v === '' || (string) (int) $v !== $v) {
                continue;
            }
            $candidates = [(int) $v];
            if ($v === '0') {
                $candidates[] = false;
            }
            if ($v === '1') {
                $candidates[] = true;
            }
            foreach ($candidates as $candidate) {
                $alt = $row;
                $alt[$f] = $candidate;
                if (hash_equals(
                    \App\Model\AuditChain::rowHash((string) $prev, $alt, $key),
                    (string) $row['row_hash']
                )) {
                    $verified = true;
                    break 2;
                }
            }
        }
        if ($verified) {
            $typeCoerced++;
        } else {
            $legacySigned = false;
            foreach ($crossed ? $legacyRing : [] as $candidate) {
                $legacySigned = $legacySigned || hash_equals(
                    \App\Model\AuditChain::rowHash((string) $prev, $row, $candidate), (string) $row['row_hash']);
            }
            $break = ['id' => $row['id'], 'why' => $legacySigned
                ? 'legacy key after re-key boundary' : 'row_hash mismatch (content tampered)'];
            break;
        }
    }
    $prev = (string) $row['row_hash'];
    $lastHash = $prev;
    $checked++;
}
if ($break === null && $boundaryMeta !== null && !$crossed) {
    $break = ['id' => $boundaryMeta, 'why' => 'meta records a re-key boundary no signed re-key row carries'];
}
$s->close();
$tailKeyId = $checked > 0 ? \App\Model\AuditChain::keyId((string) $key) : null;

// --write-verdict: cache the integrity verdict into audit_chain_meta so the
// Wing header badge reads it cheaply (no per-render chain walk). Opt-in — the
// Pulse verify job is the only caller; fires regardless of --json. WAL-safe
// (busyTimeout) + best-effort: a write failure is SWALLOWED so the exit code
// stays driven SOLELY by the verdict (0 intact / 2 broken / 3 secret-or-db).
// Computed BEFORE the verdict write, not after. The first draft put this check
// below and left `$verdictOk` keyed on `$break` alone — so the Wing header badge
// would have rendered a calm green while this process exited 2. A cached verdict
// that disagrees with the verdict is the defect this whole file is about.
$tailIsCurrent = $key === null || hash_equals($keyRing[0], (string) $key);

if ($writeVerdict) {
    $verdictOk = ($break === null && $tailIsCurrent) ? '1' : '0';
    try {
        $w = new SQLite3($db, SQLITE3_OPEN_READWRITE);
        $w->busyTimeout(5000);
        $hasMeta = (int) $w->querySingle(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='audit_chain_meta'"
        );
        if ($hasMeta > 0) {
            $now = gmdate('c');
            $u = $w->prepare("INSERT INTO audit_chain_meta (k,v) VALUES ('last_verify_ok', :v) ON CONFLICT(k) DO UPDATE SET v = :v");
            $u->bindValue(':v', $verdictOk);
            $u->execute();
            $u2 = $w->prepare("INSERT INTO audit_chain_meta (k,v) VALUES ('last_verify_at', :v) ON CONFLICT(k) DO UPDATE SET v = :v");
            $u2->bindValue(':v', $now);
            $u2->execute();
        }
        $w->close();
    } catch (\Throwable $e) {
        fwrite(STDERR, "verdict-write skipped: " . $e->getMessage() . "\n");
    }
}

if ($break !== null) {
    if ($json) {
        echo json_encode(['ok' => false, 'checked' => $checked, 'unsigned' => $skipped, 'first_break' => $break,
                          'boundary_id' => $boundaryId, 'tail_key_id' => $tailKeyId]) . "\n";
    } else {
        fwrite(STDERR, "CHAIN-BROKEN at id={$break['id']}: {$break['why']}\n");
    }
    exit(2);
}

// A CONSISTENT CHAIN IS NOT A CORRECTLY-SIGNED ONE (added 2026-08-09).
//
// Everything above asks one question: is the chain self-consistent? It never
// asks WHICH ring member signed it, and those are not the same question. A
// writer holding a retired secret signs every row with it, each row verifies
// against the last, and this file prints CHAIN-OK forever.
//
// Measured, not imagined. On 2026-08-08 the tail segment changed keys and the
// break exposed what had been true underneath:
//
//     retired key   173948 rows   2026-07-24T20:49 .. 2026-08-08T07:24
//     current key      152 rows   2026-08-08T07:25 .. 2026-08-08T07:28
//
// The ENTIRE chain — every row of it — had been signed with a retired
// credential for fifteen days, and the nightly job reported ok:true on every
// one of those nights. The rotation that retired that key had run, reported
// success, and the Wing daemon never adopted it: launchd had not re-read the
// changed plist (fixed separately, roles/pazny.wing/tasks/main.yml). Rotating a
// leaked key is worth nothing if the writer keeps using the old one, and the
// control that exists to notice could not see it.
//
// So the tail is checked against the CURRENT key specifically. This is the only
// place that can catch it: a break needs a key CHANGE, and a writer that never
// changes its key never produces one.
if (!$tailIsCurrent) {
    if ($json) {
        echo json_encode([
            'ok' => false, 'checked' => $checked, 'unsigned' => $skipped,
            'first_break' => null,
            'stale_key' => 'the newest segment is signed with a RETIRED key — the '
                . 'chain is self-consistent and the writer never adopted the rotation',
        ]) . "\n";
    } else {
        fwrite(STDERR, "CHAIN-STALE-KEY: {$checked} rows verify, but the newest "
            . "segment is signed with a RETIRED key. The writer never adopted the "
            . "rotation; restart the Wing daemon so it re-reads its plist.\n");
    }
    exit(2);
}

if ($json) {
    echo json_encode(['ok' => true, 'checked' => $checked, 'unsigned' => $skipped,
                      'type_coerced' => $typeCoerced,
                      'tail_key' => 'current',
                      'boundary_id' => $boundaryId, 'tail_key_id' => $tailKeyId]) . "\n";
} else {
    echo "CHAIN-OK: {$checked} chained rows verified, {$skipped} unsigned rows "
        . "skipped"
        . ($typeCoerced > 0 ? ", {$typeCoerced} verified via the legacy int-retype" : "")
        . ", newest segment signed with the current key\n";
}
exit(0);

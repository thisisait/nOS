<?php

declare(strict_types=1);

namespace App\Model;

/**
 * Tamper-evident audit hash-chain — single source of truth for the algorithm.
 *
 * Used by:
 *   - App\Model\EventRepository  (WRITER — signs each row on insert)
 *   - bin/verify-audit-chain.php (VERIFIER — recomputes + checks the chain)
 *
 * A Python mirror lives in files/anatomy/bone/clients/wing.py (Bone is the
 * other writer into wing.db). Cross-language byte-parity of canonical() is the
 * load-bearing invariant and is pinned by tests/anatomy/test_audit_chain.py.
 *
 * THREAT MODEL: tamper-EVIDENT, not tamper-PROOF. The chain key derives from
 * the on-box WING_EVENTS_HMAC_SECRET. An attacker who can both write wing.db
 * AND read that secret can recompute the whole chain undetectably. The control
 * detects DB-only tampering (a row edited/deleted/reordered without re-signing
 * the suffix). Off-box key custody + periodic off-host head anchoring would
 * raise the bar — tracked as a follow-up.
 *
 * KEY APART (operator ruling 2026-12-11, A2). With WING_AUDIT_CHAIN_KEY_FILE set
 * the writers sign with a key the ingest secret cannot compute; the switch is one
 * signed audit.chain_rekey row committing to the old head (appendTail()), and
 * after it the verifier admits no legacy key and only tagged anchors (anchorTag()).
 * Every organ still runs as one uid, so this narrows who can forge; it is not a boundary.
 */
final class AuditChain
{
    public const CHAIN_LABEL = 'wing-events-chain-v1';
    public const GENESIS = 'nos-audit-chain-genesis-v1';

    /**
     * The 18 immutable columns, PINNED ORDER, that form the hashed payload.
     * actor_action_id is EXCLUDED — the two AgentSessionRepository back-stamps
     * legitimately UPDATE it after insert, so it must not be covered by the
     * row hash. id / created_at / prev_hash / row_hash are EXCLUDED too
     * (db-assigned or chain-derived).
     *
     * @var string[]
     */
    public const CANON_FIELDS = [
        'ts', 'run_id', 'type', 'playbook', 'play', 'task', 'role', 'host',
        'duration_ms', 'changed', 'result_json', 'migration_id', 'upgrade_id',
        'patch_id', 'coexist_svc', 'source', 'actor_id', 'acted_at',
    ];

    public const KEY_FILE_ENV = 'WING_AUDIT_CHAIN_KEY_FILE';
    public const REKEY_TYPE = 'audit.chain_rekey';

    /**
     * The chain key from WING_AUDIT_CHAIN_KEY_FILE: a 0600 regular file (not a
     * symlink) holding 64 hex characters. Null when unset or unusable. Mirrored
     * byte-for-byte by _file_key() in bone/clients/wing.py.
     */
    public static function fileKey(): ?string
    {
        $path = (string) (getenv(self::KEY_FILE_ENV) ?: '');
        if ($path === '') {
            return null;
        }
        clearstatcache(true, $path);
        if (is_link($path) || !is_file($path) || (fileperms($path) & 0777) !== 0600) {
            return null;
        }
        $k = strtolower(trim((string) @file_get_contents($path), " \t\n\r\0\x0B"));
        return preg_match('/^[0-9a-f]{64}$/', $k) === 1 ? $k : null;
    }

    /** A key's public name: logged and stored in meta instead of the key. */
    public static function keyId(string $key): string
    {
        return substr(hash_hmac('sha256', 'nos-audit-chain-key-id-v1', $key), 0, 16);
    }

    /** The tag that lets a post-boundary anchor reopen a segment; only a file-key holder can write it. */
    public static function anchorTag(string $fileKey, string $hash): string
    {
        return hash_hmac('sha256', 'nos-audit-anchor-v2:' . $hash, $fileKey);
    }

    /**
     * The key THIS process signs with: the file key when the env names one (null
     * when that file is unusable, never a fallback), otherwise today's derivation.
     */
    public static function writerKey(): ?string
    {
        return getenv(self::KEY_FILE_ENV) ? self::fileKey() : self::chainKey();
    }

    /**
     * Inside the writer's BEGIN IMMEDIATE: refuse a key the chain has moved past,
     * cross the re-key boundary once, and return the prev_hash the caller chains onto.
     *
     * The boundary row is deterministic (ts from the caller, constant run_id/source)
     * so Bone's mirror writes the same bytes. No existing row is touched.
     */
    public static function appendTail(\PDO $pdo, string $key, string $ts): string
    {
        $head = $pdo->query('SELECT id, row_hash FROM events WHERE row_hash IS NOT NULL ORDER BY id DESC LIMIT 1')
            ->fetch(\PDO::FETCH_ASSOC);
        $prev = $head ? (string) $head['row_hash'] : self::GENESIS;
        $kid = self::keyId($key);
        $have = $pdo->query("SELECT v FROM audit_chain_meta WHERE k='chain_key_id'")->fetchColumn();
        if ($have !== false && $have !== null && $have !== '') {
            if (!hash_equals((string) $have, $kid)) {
                throw new UnchainedAuditWrite("refusing to sign: the audit chain was re-keyed to {$have}, "
                    . "this process holds {$kid}. Restart it so it reads WING_AUDIT_CHAIN_KEY_FILE.");
            }
            return $prev;
        }
        if (!getenv(self::KEY_FILE_ENV)) {
            return $prev;                       // legacy writer, no boundary yet: today's bytes
        }
        $legacy = self::chainKey();
        $row = self::rekeyRow($ts, $legacy === null ? null : self::keyId($legacy), $kid,
            $head ? (int) $head['id'] : null, $prev);
        $row['prev_hash'] = $prev;
        $row['row_hash'] = self::rowHash($prev, $row, $key);
        $cols = array_keys($row);
        $pdo->prepare('INSERT INTO events (' . implode(',', $cols) . ') VALUES ('
            . implode(',', array_fill(0, count($cols), '?')) . ')')->execute(array_values($row));
        $id = (string) $pdo->lastInsertId();
        $meta = $pdo->prepare('INSERT INTO audit_chain_meta (k,v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v');
        $meta->execute(['chain_key_id', $kid]);
        $meta->execute(['chain_rekey_boundary_id', $id]);
        error_log("audit-chain: re-key boundary at event {$id}: " . $row['result_json']);
        return $row['row_hash'];
    }

    /** @return array<string,mixed> the boundary row's canonical fields */
    public static function rekeyRow(string $ts, ?string $fromId, string $toId, ?int $oldHeadId, string $oldHeadHash): array
    {
        $row = array_fill_keys(self::CANON_FIELDS, null);
        $row['ts'] = $ts;
        $row['acted_at'] = $ts;
        $row['run_id'] = 'audit-chain-rekey';
        $row['type'] = self::REKEY_TYPE;
        $row['source'] = 'audit-chain';
        $row['result_json'] = json_encode(['from_key_id' => $fromId, 'to_key_id' => $toId,
            'old_head_id' => $oldHeadId, 'old_head_hash' => $oldHeadHash], JSON_UNESCAPED_SLASHES);
        return $row;
    }

    /**
     * Derive the chain key from WING_EVENTS_HMAC_SECRET. Returns null when the
     * secret is unset — callers then take the unsigned (chain-off) path.
     *
     * THE WRITER'S KEY, always the current one. Rotation never changes how a
     * row is signed; it changes which key VERIFIES which segment. See
     * chainKeys().
     */
    public static function chainKey(): ?string
    {
        $s = (string) (getenv('WING_EVENTS_HMAC_SECRET') ?: '');
        return $s === '' ? null : hash_hmac('sha256', self::CHAIN_LABEL, $s);
    }

    /**
     * The verifier's key ring: current first, then retired, newest retired
     * first. Empty when no secret is configured at all.
     *
     * WHY THIS EXISTS (2026-08-06). The chain key derives from
     * WING_EVENTS_HMAC_SECRET, so rotating that secret used to invalidate every
     * row ever signed — 140,758 of them on this estate. That made the secret
     * effectively unrotatable, which is a bad property for a credential and an
     * actively dangerous one after the value leaked into a public commit.
     *
     * A KEY RING, NOT A SWAP — the same shape the backup crypto took: the
     * current key writes, retired keys still read. What stops a retired key
     * from being used to forge NEW history is not the ring, it is where a key
     * change is allowed to happen: only at a recorded segment anchor
     * (bin/verify-audit-chain.php). Within a segment one key must verify every
     * row, so a suffix re-signed with a leaked retired key breaks at the row
     * where the key changes without an anchor.
     *
     * This does NOT strengthen the threat model in the class docblock — an
     * attacker who can write wing.db AND read the current secret can still
     * recompute everything, and can write an anchor too. It restores
     * verifiability across a rotation, which is what was lost.
     *
     * Separator is a comma; whitespace around entries is ignored so the
     * rendered env var stays readable.
     *
     * @return string[]
     */
    public static function chainKeys(): array
    {
        $keys = [];
        $current = self::chainKey();
        if ($current !== null) {
            $keys[] = $current;
        }
        $retired = (string) (getenv('WING_EVENTS_HMAC_SECRET_RETIRED') ?: '');
        foreach (explode(',', $retired) as $secret) {
            $secret = trim($secret);
            if ($secret === '') {
                continue;
            }
            $derived = hash_hmac('sha256', self::CHAIN_LABEL, $secret);
            if (!in_array($derived, $keys, true)) {
                $keys[] = $derived;
            }
        }
        return $keys;
    }

    /**
     * Canonical JSON of the immutable fields: compact, slashes + unicode
     * unescaped — byte-identical to Python
     * json.dumps(map, separators=(',', ':'), ensure_ascii=False).
     *
     * @param array<string,mixed> $row
     */
    public static function canonical(array $row): string
    {
        $map = [];
        foreach (self::CANON_FIELDS as $f) {
            $map[$f] = array_key_exists($f, $row) ? $row[$f] : null;
        }
        return json_encode($map, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    }

    /**
     * row_hash = HMAC-SHA256(chainKey, prev_hash . canonical(row)).
     *
     * @param array<string,mixed> $row
     */
    public static function rowHash(string $prev, array $row, string $key): string
    {
        return hash_hmac('sha256', $prev . self::canonical($row), $key);
    }

    /**
     * events.ts is TEXT NOT NULL labelled ISO-8601. The writer used to
     * HMAC-sign whatever the caller handed it, so live wing.db grew
     * epoch-as-text and a literal `$(date +%Y-%m-%dT%H:%M:%SZ)` on
     * conductor_report rows. Chain orders by id — those six rows still
     * verify; rewriting them would re-sign history. This rejects NEW
     * garbage. It does not rewrite live wing.db.
     *
     * Accepts the two spellings this estate already emits: `...Z` and
     * `...+00:00` (gmdate('c')), plus a fractional-second form Python
     * isoformat() produces. Epoch digits and unexpanded shell are not ISO.
     */
    public static function isIsoTs(string $ts): bool
    {
        return (bool) preg_match(
            '/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/',
            $ts,
        );
    }

    public static function requireIsoTs(string $ts): void
    {
        if (self::isIsoTs($ts)) {
            return;
        }
        error_log('audit-chain: refusing insert, invalid ts: ' . $ts);
        throw new \InvalidArgumentException('invalid ts: ' . $ts);
    }
}

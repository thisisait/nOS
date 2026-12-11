<?php

declare(strict_types=1);

/**
 * Wing — Provision/reconverge API token (called by Ansible).
 *
 * Idempotent UPSERT: DELETE all rows matching --name, then INSERT the new
 * token hash. Runs every playbook execution so prefix rotation propagates
 * to the live DB without leaving stale tokens behind.
 *
 * Usage: php bin/provision-token.php --db=/path/to/wing.db --token=VALUE --name=NAME
 *        --scopes=LIST --principal=KIND:NAME [--ttl-seconds=N]
 */

$dbPath = null;
$token = null;
$name = 'default';

foreach ($argv as $arg) {
	if (str_starts_with($arg, '--db=')) {
		$dbPath = substr($arg, 5);
	}
	if (str_starts_with($arg, '--token=')) {
		$token = substr($arg, 8);
	}
	if (str_starts_with($arg, '--name=')) {
		$name = substr($arg, 7);
	}
	// The three cortex axes. A token carrying fewer than all three reaches the
	// executor with NO capability at all — CortexCapability::fromToken returns
	// null unless every axis is populated, and CortexBindingGate answers 403.
	// That is deliberate (a token powerful elsewhere is not a way in), and it is
	// why these are provisioned together or not at all.
	// Ops-plane route class: comma-separated wing.read / wing.write. Required:
	// an unscoped row is a grant nobody declared (see init-db.php's column note).
	if ($arg === '--deactivate') {
		$deactivate = true;
	}
	if (str_starts_with($arg, '--scopes=')) {
		$scopes = substr($arg, 9);
	}
	// The roster principal (tools/nos_identity.actors) the row's writes record.
	if (str_starts_with($arg, '--principal=')) {
		$principal = substr($arg, 12);
	}
	// Lifetime from now; only random mints take one (lease ruling 2026-12-11 #3).
	if (str_starts_with($arg, '--ttl-seconds=')) {
		$ttl = substr($arg, 14);
	}
	if (str_starts_with($arg, '--cortex-verbs=')) {
		$cortexVerbs = substr($arg, 15);
	}
	if (str_starts_with($arg, '--cortex-namespaces=')) {
		$cortexNamespaces = substr($arg, 20);
	}
	if (str_starts_with($arg, '--cortex-tenants=')) {
		$cortexTenants = substr($arg, 17);
	}
}

// --deactivate: flip active=0 for --name and exit. Ruling 4
// (docs/doctrine/agentkit.md §6.4): the roster close left retired/parked agents' unrestricted
// tokens live — "provision only upserts, it never reconciles absence" is over.
if ($deactivate ?? false) {
	if (!$dbPath || !($name ?? '') || $name === 'default') {
		echo "--deactivate needs --db and an explicit --name\n";
		exit(1);
	}
	$db = new SQLite3($dbPath);
	$db->busyTimeout(5000);
	$db->enableExceptions(true);
	$stmt = $db->prepare('UPDATE api_tokens SET active = 0 WHERE name = :n AND active = 1');
	$stmt->bindValue(':n', $name, SQLITE3_TEXT);
	$stmt->execute();
	echo $db->changes() > 0 ? "Deactivated {$name}\n" : "Already inactive or absent: {$name}\n";
	exit(0);
}

// pulse.write = registering a command the operator's Pulse runs. Only the
// operator's own token holds it; an agent row asking for it is refused.
$requested = array_map('trim', explode(',', (string) ($scopes ?? '')));
if (in_array('pulse.write', $requested, true) && $name !== 'ansible-provisioned') {
	echo "pulse.write is reserved for ansible-provisioned, refused for '{$name}'\n";
	exit(1);
}
// pulse.run = recording that a job ran and how it ended (its finish moves next_fire_at). Only the
// schedulers hold it: the converge's token, which the Python daemon uses, and the medulla's.
if (in_array('pulse.run', $requested, true) && !in_array($name, ['ansible-provisioned', 'medulla'], true)) {
	echo "pulse.run is reserved for the schedulers (ansible-provisioned, medulla), refused for '{$name}'\n";
	exit(1);
}
// wing.operator = an operator decision over the API (upgrade, migration, coexistence,
// patch, approval). Only the face BFF holds it, and Wing still asks its person for Tier 1.
if (in_array('wing.operator', $requested, true) && $name !== 'face-bff') {
	echo "wing.operator is reserved for face-bff, refused for '{$name}'\n";
	exit(1);
}
// wing.halt = the emergency halt/resume and nothing else; the operator's shell
// holds it (`nos halt`, ~/.nos/secrets.yml), never a container or an agent.
if (in_array('wing.halt', $requested, true) && $name !== 'wing-halt') {
	echo "wing.halt is reserved for wing-halt, refused for '{$name}'\n";
	exit(1);
}
// wing.answer = the medulla relaying a tier-1 decider's answer to an agent's
// question, and nothing else (BaseApiPresenter); the operator's secrets.yml holds it.
if (in_array('wing.answer', $requested, true) && $name !== 'wing-answer') {
	echo "wing.answer is reserved for wing-answer, refused for '{$name}'\n";
	exit(1);
}

$cortex = [$cortexVerbs ?? null, $cortexNamespaces ?? null, $cortexTenants ?? null];
$given = count(array_filter($cortex, static fn ($v) => $v !== null && $v !== ''));
if ($given > 0 && $given < 3) {
	// Refused rather than half-written: a row with two of three axes is a token
	// that looks cortex-scoped in the table and is refused at the door, which is
	// the most confusing of the three possible states.
	echo "All three cortex axes are required together (--cortex-verbs, "
		. "--cortex-namespaces, --cortex-tenants) or none. Got {$given}.\n";
	exit(1);
}

// An e2e tester row is a person under test, outside the roster: no principal, and it must lapse.
$tester = str_starts_with($name, 'tester:e2e:');
if (!array_filter($requested, 'strlen')) {
	echo "A mint needs --scopes: an unscoped row is a grant nobody declared. Refused for '{$name}'\n";
	exit(1);
}
if (isset($principal) ? !preg_match('/^(agent|organ|door):[A-Za-z0-9._-]+$/', $principal) : !$tester) {
	echo "A mint needs --principal=agent|organ|door:<name> from the roster. Refused for '{$name}'\n";
	exit(1);
}
if (isset($ttl) ? !preg_match('/^[1-9][0-9]{0,8}$/', $ttl) : $tester) {
	echo (isset($ttl) ? '--ttl-seconds must be a positive whole number' : "A tester row needs --ttl-seconds, refused for '{$name}'") . "\n";
	exit(1);
}
$expiresAt = isset($ttl) ? gmdate('Y-m-d\TH:i:s\Z', time() + (int) $ttl) : null;

if (!$dbPath || !$token) {
	echo "Usage: php bin/provision-token.php --db=PATH --token=VALUE [--name=NAME]\n"
		. "       --scopes=wing.read,wing.write --principal=agent|organ|door:NAME [--ttl-seconds=N]\n"
		. "       [--cortex-verbs=a,b --cortex-namespaces=x,y --cortex-tenants=t]\n";
	exit(1);
}

if (!file_exists($dbPath)) {
	echo "Database not found: $dbPath\n";
	exit(1);
}

$db = new SQLite3($dbPath);
$db->busyTimeout(5000); // WAL is on-file; per-conn timeout prevents 'database is locked' under concurrent writers (scout HIGH 2026-07-15)
$db->enableExceptions(true);
$db->exec('PRAGMA journal_mode = WAL');

// Store SHA-256 hash, not plaintext
$hash = hash('sha256', $token);

// Check current state: is this hash the only token with this name?
// This name's converge rows. A per-session row (created_by 'session:<uuid>', minted by
// OperatorTrigger with the agent's name) is a running agent's credential: a re-mint neither
// compares against it nor deletes it; it lapses on its own expires_at (A4, 2026-12-11).
$mine = "name = :n AND COALESCE(created_by, '') NOT LIKE 'session:%'";
$checkStmt = $db->prepare("SELECT token FROM api_tokens WHERE {$mine}");
$checkStmt->bindValue(':n', $name);
$result = $checkStmt->execute();
$existingHashes = [];
while ($row = $result->fetchArray(SQLITE3_ASSOC)) {
	$existingHashes[] = $row['token'];
}

// Idempotence compares the SCOPES as well as the secret. Comparing the hash
// alone made a scope change invisible: re-running with new cortex axes on an
// unchanged token printed "already up-to-date" and wrote nothing, so the row
// stayed as it was and the converge reported changed=false about a change it
// had refused to make.
$scopeStmt = $db->prepare(
	'SELECT scopes, cortex_verbs, cortex_namespaces, cortex_tenants, principal, expires_at FROM api_tokens WHERE ' . $mine
);
$scopeStmt->bindValue(':n', $name);
$scopeRes = $scopeStmt->execute();
$existingScopes = $scopeRes->fetchArray(SQLITE3_ASSOC) ?: [];
$wantScopes = [
	'scopes' => $scopes ?? null,
	'cortex_verbs' => $cortexVerbs ?? null,
	'cortex_namespaces' => $cortexNamespaces ?? null,
	'cortex_tenants' => $cortexTenants ?? null,
	'principal' => $principal ?? null,
	'expires_at' => null,
];
// A leased mint always rewrites: its expiry is counted from this run.
$scopesMatch = $expiresAt === null;
foreach ($wantScopes as $col => $want) {
	if (($existingScopes[$col] ?? null) !== ($want === '' ? null : $want)) {
		$scopesMatch = false;
		break;
	}
}

if (count($existingHashes) === 1 && $existingHashes[0] === $hash && $scopesMatch) {
	echo "Token '$name' already up-to-date. Skipping.\n";
	$db->close();
	exit(0);
}

// Reconverge: drop any stale rows for this name, then insert fresh hash.
$db->exec('BEGIN TRANSACTION');

$deleteStmt = $db->prepare("DELETE FROM api_tokens WHERE {$mine}");
$deleteStmt->bindValue(':n', $name);
$deleteStmt->execute();

$insertStmt = $db->prepare(
	'INSERT INTO api_tokens (token, name, created_by, scopes, cortex_verbs, cortex_namespaces, cortex_tenants, '
	. 'principal, expires_at) VALUES (:t, :n, :c, :s, :cv, :cn, :ct, :p, :e)'
);
$insertStmt->bindValue(':t', $hash);
$insertStmt->bindValue(':n', $name);
$insertStmt->bindValue(':c', 'ansible');
foreach ([':s' => $scopes ?? null, ':cv' => $cortexVerbs ?? null, ':cn' => $cortexNamespaces ?? null,
	':ct' => $cortexTenants ?? null, ':p' => $principal ?? null, ':e' => $expiresAt] as $bind => $value) {
	$insertStmt->bindValue($bind, ($value === null || $value === '') ? null : $value, SQLITE3_TEXT);
}
$insertStmt->execute();

$db->exec('COMMIT');
$db->close();

$action = count($existingHashes) > 0 ? 'Updated' : 'Created';
echo "$action API token '$name'\n";

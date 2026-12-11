<?php

declare(strict_types=1);

namespace App\Model;

use Nette\Database\Explorer;

final class TokenRepository
{
	public function __construct(
		private Explorer $db,
	) {
	}


	/**
	 * Validate a Bearer token against SHA-256 hash stored in DB.
	 * Returns token row (without hash) or null.
	 * Updates last_used_at on successful validation.
	 */
	public function validate(string $token): ?array
	{
		$hash = hash('sha256', $token);

		$row = $this->db->table('api_tokens')
			->where('token', $hash)
			->where('active', 1)
			->fetch();

		if (!$row) {
			return null;
		}
		// Checked here, not in the WHERE: a table without the column (old wing.db, test harnesses) still reads.
		// An expiry that does not parse is treated as lapsed.
		$expires = $row->toArray()['expires_at'] ?? null;
		if ($expires !== null && $expires !== '' && (($at = strtotime((string) $expires)) === false || $at <= time())) {
			return null;
		}

		$this->db->table('api_tokens')
			->where('id', $row['id'])
			->update(['last_used_at' => (new \DateTimeImmutable)->format('Y-m-d H:i:s')]);

		$result = $row->toArray();
		unset($result['token']); // never return hash to caller
		return $result;
	}


	/**
	 * Does a token's `scopes` list permit this HTTP method?
	 *
	 * ROUTE CLASS IS THE METHOD. At startup() — before any action runs — the
	 * only thing known about what the caller is about to do is the verb, and
	 * every API presenter here branches on exactly that. So GET/HEAD is the
	 * read class and everything else is the write class; no second table of
	 * route names to drift from the router.
	 *
	 * NULL/'' = unscoped = NOTHING (ruling 2026-12-11 #0): every mint names its
	 * scopes, so an unscoped row is one nobody declared. See bin/init-db.php.
	 */
	public static function permits(?string $scopes, string $method): bool
	{
		$granted = array_filter(array_map('trim', explode(',', (string) $scopes)));
		if (!$granted) {
			return false;
		}
		if (in_array(strtoupper($method), ['GET', 'HEAD'], true)) {
			return (bool) array_intersect($granted, ['wing.read', 'wing.write']);
		}
		return in_array('wing.write', $granted, true);
	}


	/**
	 * Does the token name this scope EXPLICITLY? Unlike permits(), NULL grants
	 * nothing: a door with no incumbents defaults closed (the cortex precedent).
	 */
	public static function grants(?string $scopes, string $scope): bool
	{
		return in_array($scope, array_map('trim', explode(',', (string) $scopes)), true);
	}


	/**
	 * Create a new API token. Stores SHA-256 hash, not plaintext.
	 */
	public function create(string $token, string $name = 'default', ?string $createdBy = null): void
	{
		$hash = hash('sha256', $token);

		$this->db->table('api_tokens')->insert([
			'token' => $hash,
			'name' => $name,
			'created_by' => $createdBy,
		]);
	}


	/**
	 * A per-session row for one agent run (A4, 2026-12-11): its scopes and cortex axes are COPIED
	 * from the agent's active converge row (created_by 'ansible'), so a session is never wider. No
	 * converge row = null: nothing minted, and the run's Wing tools refuse. Lapsed session rows are
	 * pruned here. Returns the plaintext, which only the spawned child sees.
	 */
	public function mintSession(string $agent, string $sessionUuid, int $ttlSeconds): ?string
	{
		$this->db->table('api_tokens')->where('created_by LIKE ?', 'session:%')
			->where('expires_at <= ?', gmdate('Y-m-d\TH:i:s\Z'))->delete();
		$row = $this->db->table('api_tokens')
			->where(['name' => $agent, 'active' => 1, 'created_by' => 'ansible'])
			->fetch();
		if (!$row) {
			return null;
		}
		$token = bin2hex(random_bytes(32));
		$this->db->table('api_tokens')->insert([
			'token' => hash('sha256', $token),
			'name' => $agent,
			'principal' => 'agent:' . $agent,
			'created_by' => 'session:' . $sessionUuid,
			'scopes' => $row['scopes'],
			'cortex_verbs' => $row['cortex_verbs'],
			'cortex_namespaces' => $row['cortex_namespaces'],
			'cortex_tenants' => $row['cortex_tenants'],
			'expires_at' => gmdate('Y-m-d\TH:i:s\Z', time() + max(1, $ttlSeconds)),
		]);
		return $token;
	}


	/**
	 * Check if a token (plaintext) already exists in the DB.
	 */
	public function exists(string $token): bool
	{
		$hash = hash('sha256', $token);
		$count = $this->db->table('api_tokens')
			->where('token', $hash)
			->count('*');
		return $count > 0;
	}


	/**
	 * List all tokens (for admin UI). Hash is masked.
	 */
	public function list(): array
	{
		$items = [];
		foreach ($this->db->table('api_tokens')->order('created_at DESC')->fetchAll() as $row) {
			$item = $row->toArray();
			// Show only first 8 chars of hash
			$item['token_masked'] = substr($item['token'], 0, 8) . '...';
			unset($item['token']);
			$items[] = $item;
		}
		return $items;
	}
}

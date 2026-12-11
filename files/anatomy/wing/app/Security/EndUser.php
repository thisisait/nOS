<?php

declare(strict_types=1);

namespace App\Security;

/**
 * An end user the face BFF speaks for (files/anatomy/contracts/face-wing.yml, wire).
 *
 * Wing believes a person only on a request whose bearer is the `face-bff` or the
 * `thalamus` row (the latter on the spawn alone: BaseApiPresenter); every other token
 * gets null. The person comes from a Txn-Token Bone signed for this door
 * (files/anatomy/contracts/delegation.yml), else, while WING_DELEGATION_REQUIRED is
 * unset, from X-Nos-User-*. Pure, so the gates run it without Nette.
 */
final class EndUser
{
	public const TOKEN_NAME = 'face-bff';
	/** Iris's door: it speaks for a person only to start an agent session (BaseApiPresenter::$thalamusActions). */
	public const THALAMUS = 'thalamus';
	public const OPERATOR_GROUPS = ['nos-providers', 'nos-admins'];

	private function __construct(
		public readonly string $uid,
		public readonly bool $operator,
		/** The door that spoke (the token's act.sub); null when the person came by X-Nos-User-*. */
		public readonly ?string $actor = null,
		/** False when a Txn-Token's scope lacks wing.write: BaseApiPresenter then refuses a write (KEAP's rule). */
		public readonly bool $writes = true,
	) {
	}

	/**
	 * null = not a door's request. Throws \DomainException (code 401) when the door's
	 * bearer arrives with a refused Txn-Token, or without one while it is required, or
	 * (legacy) without a canonical uid.
	 */
	public static function fromRequest(?string $tokenName, ?string $uid, ?string $groups, ?string $txnToken = null): ?self
	{
		if ($tokenName !== self::TOKEN_NAME && $tokenName !== self::THALAMUS) {
			return null;
		}
		if ((string) $txnToken !== '') {
			return self::fromToken($tokenName, (string) $txnToken)
				?? throw new \DomainException("{$tokenName} request with a refused Txn-Token", 401);
		}
		if (getenv('WING_DELEGATION_REQUIRED') === '1') {
			throw new \DomainException("{$tokenName} request without a Txn-Token", 401);
		}
		$uid = (string) $uid;
		if (!CanonicalUid::isCanonical($uid)) {
			throw new \DomainException("{$tokenName} request without a canonical X-Nos-User-Uid", 401);
		}
		$set = preg_split('/[\s,|]+/', strtolower((string) $groups), -1, PREG_SPLIT_NO_EMPTY) ?: [];
		return new self($uid, (bool) array_intersect($set, self::OPERATOR_GROUPS));
	}

	/**
	 * The person a Txn-Token names, or null. Checks, in order: EdDSA over the received bytes
	 * with the NOS_DELEGATION_JWKS key its kid names; iss Bone, aud Wing, act.sub this
	 * bearer's door, all under NOS_TRUST_DOMAIN; nos_deleg 1; live now, <= 300 s; canonical sub.
	 */
	private static function fromToken(string $door, string $jws): ?self
	{
		$td = (string) getenv('NOS_TRUST_DOMAIN');
		$keys = json_decode((string) getenv('NOS_DELEGATION_JWKS'), true)['keys'] ?? null;
		$part = explode('.', $jws);
		if ($td === '' || !is_array($keys) || count($part) !== 3 || !function_exists('sodium_crypto_sign_verify_detached')) {
			return null;
		}
		$head = json_decode(self::b64($part[0]) ?? '', true);
		if (!is_array($head) || ($head['alg'] ?? null) !== 'EdDSA' || !is_string($head['kid'] ?? null)) {
			return null;
		}
		$pub = null;
		foreach ($keys as $k) {
			if (is_array($k) && ($k['kid'] ?? null) === $head['kid'] && ($k['kty'] ?? null) === 'OKP' && ($k['crv'] ?? null) === 'Ed25519') {
				$pub = self::b64((string) ($k['x'] ?? ''));
			}
		}
		$sig = self::b64($part[2]);
		if ($pub === null || strlen($pub) !== SODIUM_CRYPTO_SIGN_PUBLICKEYBYTES || $sig === null || strlen($sig) !== SODIUM_CRYPTO_SIGN_BYTES
			|| !sodium_crypto_sign_verify_detached($sig, "{$part[0]}.{$part[1]}", $pub)) {
			return null;
		}
		$c = json_decode(self::b64($part[1]) ?? '', true);
		$s = "spiffe://{$td}";
		$now = time();
		$groups = $c['tctx']['groups'] ?? [];
		if (!is_array($c) || ($c['iss'] ?? null) !== "{$s}/organ/bone" || ($c['aud'] ?? null) !== "{$s}/organ/wing"
			|| !is_array($c['act'] ?? null) || ($c['act']['sub'] ?? null) !== "{$s}/door/{$door}" || ($c['nos_deleg'] ?? null) !== 1
			|| !is_int($c['iat'] ?? null) || !is_int($c['exp'] ?? null)
			|| $c['exp'] <= $now || $c['iat'] > $now + 30 || $c['exp'] - $c['iat'] > 300
			|| !is_string($c['sub'] ?? null) || !CanonicalUid::isCanonical($c['sub'])
			|| !is_array($groups) || !array_is_list($groups) || array_filter($groups, 'is_string') !== $groups) {
			return null;
		}
		$scopes = is_string($c['scope'] ?? null) ? explode(' ', $c['scope']) : [];
		return new self($c['sub'], (bool) array_intersect(array_map('strtolower', $groups), self::OPERATOR_GROUPS), $c['act']['sub'],
			in_array('wing.write', $scopes, true));
	}

	/** RFC 7515 base64url, no padding; null on anything else. */
	private static function b64(string $s): ?string
	{
		try {
			return sodium_base642bin($s, SODIUM_BASE64_VARIANT_URLSAFE_NO_PADDING);
		} catch (\SodiumException) {
			return null;
		}
	}

	public function actorId(): string
	{
		return 'user:' . $this->uid;
	}

	/** The actor a read is narrowed to; null = sees everything (Tier 1). */
	public function scope(): ?string
	{
		return $this->operator ? null : $this->actorId();
	}
}

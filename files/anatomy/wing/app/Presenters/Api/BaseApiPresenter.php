<?php

declare(strict_types=1);

namespace App\Presenters\Api;

use App\Model\TokenRepository;
use App\Security\EndUser;
use Nette\Application\UI\Presenter;
use Nette\Http\IResponse;

abstract class BaseApiPresenter extends Presenter
{
	/** @inject */
	public TokenRepository $tokenRepo;

	/** Override in subclasses to list actions that skip token auth */
	protected array $publicActions = [];

	/** Non-empty: a $publicActions action skips token auth only on these methods. */
	protected array $publicMethods = [];

	/**
	 * Validated token row from requireTokenAuth(). NULL if the action
	 * is in $publicActions (HMAC-only path) or before startup() ran.
	 * Fields of interest: 'principal' (agent:conductor), else 'name' on a row
	 * minted before the column — surfaced as actor_id on writes via getActorId().
	 *
	 * @var array<string,mixed>|null
	 */
	protected ?array $validatedToken = null;

	/** Actions the face-bff bearer may reach; each must narrow reads by endUser->scope(). */
	protected array $bffActions = [];

	/** The end user the face BFF speaks for, or null (face-wing.yml, wire). */
	protected ?EndUser $endUser = null;

	/** POST actions the thalamus bearer reaches for a person (Iris's start_agent, stop_agent); nothing else, no operator verb. */
	protected array $thalamusActions = [];

	/** GET actions the thalamus bearer reaches for a person: the run Iris started, narrowed like a $bffActions read. */
	protected array $thalamusReads = [];

	/** Estate-wide GETs the face-bff bearer reaches for a Tier-1 person only: nothing to narrow to. */
	protected array $bffOperatorReads = [];

	/** Actions that write an operator decision; startup() runs requireOperator() on each. */
	protected array $operatorActions = [];

	/** Scopes any one of which carries this presenter's operator verbs. */
	protected array $operatorScopes = ['wing.operator'];

	/** POST actions the wing.answer bearer (the medulla's answer relay) reaches; it reaches nothing else. */
	protected array $answerActions = [];

	/** Actions the wing.intents bearer (the medulla's intent door) reaches; it reaches nothing else. */
	protected array $intentActions = [];

	public function startup(): void
	{
		parent::startup();
		$this->getHttpResponse()->setContentType('application/json', 'utf-8');

		// Skip token auth for explicitly public actions
		if (in_array($this->getAction(), $this->publicActions, true)
			&& (!$this->publicMethods || in_array($this->getMethod(), $this->publicMethods, true))) {
			return;
		}

		$this->requireTokenAuth();

		// wing.answer (Q3, ruled 2026-11-01) confines its token to an $answerActions POST, whatever else it names.
		if (TokenRepository::grants($this->validatedToken['scopes'] ?? null, 'wing.answer')
			&& !($this->getMethod() === 'POST' && in_array(strtolower($this->getAction()), $this->answerActions, true))) {
			$this->sendError('the wing-answer token reaches the inbox answer and nothing else', IResponse::S403_Forbidden);
		}

		// wing.intents (row wing-apply-through-medulla, ruled 2026-11-14) confines its token the same way.
		if (TokenRepository::grants($this->validatedToken['scopes'] ?? null, 'wing.intents')
			&& !in_array(strtolower($this->getAction()), $this->intentActions, true)) {
			$this->sendError('the wing-intents token reaches the intent door and nothing else', IResponse::S403_Forbidden);
		}

		if (!TokenRepository::permits($this->validatedToken['scopes'] ?? null, $this->getMethod())) {
			$this->sendError(
				'Token scope does not permit ' . $this->getMethod() . ' on the ops plane',
				IResponse::S403_Forbidden,
			);
		}

		$req = $this->getHttpRequest();
		try {
			$this->endUser = EndUser::fromRequest(
				$this->validatedToken['name'] ?? null,
				$req->getHeader('X-Nos-User-Uid'),
				$req->getHeader('X-Nos-User-Groups'),
				$req->getHeader('Txn-Token'),
			);
		} catch (\DomainException $e) {
			$this->sendError($e->getMessage(), IResponse::S401_Unauthorized);
		}
		// A person spoken for by a Txn-Token writes only when Bone granted wing.write (default scope is wing.read).
		if ($this->endUser !== null && !$this->endUser->writes && !in_array($this->getMethod(), ['GET', 'HEAD'], true)) {
			$this->sendError('delegation token lacks wing.write', IResponse::S403_Forbidden);
		}
		$thalamus = $this->endUser !== null && ($this->validatedToken['name'] ?? null) === EndUser::THALAMUS;
		if ($thalamus
			&& !($this->getMethod() === 'POST' && in_array($this->getAction(), $this->thalamusActions, true))
			&& !($this->getMethod() === 'GET' && in_array($this->getAction(), $this->thalamusReads, true))) {
			$this->sendError('the thalamus token speaks for a person only to start or stop an agent session and read it', IResponse::S403_Forbidden);
		}
		// PHP method names are case-insensitive, so the match must be too.
		$operatorAction = in_array(strtolower($this->getAction()), array_map('strtolower', $this->operatorActions), true);
		$operatorRead = in_array($this->getAction(), $this->bffOperatorReads, true)
			&& in_array($this->getMethod(), ['GET', 'HEAD'], true);
		// A thalamus action is the thalamus's alone: it does not open the action to face-bff.
		if ($this->endUser !== null && !$thalamus && !$operatorAction && !$operatorRead && !in_array($this->getAction(), $this->bffActions, true)) {
			$this->sendError('the face-bff token does not reach this action', IResponse::S403_Forbidden);
		}
		if ($this->endUser !== null && $operatorRead && !$this->endUser->operator) {
			$this->sendError('This estate-wide read is Tier 1 (nos-providers or nos-admins) only', IResponse::S403_Forbidden);
		}
		if ($operatorAction) {
			$this->requireOperator();
		}
	}

	/**
	 * An operator decision needs an $operatorScopes scope, which no agent token holds
	 * (explicit-only: NULL grants nothing). Through the face BFF the person must also
	 * be Tier 1; a pure token holding the scope has no person to ask.
	 */
	protected function requireOperator(): void
	{
		$scopes = $this->validatedToken['scopes'] ?? null;
		if (!array_filter($this->operatorScopes, static fn (string $s) => TokenRepository::grants($scopes, $s))) {
			$this->sendError(
				'This is an operator decision: it needs the wing.operator scope, which agent tokens do not hold',
				IResponse::S403_Forbidden,
			);
		}
		if ($this->endUser !== null && !$this->endUser->operator) {
			$this->sendError(
				'This is an operator decision: Tier 1 (nos-providers or nos-admins) only',
				IResponse::S403_Forbidden,
			);
		}
	}

	private function requireTokenAuth(): void
	{
		$authHeader = $this->getHttpRequest()->getHeader('Authorization');
		if (!$authHeader || !str_starts_with($authHeader, 'Bearer ')) {
			$this->sendError('Missing or invalid Authorization header. Use: Authorization: Bearer <token>', 401);
		}

		$token = substr($authHeader, 7);
		$tokenData = $this->tokenRepo->validate($token);
		if (!$tokenData) {
			$this->sendError('Invalid or inactive API token', 401);
		}

		$this->validatedToken = $tokenData;
	}

	/**
	 * Resolve actor_id for A10 audit attribution (X.1.b, 2026-05-08).
	 *
	 * For Bearer-token writes the token row's `name` is the actor
	 * identifier (e.g. 'conductor', 'openclaw'); writes default to
	 * this when the payload doesn't override. For HMAC-only paths
	 * (Bone forwarding agent events) callers provide actor_id in the
	 * payload and this method returns null — the caller's value wins.
	 */
	protected function getActorId(): ?string
	{
		if ($this->endUser !== null) {
			return $this->endUser->actorId();
		}
		// The row's roster principal (agent:conductor); a row minted before the column records its name.
		foreach (['principal', 'name'] as $col) {
			$who = $this->validatedToken[$col] ?? null;
			if (is_string($who) && $who !== '') {
				return $who;
			}
		}
		return null;
	}

	/** The actor a record names; refuses rather than write a default name. */
	protected function requireActorId(): string
	{
		$actor = $this->getActorId();
		if ($actor === null) {
			$this->sendError('No identity on this request, so nothing was recorded', IResponse::S401_Unauthorized);
		}
		return $actor;
	}

	protected function getJsonBody(): array
	{
		$raw = $this->getHttpRequest()->getRawBody();
		if (!$raw) {
			return [];
		}
		$data = json_decode($raw, true);
		if (!is_array($data)) {
			$this->sendError('Invalid JSON body');
		}
		return $data;
	}

	protected function sendSuccess(array $data, int $code = IResponse::S200_OK): never
	{
		$this->getHttpResponse()->setCode($code);
		$this->sendJson($data);
	}

	/** @param array<string, mixed> $extra fields beside error and code, for a caller that reads no prose */
	protected function sendError(string $message, int $code = IResponse::S400_BadRequest, array $extra = []): never
	{
		$this->getHttpResponse()->setCode($code);
		$this->sendJson(['error' => $message, 'code' => $code] + $extra);
	}

	protected function sendCreated(array $data): never
	{
		$this->sendSuccess($data, IResponse::S201_Created);
	}

	protected function getMethod(): string
	{
		return $this->getHttpRequest()->getMethod();
	}

	protected function requireMethod(string ...$methods): void
	{
		if (!in_array($this->getMethod(), $methods, true)) {
			$this->sendError('Method not allowed', 405);
		}
	}
}

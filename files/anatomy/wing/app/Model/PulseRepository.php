<?php

declare(strict_types=1);

namespace App\Model;

use Cron\CronExpression;
use Nette\Database\Explorer;

/**
 * Pulse job catalog + run history. Anatomy P0.2 (2026-05-04).
 *
 * Tables ``pulse_jobs`` + ``pulse_runs`` are defined in
 * ``files/anatomy/wing/db/schema-extensions.sql:176-219``. The Pulse
 * daemon (``files/anatomy/pulse/``) polls Wing for due jobs, fires
 * them, and posts run_start + run_finish. Server-side ``next_fire_at``
 * recomputation uses dragonmantank/cron-expression (added 2026-05-07
 * in the systematic Variant-A finalize sweep) — falls back to a flat
 * advance only when the schedule string can't be parsed.
 */
final class PulseRepository
{
	/**
	 * Used only when CronExpression rejects the schedule string —
	 * keeps the job from being stuck "due" every poll, which would
	 * spam the runner. Real cron parsing is the primary path.
	 */
	private const FALLBACK_ADVANCE_SECONDS = 3600;

	public function __construct(
		private Explorer $db,
	) {
	}

	/**
	 * Returns jobs that are due to fire. "Due" means:
	 *   - paused = 0, and not held by the medulla's pulse.paused (storePaused)
	 *   - removed_at IS NULL (soft-delete filter)
	 *   - next_fire_at IS NULL  OR  next_fire_at <= datetime('now')
	 *
	 * Pulse fires every job in the result, then posts run_start to claim
	 * the slot. Multi-instance Pulse coordination is not solved here —
	 * single host launchd in PoC.
	 *
	 * @return list<array<string, mixed>>
	 */
	public function listDue(int $limit = 50): array
	{
		$held = self::storePaused();
		if ($held === null) {
			return [];  // the store does not read: every job holds, as the medulla's hold()
		}
		$due = $this->db->table('pulse_jobs')
			->where('paused', 0)
			->where('removed_at', null)
			->where('next_fire_at IS NULL OR next_fire_at <= ?', date('c'));
		if ($held !== []) {
			$due->where('id NOT', $held);
		}
		$rows = [];
		foreach ($due->order('next_fire_at')->limit($limit)->fetchAll() as $row) {
			$rows[] = [
				'id'             => $row->id,
				'plugin_name'    => $row->plugin_name,
				'job_name'       => $row->job_name,
				'runner'         => $row->runner,
				'command'        => $row->command,
				'args'           => json_decode($row->args_json, true) ?: [],
				'env'            => json_decode($row->env_json, true) ?: [],
				'schedule'       => $row->schedule,
				'jitter_min'     => (int) $row->jitter_min,
				'max_runtime_s'  => (int) $row->max_runtime_s,
				'max_concurrent' => (int) $row->max_concurrent,
				'next_fire_at'   => $row->next_fire_at,
				'last_fired_at'  => $row->last_fired_at,
			];
		}
		return $rows;
	}

	/**
	 * Record the start of a job execution. Called by Pulse immediately
	 * after it decides to fire a job. Returns the row's run_id (echoed
	 * from input — Pulse generates the UUID).
	 *
	 * @param array{run_id: string, job_id: string, fired_at?: string, actor_id?: string, actor_action_id?: string, acted_at?: string} $payload
	 */
	public function recordStart(array $payload): string
	{
		// X.1.a (2026-05-08): actor_action_id + acted_at are A10 audit
		// columns; stored alongside actor_id so an agent's pulse run
		// joins to the matching events table rows by actor_action_id.
		$this->db->table('pulse_runs')->insert([
			'run_id'          => $payload['run_id'],
			'job_id'          => $payload['job_id'],
			'fired_at'        => $payload['fired_at'] ?? date('c'),
			'actor_id'        => $payload['actor_id'] ?? null,
			'actor_action_id' => $payload['actor_action_id'] ?? null,
			'acted_at'        => $payload['acted_at'] ?? ($payload['fired_at'] ?? date('c')),
		]);
		// Bump pulse_jobs.last_fired_at so the catalog reflects activity
		// even if the run never finishes (timeout / SIGKILL surface).
		$this->db->table('pulse_jobs')
			->where('id', $payload['job_id'])
			->update([
				'last_fired_at' => $payload['fired_at'] ?? date('c'),
				'updated_at'    => date('c'),
			]);
		return $payload['run_id'];
	}

	/**
	 * Record the finish of a job execution. Updates the pulse_runs row
	 * AND advances the parent job's next_fire_at by the fallback
	 * interval (real cron parsing lands with A7 gitleaks). Returns the
	 * updated run row.
	 *
	 * @param array{exit_code: int, finished_at?: string, duration_ms?: int, stdout_tail?: string, stderr_tail?: string} $payload
	 */
	public function recordFinish(string $runId, array $payload): ?array
	{
		$run = $this->db->table('pulse_runs')->get($runId);
		if (!$run) {
			return null;
		}
		$nowIso = date('c');
		$update = [
			'exit_code'   => (int) $payload['exit_code'],
			'finished_at' => $payload['finished_at'] ?? $nowIso,
			'duration_ms' => isset($payload['duration_ms']) ? (int) $payload['duration_ms'] : null,
			'stdout_tail' => $payload['stdout_tail'] ?? null,
			'stderr_tail' => $payload['stderr_tail'] ?? null,
			'updated_at'  => $nowIso,
		];
		$this->db->table('pulse_runs')->where('run_id', $runId)->update($update);

		// Advance parent job's next_fire_at by parsing the cron schedule.
		// Without this, jobs whose next_fire_at would otherwise be NULL
		// (e.g. fresh upserts, or runs that finish after a Wing restart)
		// stay perpetually "due" and re-fire every Pulse tick — observed
		// live 2026-05-07 as a 30-second-spam loop until both jobs were
		// manually paused.
		$job = $this->db->table('pulse_jobs')->get($run->job_id);
		$nextIso = $this->computeNextFireAt(
			$job ? (string) $job->schedule : '',
			(int) ($job->jitter_min ?? 0),
		);
		$this->db->table('pulse_jobs')
			->where('id', $run->job_id)
			->update([
				'next_fire_at' => $nextIso,
				'last_fired_at' => $update['finished_at'],
				'updated_at'   => $nowIso,
			]);

		$run = $this->db->table('pulse_runs')->get($runId);
		return $run ? $run->toArray() : null;
	}

	/**
	 * Exit code of the most recent FINISHED run of $jobId other than
	 * $excludeRunId, or null when this is the job's first finished run.
	 *
	 * W6.1 (2026-06-10): feeds the state-change notification in
	 * Api\PulsePresenter::actionRunFinish — notify on success→failure
	 * and failure→success transitions only, so a job failing every
	 * fire doesn't flood the inbox (dispatch-notifications fires
	 * per-minute; a repeat-failure emit would mean 1440 rows/day).
	 */
	public function previousExitCode(string $jobId, string $excludeRunId): ?int
	{
		$row = $this->db->table('pulse_runs')
			->where('job_id', $jobId)
			->where('run_id != ?', $excludeRunId)
			->where('finished_at IS NOT NULL')
			->order('finished_at DESC')
			->limit(1)
			->fetch();
		return $row !== null ? (int) $row->exit_code : null;
	}

	/**
	 * Exit codes this job declares as "ran correctly, found something".
	 *
	 * Empty for a job that declares none, which preserves the original rule —
	 * every non-zero exit is a failure. The list is per JOB rather than global
	 * because the codes disagree between tools: gitleaks exits 1 on findings,
	 * ansible-lint exits 2 on violations and 1 on its own crash, and a single
	 * estate-wide convention would have to be wrong for one of them.
	 *
	 * @return int[]
	 */
	public function findingsExitCodes(string $jobId): array
	{
		$row = $this->db->table('pulse_jobs')->get($jobId);
		if ($row === null || ($row->findings_exit_codes ?? null) === null) {
			return [];
		}
		$decoded = json_decode((string) $row->findings_exit_codes, true);
		if (!is_array($decoded)) {
			return [];
		}
		// 0 is never a "findings" code — it already means success, and letting a
		// manifest declare it would turn a genuine pass into a special case.
		return array_values(array_filter(array_map('intval', $decoded), static fn($c) => $c !== 0));
	}

	/**
	 * Compute next_fire_at from a 5-field crontab string (minute hour
	 * day-of-month month day-of-week). Falls back to FALLBACK_ADVANCE_SECONDS
	 * when the schedule string can't be parsed (so the job doesn't get
	 * stuck "due" — that would re-fire every Pulse tick).
	 *
	 * jitter_min adds a uniform-random 0..jitter_min minutes to the cron
	 * timestamp so a herd of jobs scheduled at the same minute don't all
	 * fire simultaneously. Pulse already adds its own ThrottleInterval;
	 * this is the wing-side stagger for the catalog.
	 */
	private function computeNextFireAt(string $schedule, int $jitterMin = 0): string
	{
		$now = time();
		try {
			$cron = new CronExpression($schedule);
			$next = $cron->getNextRunDate('@' . $now)->getTimestamp();
		} catch (\Throwable) {
			$next = $now + self::FALLBACK_ADVANCE_SECONDS;
		}
		if ($jitterMin > 0) {
			$next += random_int(0, $jitterMin * 60);
		}
		return date('c', $next);
	}

	/**
	 * Read-only view of a single run, for poll-after-trigger flows.
	 */
	public function getRun(string $runId): ?array
	{
		$row = $this->db->table('pulse_runs')->get($runId);
		return $row ? $row->toArray() : null;
	}

	// ── Job catalog (A7) ──────────────────────────────────────────────────

	/**
	 * Upsert a job registration from the plugin loader's post_compose hook.
	 *
	 * Idempotency key: id = "<plugin_name>:<job_name>".
	 * On UPDATE: next_fire_at is preserved when the schedule is unchanged
	 * (avoids resetting a mid-flight or imminently-scheduled job); set to
	 * NULL (fire immediately) when the schedule changes.
	 *
	 * @param array{plugin_name: string, job_name: string, command: string, schedule: string, ...} $payload
	 * @return array<string, mixed>  Full job row after upsert.
	 */
	public function upsertJob(array $payload): array
	{
		$id  = sprintf('%s:%s', $payload['plugin_name'], $payload['job_name']);
		$now = date('c');

		$fields = [
			'plugin_name'    => $payload['plugin_name'],
			'job_name'       => $payload['job_name'],
			'runner'         => $payload['runner']          ?? 'subprocess',
			'command'        => $payload['command'],
			'args_json'      => json_encode($payload['args'] ?? [], JSON_UNESCAPED_SLASHES),
			'env_json'       => json_encode($payload['env']  ?? [], JSON_UNESCAPED_SLASHES),
			'schedule'       => $payload['schedule'],
			'jitter_min'     => (int) ($payload['jitter_min']     ?? 0),
			'max_runtime_s'  => (int) ($payload['max_runtime_s']  ?? 300),
			'max_concurrent' => (int) ($payload['max_concurrent'] ?? 1),
			// Both nullable and both meaning "unspecified", not "empty": a job
			// that declares neither behaves exactly as it did before they
			// existed. Storing [] instead of NULL would make "declared no
			// findings codes" indistinguishable from "never declared".
			'findings_exit_codes' => isset($payload['findings_exit_codes'])
				? json_encode(array_values(array_map('intval', (array) $payload['findings_exit_codes'])))
				: null,
			'category'       => isset($payload['category']) && $payload['category'] !== ''
				? (string) $payload['category'] : null,
			'updated_at'     => $now,
		];

		// Compute next_fire_at from the schedule string. Used for fresh
		// inserts AND when an existing job's schedule changed (to retire
		// the stale scheduled time). Without this, NULL → "due every
		// tick" → spam loop (live-observed 2026-05-07 before the cron
		// parser landed).
		$initialNext = $this->computeNextFireAt(
			$payload['schedule'],
			(int) ($payload['jitter_min'] ?? 0),
		);

		$existing = $this->db->table('pulse_jobs')->get($id);
		if ($existing) {
			$update = $fields;
			// Preserve next_fire_at when schedule is unchanged — don't reset
			// a job that is already scheduled close to now or mid-flight.
			if ($existing->schedule !== $payload['schedule']) {
				$update['next_fire_at'] = $initialNext;
			}
			// A9.3 (2026-05-17): paused-state is operator-manageable
			// (`/halt` + manual /admin/pause), so re-runs of the playbook
			// MUST NOT silently un-pause a job the operator paused. Only
			// touch `paused`/`paused_reason` if the manifest explicitly
			// declares a value (paused=true) AND the existing state
			// disagrees. Manifest paused=false at update time → no-op.
			if (array_key_exists('paused', $payload) && (int) $payload['paused'] === 1) {
				$update['paused'] = 1;
				if (array_key_exists('paused_reason', $payload)) {
					$update['paused_reason'] = $payload['paused_reason'];
				}
			} elseif (array_key_exists('paused', $payload) && (int) $payload['paused'] === 0) {
				// 2026-08-20: a manifest could PAUSE and could never UNPAUSE.
				// `loop:propose` shipped paused-by-default with a reason naming
				// the bar it was waiting on; when the bar was met there was no
				// supported way to clear it — no per-job resume in Wing, and
				// /admin/resume deliberately preserves manual pauses. A
				// declaration that is a one-way door is drift by construction.
				//
				// The A9.3 rule above is kept whole: a manifest may clear ONLY
				// THE PAUSE IT SET. `paused_reason` is what tells them apart —
				// if the stored reason is byte-identical to the one this
				// manifest declares, nobody has re-paused this job since, and
				// clearing it restores the declared state. An operator pause
				// (its own reason, or an empty one) is untouched.
				$declared = (string) ($payload['paused_reason'] ?? '');
				$stored   = (string) ($existing->paused_reason ?? '');
				if ($declared !== '' && $declared === $stored) {
					$update['paused'] = 0;
					$update['paused_reason'] = null;
				}
			}
			$this->db->table('pulse_jobs')->where('id', $id)->update($update);
		} else {
			$insert = [
				'id'           => $id,
				'next_fire_at' => $initialNext,
				'created_at'   => $now,
				...$fields,
			];
			// First-insert: honor manifest's paused-by-default. After this
			// the operator owns the toggle (see update branch above).
			if (array_key_exists('paused', $payload)) {
				$insert['paused'] = (int) $payload['paused'];
			}
			if (array_key_exists('paused_reason', $payload)) {
				$insert['paused_reason'] = $payload['paused_reason'];
			}
			$this->db->table('pulse_jobs')->insert($insert);
		}

		return $this->db->table('pulse_jobs')->get($id)->toArray();
	}

	/**
	 * Fetch a single job by its composite id (plugin_name:job_name).
	 */
	public function getJob(string $id): ?array
	{
		$row = $this->db->table('pulse_jobs')->get($id);
		return $row ? $row->toArray() : null;
	}

	/** Drop a job row. False when the id was not there. */
	public function deleteJob(string $id): bool
	{
		return $this->db->table('pulse_jobs')->where('id', $id)->delete() > 0;
	}

	/**
	 * List all non-removed jobs, ordered by plugin then job name.
	 *
	 * @return list<array<string, mixed>>
	 */
	public function listJobs(): array
	{
		return array_map(
			fn($r) => $r->toArray(),
			iterator_to_array(
				$this->db->table('pulse_jobs')
					->where('removed_at', null)
					->order('plugin_name, job_name')
					->fetchAll(),
			),
		);
	}

	// ── Run history, read-only (face Anatomy view, 2026-08-05) ──────────
	//
	// Until now `pulse_runs` had exactly one reader: getRun($runId), the
	// poll-after-trigger path. There was NO way to ask "what has this job been
	// doing" over the API — the 16 753 rows in the table were reachable only by
	// opening the SQLite file by hand. That is why nobody noticed that nine of
	// twenty-five jobs have never fired at all.
	//
	// Read-only by construction: these methods only SELECT.

	/** How far back a run must be, at most, to count toward a summary window. */
	private const SUMMARY_WINDOW_HOURS = 24;

	/**
	 * How many recent runs per job are examined for the consecutive-failure
	 * streak. Bounded on purpose — an unbounded scan of a per-minute job's
	 * history would read thousands of rows to answer a question that is
	 * interesting only at small numbers.
	 */
	private const STREAK_DEPTH = 20;

	/**
	 * Recent runs, newest first. `$jobId` narrows to one job.
	 *
	 * @return list<array<string, mixed>>
	 */
	public function listRuns(
		?string $jobId = null,
		int $limit = 50,
		bool $failedOnly = false,
		?string $since = null,
		?string $until = null,
	): array
	{
		$sel = $this->db->table('pulse_runs')->order('fired_at DESC')->limit(max(1, min(500, $limit)));
		if ($jobId !== null && $jobId !== '') {
			$sel->where('job_id', $jobId);
		}
		if ($failedOnly) {
			// IS NOT NULL matters: an unfinished run has a NULL exit_code and
			// is neither a success nor a failure. Counting it as either would
			// be inventing a result the daemon never reported.
			$sel->where('exit_code IS NOT NULL AND exit_code != 0');
		}
		// Time window (the run screen's replay/timeline, 2026-08-06). String
		// comparison is correct here: fired_at is ISO-8601 UTC throughout
		// (recordStart writes date('c')), and idx_pulse_runs_fired_at serves
		// the range. Validation of the values is the presenter's job.
		if ($since !== null && $since !== '') {
			$sel->where('fired_at >= ?', $since);
		}
		if ($until !== null && $until !== '') {
			$sel->where('fired_at <= ?', $until);
		}
		// Nette Selection is keyed by primary key (run_id UUID). json_encode
		// then emits an OBJECT, and a Face caller that spreads `runs` as an
		// array gets TypeError / empty replay against a healthy API — the
		// same class as pulse_jobs, which the snapshot already Object.values.
		return array_values(array_map(fn($r) => $r->toArray(), iterator_to_array($sel->fetchAll())));
	}

	/**
	 * §4b run-now: pull the job's next fire time to NOW. The daemon remains
	 * the ONLY executor — this row edit merely makes the job due, so the next
	 * 30 s tick dispatches it with every existing guard intact (re-entrancy,
	 * the 4-slot cap, max_concurrent, the agent-run-lock). No spawn happens
	 * here, which is the property that makes the endpoint safe to expose.
	 *
	 * Returns the new next_fire_at, or null when the job does not exist.
	 */
	public function requestRunNow(string $id): ?string
	{
		$now = date('c');
		$affected = $this->db->table('pulse_jobs')
			->where('id', $id)
			->where('removed_at', null)
			->update(['next_fire_at' => $now, 'updated_at' => $now]);
		return $affected > 0 ? $now : null;
	}

	/**
	 * One summary row per job that has EVER run, keyed by job_id.
	 *
	 * Deliberately keyed only by jobs with runs: a job with no entry here has
	 * never fired, and the caller must render that as its own state rather
	 * than as "zero failures". Absence and success are different facts and the
	 * shape of this return value keeps them apart.
	 *
	 * @return array<string, array<string, mixed>>
	 */
	/**
	 * Jobs whose LATEST run failed — the estate-red half Wing can answer
	 * first-hand.
	 *
	 * Why it exists: /hub showed 33 green tiles while two Pulse jobs had been
	 * failing for half a day (measured 2026-08-31). The page probes HTTP and
	 * nothing else, so a service can be up and its nightly job dead, and the
	 * operator sees only green.
	 *
	 * A DECLARED FINDINGS CODE IS NOT A FAILURE — `findingsExitCodes()`. This
	 * deliberately does NOT try to reproduce everything `tools/red-status.py`
	 * reports: CI and Dependabot come from `gh`, which Wing has no business
	 * shelling out to. Two readers, one definition each, and the tile says
	 * which half it is showing rather than implying a total.
	 *
	 * A declared findings code lands in `findings` = DRIFT, shown amber: a known
	 * disagreement, not broken and not green (nos-atlas paints it the same).
	 *
	 * @return array{failing: list<array{job_id: string, exit_code: int, fired_at: string}>, findings: list<array{job_id: string, exit_code: int, fired_at: string}>}
	 */
	public function latestVerdicts(): array
	{
		// Pick the latest run FIRST, then ask whether it failed. The old shape
		// filtered exit_code != 0 before the grouping, so MAX(run_id) ranged
		// over the surviving failures only: a job whose latest run succeeded
		// still reported failing if an earlier run shared its fired_at.
		$latest = $this->db->query(
			'SELECT job_id, exit_code, fired_at FROM (
			   SELECT job_id, exit_code, fired_at, ROW_NUMBER() OVER (
			     PARTITION BY job_id ORDER BY fired_at DESC, run_id DESC) rn
			     FROM pulse_runs)
			  WHERE rn = 1 AND exit_code IS NOT NULL AND exit_code != 0
			    AND job_id IN (SELECT id FROM pulse_jobs WHERE removed_at IS NULL)',
		);
		$out = ['failing' => [], 'findings' => []];
		foreach ($latest as $row) {
			$id = (string) $row->job_id;
			$code = (int) $row->exit_code;
			$verdict = in_array($code, $this->findingsExitCodes($id), true) ? 'findings' : 'failing';
			$out[$verdict][] = ['job_id' => $id, 'exit_code' => $code, 'fired_at' => (string) $row->fired_at];
		}
		return $out;
	}

	public function runSummaries(): array
	{
		$since = date('c', time() - self::SUMMARY_WINDOW_HOURS * 3600);
		$out = [];

		// Latest run per job. MAX(fired_at) can tie for a job fired twice in
		// the same second; MAX(run_id) breaks it deterministically.
		$latest = $this->db->query(
			'SELECT r.* FROM pulse_runs r
			 JOIN (SELECT job_id, MAX(fired_at) AS f FROM pulse_runs GROUP BY job_id) m
			   ON r.job_id = m.job_id AND r.fired_at = m.f
			 GROUP BY r.job_id
			 HAVING r.run_id = MAX(r.run_id)',
		);
		foreach ($latest as $row) {
			$a = (array) $row;
			$out[(string) $a['job_id']] = [
				'last_run_id'      => $a['run_id'],
				'last_fired_at'    => $a['fired_at'],
				'last_finished_at' => $a['finished_at'],
				'last_exit_code'   => $a['exit_code'] === null ? null : (int) $a['exit_code'],
				'last_duration_ms' => $a['duration_ms'] === null ? null : (int) $a['duration_ms'],
				'last_stderr_tail' => $a['stderr_tail'],
				'runs_window'      => 0,
				'fails_window'     => 0,
				'consecutive_failures' => 0,
				'window_hours'     => self::SUMMARY_WINDOW_HOURS,
			];
		}

		// Counts over the window.
		// `fails` excludes DECLARED FINDINGS CODES, because a job that exits 3
		// to say "I found something" has not failed. `findingsExitCodes()` has
		// held that contract since it was written; this counter did not consult
		// it, so a nightly detector that finds something every night read as a
		// job failing every night. Same defect the python weakness reader
		// carried until 2026-08-31 (`_source_pulse_runs`), one language over.
		$counts = $this->db->query(
			'SELECT job_id, exit_code, COUNT(*) AS n
			   FROM pulse_runs WHERE fired_at >= ? AND exit_code IS NOT NULL
			  GROUP BY job_id, exit_code',
			$since,
		);
		$agg = [];
		foreach ($counts as $row) {
			$id = (string) $row->job_id;
			$code = (int) $row->exit_code;
			$n = (int) $row->n;
			$agg[$id] ??= ['runs' => 0, 'fails' => 0];
			$agg[$id]['runs'] += $n;
			if ($code !== 0 && !in_array($code, $this->findingsExitCodes($id), true)) {
				$agg[$id]['fails'] += $n;
			}
		}
		$counts = [];
		foreach ($agg as $id => $v) {
			$counts[] = (object) ['job_id' => $id, 'runs' => $v['runs'], 'fails' => $v['fails']];
		}
		foreach ($counts as $row) {
			$id = (string) $row->job_id;
			if (!isset($out[$id])) {
				continue;
			}
			$out[$id]['runs_window']  = (int) $row->runs;
			$out[$id]['fails_window'] = (int) $row->fails;
		}

		// Consecutive failures, newest-first until the first success. An
		// unfinished run (NULL exit_code) BREAKS the streak rather than
		// extending it — it has not reported a result, so claiming it as a
		// failure would be a marker written by something other than a reader.
		// A declared findings code closes it too, as fails_window excludes it.
		// A fired_at tie is broken by run_id, as the latest-run query above (row pulse-streak-tiebreak).
		$recent = $this->db->query(
			'SELECT job_id, exit_code, rn FROM (
			   SELECT job_id, exit_code,
			          ROW_NUMBER() OVER (PARTITION BY job_id ORDER BY fired_at DESC, run_id DESC) AS rn
			     FROM pulse_runs
			 ) WHERE rn <= ? ORDER BY job_id, rn',
			self::STREAK_DEPTH,
		);
		$streak = [];
		$closed = [];
		foreach ($recent as $row) {
			$id = (string) $row->job_id;
			if (($closed[$id] ?? false) === true) {
				continue;
			}
			if ($row->exit_code === null || (int) $row->exit_code === 0
				|| in_array((int) $row->exit_code, $this->findingsExitCodes($id), true)) {
				$closed[$id] = true;
				continue;
			}
			$streak[$id] = ($streak[$id] ?? 0) + 1;
		}
		foreach ($streak as $id => $n) {
			if (isset($out[$id])) {
				$out[$id]['consecutive_failures'] = $n;
			}
		}

		return $out;
	}

	// ── Emergency halt (A12 2026-05-07; one file since 2026-10-25) ───────
	//
	// The halt IS ~/.nos/halt (NOS_HALT_FILE): every scheduler holds every
	// due job while it exists, `nos halt` writes it without Wing, and this
	// repository no longer flips pulse_jobs.paused (row medulla-admin-halt).
	// Rows still carrying the old 'emergency-halt:' reason are a halt set
	// before the move: they count as halted and resume lifts them; manual
	// pauses are never touched. Gate: test_the_halt_is_one_file.py.
	private const HALT_REASON_PREFIX = 'emergency-halt:';

	/**
	 * The jobs pulse.paused holds (state/genome/settings.yml): the medulla writes
	 * MEDULLA_DATA_DIR/estate/pulse.paused.json, this reads it until the cutover (thalamus
	 * settings.rs paused() reads the same file). [] = none or no store; null = it does not read.
	 *
	 * @return list<string>|null
	 */
	public static function storePaused(): ?array
	{
		$dir = (string) getenv('MEDULLA_DATA_DIR');
		$file = rtrim($dir, '/') . '/estate/pulse.paused.json';
		if ($dir === '' || !file_exists($file)) {
			return [];
		}
		$map = json_decode((string) @file_get_contents($file));  // objects stay objects: `[]` is no map
		return $map instanceof \stdClass ? array_map('strval', array_keys(get_object_vars($map))) : null;
	}

	/** NOS_HALT_FILE, else <settings>/halt when that dir exists or its parent bars us, else ~/.nos/halt
	 * (test_set_points_resolve_one_path.py); a locked dir is not absent, so the halt write fails loudly. */
	public static function haltFile(): string
	{
		return self::setPoint('NOS_HALT_FILE', 'halt');
	}

	/** NOS_LOOPS_PAUSED_FILE by the same rule: the loops pause the medulla's loops.paused writes. */
	public static function loopsPausedFile(): string
	{
		return self::setPoint('NOS_LOOPS_PAUSED_FILE', 'loops-paused');
	}

	private static function setPoint(string $env, string $name): string
	{
		// ponytail: fixed though nos_system_home is configurable; upgrade = render the path into /etc/nos.
		$dir = '/var/lib/nos/settings';
		$up = dirname($dir);
		$dir = is_dir($dir) || (is_dir($up) && !is_executable($up)) ? $dir : rtrim((string) getenv('HOME'), '/') . '/.nos';
		return (string) (getenv($env) ?: $dir . '/' . $name);
	}

	/** The loops pause as written (since:/reason: lines), or null when the loops run. */
	public function loopsPause(): ?string
	{
		$file = self::loopsPausedFile();
		return is_file($file) ? (string) @file_get_contents($file) : null;
	}

	/** Lift the loops pause (ruling 2026-12-11 R4: Wing /admin is a lift door). True when one stood. */
	public function loopsResume(): bool
	{
		$file = self::loopsPausedFile();
		if (!is_file($file)) {
			return false;
		}
		if (!unlink($file)) {
			throw new \RuntimeException('could not remove the loops pause file ' . $file);
		}
		return true;
	}

	/** Write the halt (idempotent). Returns how many unpaused jobs it now holds. */
	public function emergencyHaltAll(string $operator): int
	{
		$file = self::haltFile();
		if (!is_file($file)) {
			@mkdir(dirname($file), 0700, true);
			if (file_put_contents($file, json_encode(['by' => $operator, 'at' => date('c')]) . "\n") === false) {
				throw new \RuntimeException("could not write the halt file $file");
			}
		}
		return $this->countUnpaused();
	}

	private function lastAdminActIsHalt(): bool
	{
		$last = $this->db->table('events')
			->where('type', ['admin_emergency_halt', 'admin_emergency_resume'])
			->order('id DESC')->limit(1)->fetch();
		return $last !== null && $last->type === 'admin_emergency_halt';
	}

	/** Lift the halt: remove the file and the pre-move halt rows. Manual pauses stay. */
	public function emergencyResumeAll(): int
	{
		// The medulla lifts the file BEFORE it sends the act (10-28: jobs_unhalted 0 after 41 held), so
		// an open halt act counts as held too.
		$held = is_file(self::haltFile()) || $this->lastAdminActIsHalt() ? $this->countUnpaused() : 0;
		if (is_file(self::haltFile()) && !unlink(self::haltFile())) {
			throw new \RuntimeException('could not remove the halt file ' . self::haltFile());
		}
		$legacy = $this->db->table('pulse_jobs')
			->where('paused', 1)
			->where('paused_reason LIKE ?', self::HALT_REASON_PREFIX . '%')
			->where('removed_at', null)
			->update(['paused' => 0, 'paused_reason' => null, 'updated_at' => date('c')]);
		return $held + (int) $legacy;
	}

	/** The layout header's red banner: the file, or a halt row from before the move. */
	public function isEmergencyHaltActive(): bool
	{
		return is_file(self::haltFile()) || (bool) $this->db->table('pulse_jobs')
			->where('paused', 1)
			->where('paused_reason LIKE ?', self::HALT_REASON_PREFIX . '%')
			->where('removed_at', null)
			->count('*');
	}

	private function countUnpaused(): int
	{
		return (int) $this->db->table('pulse_jobs')->where('paused', 0)->where('removed_at', null)->count('*');
	}

	/**
	 * Counts for the /admin status page: unpaused / emergency-halted /
	 * manually paused / total. The four buckets sum to total, so the
	 * page can render an accurate by-state breakdown without a second
	 * query.
	 *
	 * @return array{unpaused: int, emergency_halted: int, manually_paused: int, total: int}
	 */
	public function jobStateCounts(): array
	{
		$pattern = self::HALT_REASON_PREFIX . '%';
		$tbl = fn() => $this->db->table('pulse_jobs')->where('removed_at', null);
		$unpaused = (int) $tbl()->where('paused', 0)->count('*');
		$filed = is_file(self::haltFile());  // the halt file holds every job not paused by hand
		return [
			'unpaused'         => $filed ? 0 : $unpaused,
			'emergency_halted' => ($filed ? $unpaused : 0) + (int) $tbl()->where('paused', 1)
				->where('paused_reason LIKE ?', $pattern)->count('*'),
			'manually_paused'  => (int) $tbl()->where('paused', 1)
				->where('paused_reason NOT LIKE ?', $pattern)->count('*'),
			'total'            => (int) $tbl()->count('*'),
		];
	}
}

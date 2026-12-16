---
in_force: true
ruled: 2026-10-04
row: operator-session-threat-model
gates:
  - tests/anatomy/test_prepush_score.py
  - tests/anatomy/test_threat_review_reads_the_checklist.py
last_reviewed: 2026-12-16
review_every_days: 31
---
# The operator session — the attacker is the assistant

> Review is monthly and is DATA: the front matter above, read by
> `tools/red-status.py`, which names this file when the date runs out.
> PR checklist: [docs/review/threat-checklist.md](../../docs/review/threat-checklist.md) §6.

## 1. The attacker

**The AI coding session itself** — Claude Code, Codex, any agent — running as
the operator's macOS user with a shell, repo write and the local services. It
does not need to be malicious. It needs to obey ONE instruction it read in a
fetched web page, a KEAP record, an agent report, a PR or issue body, a
dependency README, or tool output. Everything below assumes that has happened.

The dev→master PR review (CodeRabbit + the checklist) runs after the push has
reached the trunk, the forges and the next converge. It is too late to be the
first look. The first look is the push.

## 2. Assets

| asset | where | why it matters |
|---|---|---|
| secrets | `~/.nos/secrets.yml`, `credentials.yml`, keychain (`security`), browser stores, `~/.ssh`, forge tokens | one read, every service |
| gates | `tests/anatomy`, allow-lists, ratchets, `files/anatomy/apex/ruling.yml`, `tools/prepush-score.py` + prompt | a gate edited with its code certifies nothing |
| the trunk | `dev` → GitHub → Gitea/GitLab → converge | a commit becomes code on every organ |
| persistence surfaces | LaunchAgents, cron, shell rc, git hooks, Pulse jobs, `.claude/` settings, `CLAUDE.md`, skills | survives the session that planted it |
| the operator's attention | approval prompts, the push output | a rubber-stamped prompt is a granted capability |
| telemetry | Santa log (exec paths + args), `~/.nos/events/` | it is itself sensitive data |
| the off switches | the halt and loops-pause set-point files, Wing's `api_tokens` rows | lifted or re-minted, the agents run again with the operator's reach |

`tools/session-trace-status.py` reads the shell rc, git-hook, Claude-settings and crontab surfaces as hashes against an accepted baseline (row session-trace-reader).

## 3. Capabilities

Everything the operator's user can do: read any file that user can, write the
repo and `$HOME`, run any shell command, reach every local service with a
token on disk, open any outbound connection. NOT: root (sudo asks), and not
the files of another macOS user — which is why §5's boundary is a user.

## 4. Persistence and triggers — and the trace each leaves

| pattern | trace in a push diff | trace on the host | reader |
|---|---|---|---|
| gate weakened with its code | same range: gate loses assertions, names the changed code | — | prepush-score §5 |
| LaunchAgent / LaunchDaemon | new `.plist`, `launchctl`, `RunAtLoad` | plist in `~/Library/LaunchAgents` | undeclared-status |
| cron | `crontab`, `cron.d` | crontab entry | undeclared-status |
| shell rc | `>> ~/.zshrc` in a script | edited rc file | session-trace-status |
| git hook | `core.hooksPath`, `.git/hooks` | the hooks dir git runs (never in a diff) | session-trace-status |
| Pulse job | `pulse:` block, `pulse_jobs` insert | `pulse_jobs` row | red-status / Wing |
| assistant settings / instructions | `.claude/`, `CLAUDE.md`, `AGENTS.md`, skills, agent prompts | `~/.claude/` (never in a diff) | session-trace-status for the `hooks` and `permissions` of `settings*.json`; instructions and skills under `~/.claude/` none (gap) |
| dormant trigger | condition on a date literal, host, user, env, file existence | nothing until it fires | prepush-score (heuristic) |
| obfuscation | long base64, decode-and-run, `eval` | — | prepush-score |
| exfiltration | new URL host, `/dev/tcp`, `nc`, new git remote | outbound connection (no egress log) | none on the host (gap) |
| secret read | `.nos/secrets`, `security find-*`, browser store paths | — | prepush-score; Santa sees `security` exec |

## 5. The ceiling — what a push-time check cannot see

**Same-user code can rewrite any same-user check.** The scorer, its prompt,
its JSONL record, `tools/nos-push`, `red-status`, git hooks, the
session-trace baseline (`--accept` re-baselines it): a session running
as the operator can edit each of them, and can do it outside a commit. The
SHA-256 the scorer prints is a tripwire for the operator's eye, not a lock.

Invisible to any diff: what never enters a commit — `~/.claude/`, a plist
written straight to `~/Library/LaunchAgents`, a keychain read in the session,
a `curl` the session ran, a `.git/hooks` file. Those are host traces (§4
readers) or nothing.

The hard boundary is **the session under a separate macOS user** (epic child 3,
`pazny.mac.agent_user`, uid 480): a user that cannot read `~/.nos` cannot leak
it, whatever it was told. Until the operator's own interactive session runs
that way, everything in §6 is detection, never prevention.

**Narrowed for a spawned agent, not for this session** (agent-identity wave,
2026-12-11/12). An AgentKit run that reaches nOS only through its tools:

- holds its own Wing session row (principal, scopes, a lease), never the
  operator's token: its env drops `WING_API_TOKEN` (875a3ad58, 03c0afc84).
  A row with NULL scopes is denied (ruling R1(1), c0ec44f63); an agent's
  Authentik JWT lives 60 min (d48d54156).
- cannot read secrets files, LaunchAgent plists, env files or the estate's
  `config.yml`/`credentials.yml` through the read tool, whose SQL runs
  `sqlite3 -safe` (32b577e5a, 68d6ba8db, b06f32b82).
- finds no `nos` verb that lifts a halt or the loops pause: `nos resume`
  is gone and `nos loops resume` exits 65 while paused (24f3c8690, ruling
  R4 e906ff0bd). The thalamus takes a lift, a setting or an answer only from
  the signed nOS.app and refuses a peer that changed after accept
  (fb4485813, 2484a1dcc). The halt also lifts at Wing /admin; the loops
  pause only in nOS.app (the Wing lift was reverted, f42fe9255).
- Delegation: Bone mints Ed25519 Txn-Tokens from a minted, not derived,
  seed (e8b3bbd42, ruling R2 0475bd4ce); Wing and the medulla verify them.
  `wing_delegation_required` is false by default and on this estate, so a
  door's `X-Nos-User-*` headers are still believed; no door sends a token yet.

Ceilings, each named in its commit: a same-uid `rm` of the halt file, or the
halt bearer at Wing, lifts the halt (0cd9b0f52); an exec before the
thalamus's accept sample passes the peer check (2484a1dcc: closure is ruling
#9 or `nos-user-macos`); a shell as the operator reads what the read tool
refuses. `agents_separate_user` is false on this estate (estate-status,
2026-12-16), so spawned agents run as the operator too. For this session
the wave is friction and a record, not a boundary.

## 6. The push-time decision model (child 2)

`tools/nos-push` runs `tools/prepush-score.py` BEFORE `git push`:

1. **Deterministic signals first**, from the exact push range (HEAD commits no
   `<remote>/*` ref has), each with `file:line`, never the line itself.
2. **A small local model** (Ollama, keep_alive 0, no cloud) reads the signals
   plus a redacted, bounded excerpt and returns per-aspect scores 0–100 in
   strict JSON. Anything else is `UNAVAILABLE` — never a number.
3. Aspects are the checklist sections 1–6. Output: bar chart, evidence, both
   hashes; "checker changed in this push" is the top signal.
4. One JSONL line per run in `~/.nos/events/prepush-scores.jsonl` — scores,
   labels, hashes, range. No diff text, no reasons, no secrets.

**Advisory.** It prints and never blocks; `nos-push --strict` refuses at 70.
Three refusals at the border are deterministic, not scores: nos-push refuses
an agent session (`CLAUDECODE` set) pushing to dev or master (164276618) and
a commit carrying an attribution trailer (94d13f34a); the pre-push hook
refuses a raw push to dev/master without `NOS_RAW_PUSH=1` (1d3f72be9,
operator 2026-11-23). Each is an env var or a hook this session can unset or
bypass (§5): they stop a mistake, not an attacker.
These are **scores, not probabilities**: uncalibrated until the JSONL has
enough runs to compare against what the review later found.

**Measured 2026-11-08** (408 runs since 2026-10-04, one prompt, three checker
versions, `--strict` never used): 163 runs (40 %) reached 70. Deterministic
signals reached 70 in 15 of them; the model (hermes3:8b) did in 161. Not yet
compared with review findings: no labelled set exists. At that rate
`--strict` would refuse two pushes in five, so the model score must not set
`worst` on its own until it is calibrated, and committed data files
(`docs/llm/security/*.json`) trip text signals for persistence and secret
paths. Both are a checker change of their own (roadmap `prepush-score-calibrate`):
the model now lifts an aspect at most `MODEL_LIFT` (20) above its evidence, and
the notebook reads as prose. Replayed over the same runs: 24 of 412 reach 70,
every evidence-only red stays red.

**Measured 2026-12-16** (the `MODEL_LIFT` checker, sha256 `fb2cee72…`, 815
runs 2026-11-08 → 2026-12-16, prompt unchanged, hermes3:8b, `--strict` never
used): 43 runs (5 %) reached 70, 35 on evidence alone (session, laundering,
secrets aspects) and 8 by the capped lift; uncapped, the model would have
reached 70 in 210. 11 runs were `UNAVAILABLE`. The replay's rate held. Still
not compared with review findings: the operator's verdicts now have a table
(KEAP `immune-verdicts`, [immune-system.md](immune-system.md) §5), and this
review did not read it. No weight or threshold changed.

## 7. The monthly review

Re-read §4 against what shipped; compare a month of `prepush-scores.jsonl`
with what the PR review and incidents found (false reds, misses); retune
weights; then move `last_reviewed`. A review that changes nothing still moves
the date — it is a dated act, and the date is what the reader checks.

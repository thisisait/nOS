# Hidden fees

**Costs already incurred, not yet billed.**

A hidden fee is a decision that works today and charges you later: a mechanism
that fails silently, a shortcut that only hurts at scale, a value that is correct
until an unrelated thing changes. They are not bugs — a bug fails and you fix it.
A hidden fee *passes*, and then one day the bill arrives somewhere far from where
the decision was made.

The defining property, and the entry test: **nothing is failing, and nobody is
looking.** Almost every entry here was found sideways — while investigating
something else — because there is no signal that finds them on purpose.

## What belongs here

- A guard that can report success without having actually checked.
- A value that is right now and silently wrong after some future change
  (a version bump, a rename, a service being added).
- Something create-only where the world expects reconciliation.
- A cost that is invisible at today's size and structural at tomorrow's.
- A workaround that got spelled around once and will not be next time.

## What does NOT belong here

| Surface | Holds |
|---|---|
| [`active-work.md`](../active-work.md) | what to do **now** |
| the `nOS Roadmap` table | the prioritized forward plan — ask it with `tools/roadmap-status.py`; [`roadmap.md`](../roadmap.md) is the pointer and the v1.0 exit criteria |
| `~/.nos/security/remediation-queue.json` (`tools/rem-status.py`) | security findings, with severities — private since 2026-12-16; the git copy is frozen at cycle 125 |
| [`docs/doctrine/`](../doctrine/) | decisions already made and binding |

If a thing is failing, it is a bug — fix it or queue it. If it is planned work,
it is roadmap. This file is for the **third category**: known, not urgent, and
guaranteed to cost more the later it is found.

An entry graduating out of here is normal and good — it moves to the roadmap when
it becomes work, or gets closed by a gate that makes it fail loudly instead.

## Entry shape

One file per fee, `NN-short-slug.md`. Four things have to be in it; since
entry 18 they are section titles written for the specific fee rather than a
fixed set of headings, because the interesting part of a fee is usually the
mechanism and a fixed form kept burying it under boilerplate:

- **The fee** — what is being deferred, in one paragraph.
- **When the bill comes due** — the specific future event that charges it.
  Vague ("eventually") means the entry is not understood yet.
- **How it was found** — usually "while looking at something else". Worth
  recording; it is evidence about where our blind spots are.
- **What closes it** — the gate, fix, or decision. Not necessarily scheduled.
  Entries that close only part of a fee say which part, and keep
  `## What is still owed`.

## Index

| # | Fee | Bill comes due when | Status |
|---|---|---|---|
| [01](01-disabled-service-overrides.md) | A disabled service's compose override lingers on the host | ~~a service is toggled off and its dead config keeps merging~~ | **override half closed** (prune-disabled.yml); other resources open |
| [02](02-db-blind-healthchecks.md) | Healthchecks that answer without touching their database | a DB is reinitialised under a running container | **4 of 6 verified 2026-08-18**; hedgedoc fixed, superset is the open instance |
| [03](03-leading-digit-slugs.md) | A service name starting with a digit cannot be a KEAP node id | ~~someone adds a service whose name starts with a number~~ | **closed 2026-07-26** |
| [04](04-systems-docs-drift.md) | `docs/systems/` covers a third of the estate and targets dead paths | the skill router embeds them and starts routing | open |
| [05](05-keap-face-host-deprecation.md) | `KEAP_FACE_HOST` shim emitted for a pin we will leave behind | ~~`keap_repo_ref` moves past v1.21.0~~ | **closed 2026-07-21** |
| [06](06-removal-guard-drifts-from-deploy-gate.md) | Removal answered a question the deploy had stopped asking | ~~the write-gate and the remove-gate diverge~~ | **closed 2026-07-22** |
| [07](07-messages-that-outlive-their-mode.md) | Operator-facing text that outlived the mode it was written for | a flag changes and the sentence does not | open (4 paid) |
| [08](08-empty-stack-reads-as-success.md) | "No containers" read as "nothing to wait for" | a `compose up` fails and the health gate passes the emptiness | open |
| [09](09-untuned-vector-index.md) | The vector index is 8× larger than it needs to be | being paid now — 449 MB and an 8× slower embed pass | open |
| [10](10-cortex-organ-cannot-recall.md) | The cortex organ can typecheck but cannot remember | anything is built assuming the organ is where reasoning happens | open |
| [11](11-vendored-cortex-copies-drift.md) | Two implementations of one language, nothing compares them | ~~a KEAP change lands without a re-vendor~~ — **it already has** | **comparator paid 2026-08-18** (14 undeclared drifts); S5 open |
| [12](12-keap-image-tag-is-not-a-version.md) | `nos/keap:<version>` means "whatever the last build produced" | ~~a rollback is attempted~~ · a hand-pull mid-run | **tag paid 2026-08-18**; ingest handshake open |
| [13](13-per-user-db-without-enforcement.md) | A per-user database chosen by an unauthenticated parameter | the first user who must not read another's data | open |
| [14](14-a-long-run-cut-from-under.md) | A long run's paths change under it mid-flight | the next multi-hour run that outlives the tree it started in | open |
| [15](15-a-lineage-that-does-not-join.md) | The loop records a lineage whose first link does not join | ~~the first real autonomous run~~ | **write half paid 2026-08-16**; read half open |
| [16](16-an-agent-is-five-declarations-nothing-names.md) | Onboarding an agent is five declarations and nothing names the set | the next agent, at runtime, as one symptom naming one layer | **gate paid 2026-08-18** (found curator); one-source open |
| [17](17-php-tree-never-audited.md) | Wing's own dependency tree has never been audited | any CVE in it that matters more than a URL parser | open (1 paid) |
| [18](18-a-report-that-reaches-nobody.md) | Four agents wrote reports the operator inbox never received | ~~the first night an agent finds something that matters~~ | **closed 2026-08-22** (gate + WARN on a non-200) |
| [19](19-a-repair-the-reader-cannot-see.md) | A repair applied by hand is indistinguishable from drift | the next reader who trusts the queue over the estate | **gate paid 2026-08-22**; reconciliation open |
| [20](20-a-third-of-the-queue-is-closed-on-its-word.md) | 50 of 165 closed findings carry no evidence at all | an audit, or the first re-opened row | **ratchet paid 2026-08-22**; 50 rows open |
| [21](21-the-earliest-consumer-was-named-not-derived.md) | The earliest eager consumer of `{{ vars }}` was named, not derived | ~~the first full converge after a var moves~~ | **both halves paid 2026-08-22**; wholesale `{{ vars }}` open |
| [22](22-a-probe-that-could-never-pass.md) | A roadmap probe that counts prose can never reach the state its row waits for | being paid now — `sec-rem` read `contradicted` from the day it was filed | **closed 2026-08-23** (probe + gate); decisiveness unguardable |
| [23](23-a-pin-that-never-rendered.md) | A client TLS pin that resolved a role default out of scope, and rendered plaintext for nine weeks | ~~measured, 2026-08-22: the vault talking to its store in clear~~ | **fixed + 2 gates 2026-08-23**; live effect unverified until a converge |
| [24](24-a-version-written-down-not-read.md) | A pin's comment asserted a bundled app version nothing ever read back | ~~six weeks: two advisories recorded as patched were live~~ | **reader + gate + bump 2026-08-23**; the new claim is itself unverified |
| [25](25-a-repair-whose-trigger-was-superseded.md) | A lazy repair whose only trigger was a page view, superseded by a read-only reader | ~~110 h of a standing red the estate could have cleared itself~~ | **fixed + gated 2026-08-23**; lands on the next converge |
| [26](26-the-state-reader-read-an-event.md) | `red-status` counted UNREAD notifications, so a stale event rendered as current state | being paid now — 4 of 13 loud rows were true when sent and false since | **reader fixed + gated 2026-08-23**; supersede-on-emit owed (`notify-supersede`) |
| [27](27-a-guard-that-named-two-causes-and-knew-neither.md) | The tofu destroy guard named both causes of a destroy and could distinguish neither | ~~two converges: one on the original guard, one on a fix that read a task-scoped var~~ | **closed 2026-08-23** (attribute-then-refuse + a gate for the task-scope trap) |
| [28](28-a-setting-written-into-a-disconnected-channel.md) | A TLS setting rendered correctly and discarded by the driver's allow-list | ~~one plaintext backend of forty~~ | **closed 2026-08-23** (file, not URL) |
| [29](29-the-caveat-was-in-the-output.md) | A reader printed its own caveat and three consumers ignored it | being paid whenever a sample is read as a census | open |
| [30](30-two-places-to-declare-one-identity.md) | The GDPR controller identity is settable in `default.config.yml` and read from an env nobody exports | being paid now — the Art-30 register has said "unset" since it was generated | **false claim deleted 2026-08-29**; the channel is owed |
| [31](31-a-cutover-that-needs-the-proxy-we-stopped-installing.md) | Coexistence cuts over by reloading nginx, which the default install does not have | a cutover on a default install: track runs, vhost inert, module reports success | open — the audit's largest "cut" withdrawn once traced |
| [32](32-the-dashboard-counted-finishing-as-succeeding.md) | "Success rate" counted `status='idle'` — the process ending — as success | being paid now — the panel read 72.7% where the honest figure is 20.0% | **panel fixed + SQL gated 2026-08-29**; title-vs-query unguardable |
| [33](33-a-retention-horizon-measured-in-days.md) | The ledger's retention policy is expressed in days; its cost is in bytes, and no row is old enough for it to touch | paid as 1.19 GB in 36 days — 97% of Wing, 921 MB of it a column nothing reads | **payload bounded + gated 2026-08-29**; existing rows immutable (audit chain) |
| [34](34-the-answer-was-already-in-a-column.md) | A new panel judged `exit_code <> 0` as failure while `pulse_jobs.findings_exit_codes` already said which codes mean "found something" | a working detector ranked top of the failure list at 66.7%, 16 findings read as 16 faults | **both panels fixed + gated 2026-08-29**; no shared predicate for the next consumer |
| [35](35-an-authorised-discontinuity-per-converge.md) | post.yml ran the audit-chain anchor tool every converge, not after each OFF→ON toggle, so each converge minted a fresh segment anchor | 99 authorised discontinuities in five weeks where 2–3 were earned; nightly verify says ok:true across all of them | **minting stopped + gated 2026-08-29**; the 99 stay (they sign real history), and nothing reviews an anchor |
| [36](36-a-dry-run-that-invents-failures.md) | `command`/`uri` do nothing under `--check`; `\| default(0)` turns the absence into a measurement and the preflight refuses | `--tags wing --check` failed twice on a healthy host — wrong frankenphp version, dead daemon, both false | **two reads opt out + gated 2026-08-29**; 20 more of the shape listed, none measured |
| [37](37-a-deletion-that-passed-five-thousand-gates.md) | An over-engineering sweep deleted `VaultRequirement` beside the dead `RosterEntry`; `AgentLoader` still constructs one per `vault:` block | every scheduled AgentKit run dead rc=1 for 16 h — 5 174 gates green because nothing assembled a manifest through the real loader | **restored + converged + gated 2026-08-30**; the 4-classes-per-file PSR-4 ceiling stands |
| [38](38-a-backup-that-reported-ok-on-a-truncated-file.md) | keap-db upload branched on `test -s` because node's rc belonged to a trailing `while`; a truncated snapshot shipped as a good backup | 2 of 29 nights uploaded a corrupt object and logged OK — one found by the drill 7 h later, one never noticed | **producer opens the snapshot + gated 2026-08-30**; the two bad objects stay, and why node dies is unknown |
| [39](39-a-wet-test-that-passed-on-dns-alone.md) | The trunk's wet-test passed on name resolution, not on a service | ~~a probe stops accepting DNS as proof~~ — **it did, 46 days ago** | **partly closed** (PR #28); streak-vs-state and a tag-on-red gate open |
| [40](40-config-rendered-and-never-read.md) | Config rendered into a running container that never re-reads it | being paid every converge — 14 plugins, `failed=0`, old config serving | **closed for containers** (reload reconciler); host organs open |
| [41](41-five-gigabytes-nobody-could-read.md) | The estate's most complete request record, unrotated and untailed | being paid now — 5.2 GB in 38 days, unreadable by any query | **closed at the source**; the old file and a size reader remain |
| [42](42-the-repair-behind-the-gate-it-fixes.md) | The stale-config repair ran at the end of `main.yml` — behind the STRICT health gate that a stale config makes a container fail | 16 min of a blocked converge; latent under every config-file edit until the first real content change surfaced it | **repair moved before the poll + gated 2026-09-01**; the generalisation ungated, the probe still guesses causes |
| [43](43-a-tool-with-no-door.md) | The caddy's primary tool shipped complete, gated and unspendable — no agent token carried a cortex axis | would have 403'd on every call, for every agent, from day one | **paid the day it was found**; the live row still needs a converge |
| [44](44-healthy-inside-unreachable-outside.md) | Docker's host→container port forwarding fails partially; every service is healthy inside and unreachable from the host | ~40 min twice in one day, both spent proving the estate was fine; `nc`, `openssl` and the partial pattern each point somewhere else | **closed 2026-09-02 by Docker 29.4.2→29.7.2**, not by a restart; the smoke and hub gates now separate unreachable from 404 |
| [45](45-a-verify-that-only-warns.md) | stack_verify: every probe failed_when: false, summary a debug — a task named verify that could not fail the play | dead infra rode green converges through the step claiming to confirm it | closed 2026-09-03 — assert on _auto_failed + gate |
| [46](46-an-apply-that-always-succeeds.md) | blueprint apply is `\|\| true` twice over; the reader covers one surface of one engine | the Linux apply failed silently for three months (fee 08 §Closed) | half-closed — forward-auth reader + -u root live; RBAC/agents/enrollment/brand readers owed (roadmap authentik-blueprint-readers) |
| [47](47-a-watcher-that-could-not-deliver.md) | drift-watch exited 0 on a CRITICAL it could not deliver — the header said so as doctrine | a critical verdict nobody could learn of read as a clean run | closed 2026-09-03 — undeliverable critical exits 1, both paths gated |
| [48](48-an-authority-live-in-doctrine-blueprint-in-git.md) | doctrine said tofu is THE authority; the committed default is blueprint | a fork reads "tofu is live", gets blueprint | closed 2026-09-03 — both docs name the opt-in |
| [49](49-an-oidc-env-under-a-forward-auth-claim.md) | FreeScout: forward_auth since REM-192, but the OIDC env, module clone, README and gate docstring kept selling native OIDC | a client secret rendered for a module that cannot exist; four surfaces told the old story | closed 2026-09-03 — env+clone deleted, prose rewritten, gate covers it |
| [50](50-a-status-that-froze-as-unbuilt.md) | idea/11 said "design, not built" while the loop engine and 49 tests existed | a later agent would re-propose a shipped engine | closed 2026-09-03 — status says partial, names the open half |
| [51](51-a-ceiling-nobody-gates.md) | idea ceiling of twenty: 24 files, colliding numbers, eight unindexed, no gate | the surface that invented this ledger did not obey its own constraint | closed 2026-09-03 — all indexed + ratchet gate at 24, target 20; absorb pass open |
| [52](52-a-migration-that-certified-itself.md) | D2 declared role compose free of OIDC env; nodered still rendered client id+secret, and no gate existed | sixteen weeks of a "shipped" migration with a live counterexample | closed 2026-09-03 — env moved, D2 gated; spacetimedb issuer named as residue |
| [54](54-a-ledger-that-copied-a-ledger.md) | idea/09 said "13 entries; 2 closed" while this ledger held 44 | the inventing doc was 31 entries behind its own invention | closed 2026-09-03 — both lines point at ls, the drift recorded as the argument |
| [56](56-a-flag-with-one-writer-and-no-reader.md) | keap_nos_full_catalog: one writer, zero readers, admitted in RELEASE.md and kept | all-on.yml looked more complete than it was | closed 2026-09-03 by deletion |
| [58](58-a-fix-list-that-taught-the-old-probe.md) | the healthcheck FIXED list described the probe fee 02 replaced; the gate only checked block-presence | reverting hedgedoc to bare TCP would have passed the gate about its fix | closed 2026-09-03 — strings truthful, TCP-only sub-class recorded in fee 02 |
| [59](59-a-ceremony-billed-for-the-weather.md) | the librarian re-bought an identical corpus-diff gate failure three nights running (~110k tokens/night); the failing condition pre-existed its sessions and no export edge can close it from inside the loop | an outcome loop that cannot attribute a gate failure to its own work re-buys it nightly | open — export edge + upstream embed-queue fix are roadmap rows |
| [60](60-an-estate-that-remembered-its-own-setup.md) | first clean-machine deploy needed 12 fixes, each green on the long-converged estate (host setup left by earlier runs) | every new machine: a client, a fork, a reinstall | open — defects closed + gated; the clean-machine release MUST is an operator decision |
| [61](61-ceilings-that-do-not-say-they-were-hit.md) | four v0.17 limits (face 20k-row page cap, group_by >60 "other", setsid reader escape, delta null) answer normally when hit | a table past 20k rows, a group_by over >60 values, a daemonizing reader | open — upgrade paths in the ponytail comments |
| [62](62-measurements-that-pass-loosely.md) | bench param match anywhere in the chain, multi-turn iris cases unjudged, shards by count, CI converge setup copied x3 | two stages share a param; a slow shard; a fix lands in one CI copy | open — AST match, per-turn ledger, duration weights, composite action |
| [63](63-what-iris-and-the-medulla-do-not-see.md) | a run's report past 500 events is null, stop/end lost across a reconnect, cancel-after-close race, Pulse streams held whole, organ identity by argv prefix | a long sub-agent run; a thalamus restart mid-run; a flooding job | open — SQL type filter, rebuild on resume, ledger event, conditional UPDATE, bounded ring, pid from the service manager |
| [64](64-a-converged-estate-hides-the-missing-step.md) | a clean machine lacked 12 steps the converged estate already had: coreutils timeout, pyenv pin, /usr/local/bin, templated credentials, LaunchAgents, Homebrew 7 plist name, nvm node, scope mappings by name (x3), mkcert CA trust, FrankenPHP pin on macOS | every first install, the moment a new owner decides whether nOS works | closed per defect with a gate each; open as a class — the release-checklist MUST is the operator's call |
| [65](65-the-medulla-answers-the-edges-in-its-own-words.md) | four read-door edges answered unlike PHP (negative offset JSON 500, array filters ignored, member order), a stopped poller's last count, crawler re-walk after a history rewrite, O(n²) label placement | a caller that sends an array filter or relies on PHP's order; a rewrite of the watched history; thousands of labels | open — parity cases, ORDER BY, a timer thread, a date cursor, a grid |

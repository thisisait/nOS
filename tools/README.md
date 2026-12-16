# tools/

Readers, judges, limbs and libraries. The estate's doctrine lives in `docs/`;
this is the machinery that answers questions about it and acts on it. The index
is grouped by lexicon word (`state/genome/lexicon.yml`): a reader is a sense, a
tool that acts is a limb, and a library is not a body part.

## Where a new script goes

**The naming IS the structure, and it is load-bearing.** Every one of these is
referenced by path from CLAUDE.md, plugin manifests, pulse jobs, tests, docs and
the operator's memory — several hundred references in all — so a tidy-up that
moved files by category would break them for cosmetic gain. What holds instead
is a convention a reader can see from the filename:

| shape | means |
| --- | --- |
| `*-status.py` | a READER. Reports state, exits 0 whatever it finds, never writes. `--json` for a caller. An unreadable source is UNKNOWN, never green. |
| `nos-*` | an operator entry point — something a human runs by name. |
| `run-*.sh` | starts one bounded agent ceremony against the live estate. |
| `<family>-*.py` | one of a family: `loop-`, `roadmap-`, `devlog-`, `keap-`, `tofu-`, `ci-`, `sync-`. |
| `tools/<family>/` | a family with enough files to be its own directory and few enough callers to move (`retro-verify/`, `cc/`). |

Directories, and what is in them: `cc/` the control-centre pane registry ·
`retro-verify/` harnesses that reintroduce a defect and watch its gate go red ·
`workflows/` saved Workflow scripts · `git-hooks/` client-side push guards ·
`lib/` shell fragments other tools source · `orchestrator_hosts/` fleet host
definitions.

A new script that fits none of these is the signal to start a directory, not to
add a prefix: 24 are already shared by two tools or more (measured 2026-10-07),
and the table names only the families. Two rules that are not negotiable, because the estate has
paid for both: a reader may not write, and a script that cannot do its job must
not exit 0.

**This file is checked.** `tests/anatomy/test_the_tools_index_is_complete.py`
fails when a tool is added and not listed here — an index nobody maintains is
worse than none, because it reads as complete.

## Readers — what is true right now

A reader only reads: no mutating command, no file write, no POST/PUT/PATCH/DELETE,
no SQL that changes a table (`tests/anatomy/test_readers_section_only_reads.py`).
Each line here is a `reader:` node of the anatomy graph, a sense.

- `tool-census.py` — every tools/ entry point by body word (this index's section) and by caller (pulse, converge, ci, tool, agent, organ, operator, test, docs), from the files that name it; `--unused` the ones nothing runs, `--json` (row cli-limbs-inventory).
- `roadmap-stale.py` — READER: next/active roadmap rows whose work is already on dev (a merged `feat|fix/<slug>`, or CLOSED/SHIPPED/Built in/Propose: shipped in the body; never a row with open children). The loop skips them; the session reconciles. UNKNOWN when the board is unreadable.
- `agent-capability.py` — Derive each agent's nos-work:// capability address from its manifest (the routing projection).
- `agent-status.py` — What the agents are doing, and what came of the last ones.
- `advisory-status.py` — READER: which version pins and organ lockfiles sit inside a published advisory range: every `*_version`/`*_tag` pin routed by `state/genome/advisory-receptors.yml` (GitHub repo advisories, OSV), the thalamus/wing/face/cortex lockfiles through OSV querybatch, `tech:` pins through the cve.now feed, KEV/EPSS from cve.now by CVE id; exact ranges per release line. Each source and each advisory UNKNOWN on its own, never "no findings"; `--cache-dir` keeps ETags (`_advisory_cache.py`).
- `app-slots.py` — Which app names, subdomains and host ports are taken (manifest resolved through the layers, apps/ + drafts, roles, Traefik routes, `--live` listening ports) and whether one is free; `--free-port` the lowest free in range. Unreadable source = UNKNOWN, `free: null`. Iris's propose_app and `nos_app_parser --estate`.
- `app-version.py` — What each container actually RUNS, against what the pin says it bundles.
- `workload-digest-status.py` — READER: image ID per running container vs the converge's record (`~/.nos/workload-digests.json`); a changed one is DRIFT (red). UNKNOWN without a record or docker.
- `awaiting-operator.py` — What is waiting for a HUMAN right now, across every source that asks for one, `tools/handoff.py` entries included; Iris cards from e2e testers or sessions ended `--expire-days` (7) ago are listed apart as expired. `--json --full` adds ids and source fields (`--json` keeps the thalamus-shell item keys).
- `container-status.py` — READER: which containers Docker keeps restarting — restarting now, or restarted by its policy within the hour (a crash loop reads `healthy` between deaths: Loki 2026-10-29, 741 restarts); red-status lists them; UNKNOWN when docker does not answer.
- `net-raw-status.py` — READER: which running containers still hold NET_RAW (not in CapDrop, re-added, or privileged) — the effect check for cap_drop (row net-raw-drop-audit); UNKNOWN when docker does not answer.
- `converge-status.py` — READER: how the last converges ended: one line per PLAY RECAP in `~/.nos/ansible.log` (+ rotated), ok/changed/unreachable/failed/skipped and duration; a playbook pid with no recap = `no recap (killed or still running)`; no other log line, host or user; `--json`.
- `host-patch-status.py` — READER: does this Linux host run what it installed: `/var/run/reboot-required` older than a day (`reboot pending N days`), a running kernel older than the newest in `/boot`, `-security` upgrades `apt list --upgradable` still lists; red-status lists them; UNKNOWN off Linux or when a source does not answer.
- `storage-status.py` — READER: each storage kind nOS and its agents grow outside the estate (`state/genome/storage.yml`: job scratch, transcripts, build caches, one-way copies, pre-blank and hold copies, agent logs, scanner DBs, the exit audit), its size (disk blocks, as `du -sk`) against its budget, OVER when past it or when one file passes its `file_ceiling_mb`, what `nos molt` would shed with the size left, and what a `proposal` (a rule awaiting the operator's ruling) would shed; an unrenderable root, an unreadable tree (the first path named) or an unknown molt rule is UNKNOWN and sheds nothing; a remote restic_repo prints as its scheme, a config that does not parse by file and line only; `--json`.
- `docker-pressure-status.py` — READER: is the Docker VM short of memory now (`/proc/pressure/memory` full avg60 vs `docker_memory_pressure_max_full_avg60`; on macOS via a throwaway alpine container); starved = red with the top 5 containers, UNKNOWN when unreadable. main.yml refuses a converge on its verdict.
- `caddy-status.py` — Can the caddy answer, is the ear listening, and what did it hear.
- `brew-pin-status.py` — How old is the version brew wants to give us, and is it old enough to adopt?
- `cortex-status.py` — What the cortex organ is, all of it — not just the part KEAP serves.
- `cortex-drift.py` — Compare the vendored cortex organ against the KEAP tree it was cut from.
- `doctrine-cite.py` — Resolve every doctrine citation in the estate — or say exactly which do not. `--file REL --json` is the editor contract (`tools/ssot-cite-vscode/`).
- `graph-communities.py` — Computed communities vs the declared `stack`/`layer` axes; prints only the disagreement (docs/adr/0002-graphify-borrowings.md §2).
- `graph-report.py` — What the anatomy graph's SHAPE implies: god nodes, isolated nodes, and which measured edges cite a file that has moved since.
- `body.py` — What am I part of: the estate as a body plan — genome, cell, tissue, organ, organ system, organism, habitat, then sense, limb, memory, law, reflex — counts and hubs, or one node and what it touches. Levels come from state/genome/lexicon.yml; reads state/body-plan.json; UNKNOWN when unreadable.
- `septum-status.py` — The septum between the person's data and each client's: `client_scope:` per KEAP table def (red when missing or `unresolved`, warn when a personal table is not private), parties by role and how many rows of each scoped table walk to which client (red on orphan rows whose ref target is gone, and on a live table whose visibility is not its def's — KEAP may set it on create only; warn on rows whose path reaches no `book_owner`); KEAP unreachable = UNKNOWN. A declaration only — KEAP isolates no rows yet.
- `tissue-status.py` — Which tissues the estate declares (state/tissues/), their members, and whether each holds: schema, every id resolved, Article 30 inherited complete. Also the loader anatomy-graph-gen imports.
- `router-status.py` — The WAN router as a declared estate fact: presence probe + intent from state/habitat/router.yml; UNKNOWN when it cannot look.
- `kiwix-status.py` — READER: per local ZIM, the newest dated file of the same book in the Kiwix OPDS catalog: current, behind N months (naming the file) or gone upstream; downloads nothing; an unreadable catalog makes every book UNKNOWN; a missing library dir is UNKNOWN. Files the role saves under a fixed name (`kiwix_init_zim_dest`) carry no date and read `undated`.
- `signing-keys-status.py` — Which signing keys this host's agent holds (Secretive's Secure Enclave socket on macOS, else $SSH_AUTH_SOCK, so a forwarded agent on the DGX), where each lives (secure-enclave / fido2 / unknown), and which tracked `*.allowed_signers` line pins it; a pin not held here is said, an unreadable agent is UNKNOWN. Never sees a private key.
- `crypto-status.py` — What cryptography the estate actually negotiates: every routed hostname (nos-smoke's resolver) and every port published beyond loopback, handshaken with OpenSSL >= 3.5; plus the ssh client's first key exchange, Tailscale's version and thalamus's rustls provider, and whether the edge serves the newest certificate acme.sh installed. CLEARTEXT / CLASSICAL / STALE are red (red-status), WEAK (RSA-2048 certs, TLS 1.2 accepted) is reported; no OpenSSL >= 3.5 = UNKNOWN.
- `e2e-status.py` — What the last estate e2e run (tests/e2e/estate) said, read back from `~/.nos/e2e/results.jsonl`: counts, the failing nodeids, age (red past 7 days); UNKNOWN without the record.
- `ci-tier-status.py` — Has each bonus CI lane (one manifest stack) been green on GitHub within 7 days; RED when not, including no run; UNKNOWN when `gh` is unreadable.
- `test-tiers.py` — Which CI tier (T0, core, a stack) owns each anatomy test, and each stack's bonus lane: install flags + trigger paths, derived from the manifest, profiles/core.yml and plugins; `--select` prints the workflow matrix.
- `elsewhere-status.py` — Estate work happening OUTSIDE the control centre, and how to get to it.
- `estate-status.py` — What is TRUE right now, across the three places a fact about nOS can live; plus organ identity (language, runtime, run-as uid) per host organ (`--identity`).
- `services-status.py` — What nOS offers: every manifest service, its resolved install flag (null when Jinja/undeclared) and hub_card description; Iris's estate_services catalogue. Exit 0; unreadable sources in `unknown`.
- `nos-guide.py` — How do I do X with nOS: the top 3 doc passages (docs/systems, nos-cli, README, glossary, profile headers; cs/en) and, for a named service, the config.yml line and the derived `nos --tags` converge/verify; Iris's nos_guide. Runs nothing. Exit 0; unreadable sources in `unknown`.
- `face-wiring-report.py` — nOS-face wiring report — the hard-doctrine linter for the web-desktop shell.
- `origin-lock-report.py` — READER over one checkout's lockfiles, given as paths: composer.lock (`packages` + `packages-dev`, `require` edges, `abandoned`) and package-lock.json v2/v3 (`packages`, npm's nearest-`node_modules` resolution, `deprecated`); dependency cycles and dead packages, names clipped; a missing, malformed or escaping file is UNKNOWN; no network, subprocess or write; `--strict` exits 3 on a finding, 2 on UNKNOWN (row git-origin-watcher, slice 1; fixtures `state/fixtures/origin-watch/`).
- `dep-contract-status.py` — READER: does the running Gitea still answer the way nOS stands on it: the `relies_on:` block of the gitea-base plugin (GET paths, the fields nOS reads, saved answers under `state/fixtures/dep-contracts/gitea/`), one line per endpoint holds / CHANGED / UNKNOWN; GET only, token in a header, values never printed (row plat-dep-contracts, a trial on one app).
- `identity-status.py` — identity-status — the declared account roster vs what each realm holds.
- `rbac-status.py` — The permission genome (`state/genome/permissions.yml`, descriptive) as capability × role, then each enforcement point's literal (Wing PHP consts, face/cortex TS consts, Jinja tier expressions, `authentik_rbac_tiers`, agent and Bone scopes) that disagrees with it, by file:line; a point it cannot read is UNKNOWN. Repo only (`--root`), never the live estate.
- `loader-vars-report.py` — D1 scoping tool (2026-06-11) — the plugin-loader variable contract.
- `loop-status.py` — Which weakness sources actually produce proposals, and what came of them. `--loop sere|<id> [--since DATE]`: one loop's record — ledger verdicts by gate_set/result, judge runs not passed and awaiting states (SERE), pulse_runs + held jobs + job_readiness (any loop); `registered: false` when no job exists; each source UNKNOWN when unreadable.
- `geo-status.py` — READER: rows per geo layer counted back from PostGIS, last load beside it; UNKNOWN when unreachable.
- `npm-ioc-scan.py` — Cross-check every installed npm package against a published IOC list.
- `plugin-wiring-report.py` — Plugin wiring report — capability matrix + contract checks.
- `permission-status.py` — What macOS will and will not let this estate do, in one place.
- `red-status.py` — What is red on this estate right now.
- `undeclared-status.py` — What runs on this host that nOS never declared: launchd plists/labels, exposed or Docker-published ports, crontab — vs sets derived from the graph, manifest (`host_programs`) and rendered compose; the owner's own software is declared in config.yml as `habitat_processes`.
- `santa-status.py` — What Santa (monitor mode, `install_santa`) saw execute outside the declared trees (Pulse runner trees + OS/Homebrew/Applications), any DENY, and a mode other than Monitor; UNKNOWN when the log or santactl is unreadable.
- `openhuman-status.py` — Is OpenHuman on this Mac set up to stay on this Mac: per profile (`users/*/config.toml`) privacy mode, analytics, updaters, model route, memory and background routes, cron; the active profile's session, onboarding, tool list, imprint; MCP servers (RED if the RW token is in them), install, running, any non-loopback socket (`lsof`), and a second Ollama (another binary, or a port other than 11434); UNKNOWN without a config or a running process. `--selftest` needs no app.
- `thalamus-status.py` — Is the thalamus up: its socket (a socket, mode 0600), the launchd job, the ledger (readable, dir 0700) and its last session; UNKNOWN when a source cannot be read. `--tags thalamus,verify` fails on any line not OK.
- `iris-trace.py` — What Iris did, turn by turn, from the thalamus ledger (read-only): the person's turn, each tool call with compact args, ok or the error, Iris's first line, approvals, stops; newest last. `--follow`, `--session <id>`, `--since 10m`, `--json`. The operator's eye: agents never open ledger.db. UNKNOWN when the ledger cannot be read; the cc window `trace`.
- `tailscale-status.py` — Can the tailnet reach nOS by name (`nos_edge: lan_tailscale`): Tailscale installed, up, hostname, the `nos_lan_ip/32` route advertised vs approved, `dig @nos_lan_ip` answering, Funnel (RED when on); UNKNOWN without the CLI. Cannot see the tailnet's split-DNS setting (no API key by design).
- `managed-status.py` — Every managed dir: what a blank does to it × what the backup does with it, one table from the artifacts (`--gaps`, `--json`; the cc pane `managed`).
- `stale-config-status.py` — Containers running config the estate has already replaced.
- `rem-status.py` — What the security queue says, right now.
- `roadmap-status.py` — What the roadmap says, right now. `--row SLUG`: one row — columns, body, children, spec and frontier verdict.
- `symbiont-status.py` — Where each symbiont (running container) keeps what: its mounts and the disk each lands on, and the files it writes outside them (lost on recreate). docker ps/inspect/diff only.
- `skill-status.py` — What is on the shelf, who should be holding it, and who actually is.
- `snapshot-status.py` — Is there a net under the next converge, and what exactly does it hold?
- `stuck-status.py` — What has STOPPED MOVING — which is a different question from what is broken.
- `tls-uptake.py` — How much of the datastore traffic on this estate is actually encrypted.
- `view-contract-drift.py` — Compare the face's `TableView` against KEAP's `viewMetaSchema`.
- `usage-status.py` — What each model budget has been spent on, and what is left.
- `wing-status.py` — What Wing actually is: every table, who writes it, who reads it, what it costs.
- `nos-pane.py` — One control-centre pane. `nos-cc.sh` runs several; you can run one anywhere.
- `work-assignment.py` — Derive a currentState row's nos-work:// assignment address + match it to capable agents.
- `workflow-tree.py` — Draw a workflow definition as a tree, with live progress if a run is going.
- `agent-report.py` — agent-report.py — print an agent's real report, losslessly.
- `aggregator-dry-run.py` — D3 — Authentik aggregator dry-run + parity report.
- `moderation-drain.py` — PREPARE a weekly KEAP moderation batch: classify proposed briefs into retarget/human-review/per-domain batchable fills with a deterministic spot-check (9/10). Reader only — drafts the plan; apply is the operator's (human /api) + the dump.mjs backport.
- `keap-semantic-search.py` — Semantic search over the estate's knowledge from the shell: a thin reader over KEAP's hybrid /agent/v1/search/semantic (query embedded + vector_top_k over the libsql embeddings + lexical + graph). Reader only; adds no vectors (no drift). Covers taxonomy/capture/note/object — DataTable rows once KEAP embeds them.
- `ares-dtt.py` — ARES + ADIS lookups → party-registry-status row payloads. Oracle the gate scores; the live writer is the n8n ARES pack.
- `e2e-plan.py` — What the estate promises a user, rendered from the manifests — the E2E plan.
- `nos-secret.py` — nos-secret — the operator's reader for the derived credential map (P1).
- `gdpr-records.py` — Emit GDPR Article-30 records as a JSON array (machine-readable sibling of
- `pin-latest-scan.py` — What is each image pin missing, measured against its registry.

## Judges — a verdict, given as an exit code

A judge reads and answers pass or fail. Its gate sets in `state/judge-sets.yml` are
the graph's `judge:` nodes; these scripts are not graph nodes.

- `workflow-lint.py` — Refuse a workflow script the runtime would reject — before it spends anything.
- `invoice-identity-scan.py` — READER over the live invoice table: duplicates (same book/seller/document), twins (one document in two books) and drift (a slug that is not the derived identity). rc=3 on findings, UNKNOWN when KEAP is unreadable. Blind to a duplicate hiding behind a party fork — says so.
- `caddy-wording-coverage.py` — can the verbaliser SPEAK every opcode+operand pair the registry allows? Static, no model, no KEAP; exit 0 iff 100%.
- `caddy-entity-collision-check.py` — three-bucket grader for entity-resolution collisions. Defaults to a STUB resolver: it tests the GRADER, not resolution quality.
- `test_report_chain_synth_gen.py` — the generator's own validator, runnable standalone; gated in CI by tests/anatomy/test_report_chain_synth_is_gated.py.
- `orchestrator-acceptance.py` — The four-item acceptance test every candidate orchestration host must pass.
- `apgar.py` — Apgar: score a newborn model on the ONE page it sees first (the imprint): questions from `state/apgar.yml`, answer key derived from the sources at run time, scored by exact-identifier F1 on the `Qnn:` line outside any model (`score` never calls one); `ask --no-imprint` is the control and `score --control` prints the lift per family; unreachable backend = UNAVAILABLE (exit 2), a reply outside the format = a recorded low score (exit 1). `ask` is a manual, operator-run live path.
- `prepush-score.py` — Score what a push would carry before `nos-push` pushes it: deterministic signals (file:line) per threat-checklist section 1-6, then a small local Ollama model's per-aspect scores (UNAVAILABLE on failure, never a number); bar chart, checker+prompt SHA-256, one JSONL line in `~/.nos/events/prepush-scores.jsonl`. Advisory; `--strict` refuses at 70.
- `local-model-bench.py` — Measure a local model on the one job the estate has for it, with code as judge.
- `nos-smoke.py` — nos-smoke.py — post-run web-UI smoke test for nOS.
- `job_readiness.py` — Can this job succeed here? Needs from the agent backend, claude spawners and `needs:`, against the resolved config + `claude`/`ollama list`. `--job`/`--agent` = fire-time gate (exit 78 + `HELD:` on stdout; a `WARN:` line never holds); bare = table; `--verify` exits 1 only on a need the config requires and the host lacks. Imported by the vision loops.

## Limbs — tools that act

Each line here is an `effector:` node of the anatomy graph, a limb: it writes,
posts, restarts or renders something.

### Estate state, renders and records

- `immune-drill.py` — the immune drill: plants inert samples in a temp tree, runs the estate's own detectors (gitleaks with this repo's config, clamscan on an EICAR file), records caught / missed / UNKNOWN, removes every sample (row immune-drill-known-samples). Operator only.
- `current-state.py` — The claim board's WRITE side: file/claim/release/progress; a claim is refused unless the match says you are capable.
- `geo-load.py` — Load ČÚZK open data (RÚIAN address points, INSPIRE parcels + buildings) for the configured kraje into PostGIS `geo`; staged + swapped per layer.
- `geo-project-sites.py` — Nightly one-way projection of KEAP party-site rows (+ ARES seats) into PostGIS `geo.party_site`; `--erase-party` for GDPR (called by digest-teardown).
- `atlas-refresh.py` — Pulse job: nos-atlas "nOS job contract" (read-only reader snapshot → generator) into GeoLibre's `plugins/nos-atlas/live`.
- `maps-style-vendor.py` — Vendor an OpenFreeMap style for the offline tileserver: every source, sprite and glyph made local, labels `name:cs`.
- `profile-builder-build.py` — Build the static profile builder (`_site/profile-builder/index.html` on release tags): seven steps (this computer incl. one timezone, web address, organisation & security, services with a RAM/disk estimate and a nearest-profile hint, backup & mail, people — the operator, test users, `nos_extra_identities` — and download) → a tailored config.yml plus a one-line credentials.yml for the password prefix. Data from default.config.yml + profiles/ + state/manifest.yml categories + plugin hub_cards + each role's compose (via registry-reach's discover()); `--image-lock` marks an OFFLINE build, `--config` resolves it against an operator config.yml. One self-contained file: test locally with `tools/profile-builder-build.py --out ~/nos-profile-builder && open ~/nos-profile-builder/index.html`. Page in tools/profile-builder/.
- `reload-stale-config.py` — Make a running container read the config the estate rendered for it.
- `workload-digest-record.py` — main.yml post_task: writes the record workload-digest-status.py reads (image ref, ID, repo digests, source commit of local builds).
- `operator-tasks.py` — Pulse job: ring the operator once (Wing inbox, HIGH to ntfy) when a task in `state/operator-tasks.yml` has its condition reader turn true; `--apply` writes, default dry run.
- `rem-dispose.py` — Write a REM disposition into the operator's `~/.nos/security` notebook; never touches the scanner's queue.
- `rem-retire.py` — List the pending REM rows whose recorded fix already runs (discovery-scan's probe B); `--confirm`, the operator's, resolves them through rem-dispose.py with the evidence. Never from a converge, Pulse or the loop.
- `task-types-render.py` — Render AGENTS.md (the task-type contract) from state/genome/task-types.yml.
- `vendor-keap-contracts.py` — Re-vendor KEAP's table schema (pinned to keap_repo_ref) for the schema-pin gate.
- `raw-archive-probe.py` — Does the S3 endpoint honor Object Lock COMPLIANCE, or only accept the headers? The live run PUTs one locked object that cannot be deleted before it expires.
- `discovery-scan.py` — Discovery: find two representations of one fact that disagree.
- `anatomy-measure-margins.py` — Measure the nightly chain's temporal margins, and restamp the declared edges.
- `agent-token-status.py` — agent-token-status — can each declared agent client mint a token RIGHT NOW.

### Control centre — the tmux session and its panes

- `nos-cc.sh` — the terminal control centre.
- `nos-statusline.sh` — one line of estate truth, for the tmux status bar.
- `nos-watch.sh` — render a reader's CURRENT OUTPUT on an interval, in place.
- `wf-panel.sh` — put the workflow tree in the nos-cc panel, and nowhere else.
- `efferent.py` — the efferent queue: commands handed to the operator as KEAP rows (add / list / show / tick); never runs a command, a row closes only when its allow-listed reader saw the effect. The `efferent` pane reads `list --json`.

### Agents and the loop

- `handoff.py` — `add --kind land|converge|tag|release|decide --title --evidence landed:<branch>|deployed:<sha>[@rt]|tag:<repo>@<tag>|manual`: what an agent leaves for the operator, appended to `~/.nos/handoffs.jsonl` (NOS_HANDOFFS); `list`; `done <id>` closes manual evidence only. Refuses a secret-shaped field. `awaiting-operator.py` lists open entries until a reader sees the effect.
- `hq-sync.py` — One deterministic artifact batch file (`~/.nos/hq-sync.json`) for the HQ page's `waiting` collection from `awaiting-operator.py --json --full`: allow-list handoff/question/Iris card only, scrubbed, no session ids; deletes ids gone since `~/.nos/hq-sync.state.json`, none when a source was UNKNOWN. Never writes to the page.
- `iris-bench.py` — Score Iris from the thalamus wire alone (cases in `state/fixtures/iris-bench.yml`): tools, kinds, count = matched, sourced charts, time, cannot-see, no proposal; rejects every approval, writes only `~/.nos/bench/iris-bench/last-run.json` (or `--out`); NOS_LIVE=1 or `--offline --sock` (fake).
- `loop-bench.py` — Judge the roadmap loop by its artifacts (cases in `state/fixtures/loop-bench/artifact.yml`): `--artifact` over a git range + the loop's ledger, notes and top-to-loop, code as judge, pass/fail/no_data; `--out` provenance, `--compare` paired McNemar; writes only `~/.nos/bench/loop-bench/`. Not a gate; the loop never reads it.
- `loop-branch-guard.py` — `<base> <head>`: the loop commits in that range that touch held paths (tests, gates, the ratchet, `.claude/`, CI workflows, push guards, operator files); exit 1 when any. /roadmap-integrate runs it first (operator 2026-11-26). `--self-test`.
- `oneshot-poc.py` — One-shot PoC: a small model answers a battery of constrained questions, a compiler turns them into a thalamus tool plan, a dry run validates it against `state/fixtures/oneshot/thalamus-tools.json` and the iris-bench checks; traces every question; offline fakes, Ollama only on NOS_LIVE=1.
  - Local Clef-flash on a Mac (16 GB+), **operator-run, third-party code: review it first**:
    1. `pip install "mlx-vlm>=0.7.4,<0.8" huggingface_hub` (in a venv of your own)
    2. `hf download mlx-community/clef-flash-4bit --revision <pinned sha>` (about 6.2 GB; pin the sha you reviewed)
    3. Read `clef_mlx.py` (and the joint-head code it loads) before running it.
    4. `python clef_mlx.py serve --port 8000` (127.0.0.1, no auth, one request at a time)
    5. `NOS_LIVE=1 python3 tools/oneshot-poc.py --backend http --base-url http://127.0.0.1:8000`
  - Local d3-flash (9B) / d3-mini (4B), vLLM-SR Decision 3.0, Apache-2.0, **operator-run, review first**:
    1. Faithful path (the GGUF card's own line, needs llama.cpp with ggml-org/llama.cpp PR 30383): `llama serve -hf ggml-org/vllm-d3-flash-GGUF` (or `vllm-d3-mini-GGUF`); it serves `/v1/systemone` with a probability per option.
    2. `NOS_LIVE=1 python3 tools/oneshot-poc.py --backend d3 --base-url http://127.0.0.1:<port it prints>` (default 8899 = `vllm-sr serve -e vllm-sr/d3-flash`).
    3. Ollama path, unverified: `ollama pull hf.co/ggml-org/vllm-d3-flash-GGUF:Q8_0` (Ollama's generic hf.co syntax, not on the card), then `NOS_LIVE=1 python3 tools/oneshot-poc.py --backend d3-ollama --decision-model hf.co/ggml-org/vllm-d3-flash-GGUF:Q8_0`. The GGUF declares non-causal attention and a code readout; Ollama chat may run it causally, so answers can drift from d3's, and they are one-hot (uncalibrated).
    - Structured output (`format`) works on Ollama's llama.cpp engine (GGUF), not on its MLX engine (HTTP 501, mxfp8 models); `--format-mode auto` falls back to plain chat there.
  - Workers AI / TypeSafe are cloud processors (US): `--allow-remote --token-env <VAR>` only with a DPA and an Article 30 entry.
- `loop-diff.py` — Build a valid unified diff from a replacement an agent can state in words.
- `loop-graph-gen.py` — Compile the loop harness from ledger.py into loop-graph.json (the Planner Loops view + its gate).
  - `--validate <file>` checks one loop manifest (exit 1, every reason on stderr); discover-pulse-catalog.py schedules no loop it refuses.
- `loop-pr.py` — The loop's driver: what happens after the judges say pass.
- `loop-propose.py` — The loop's ENTRY: hand one reported weakness to a model that may propose.
- `loop-tick.py` — One `loop-ticks` row per loop / watch / top tick, every field checked against the table def, reason scrubbed to 300 chars; append-once, a role writes only its own; dry run without KEAP_AGENT_TOKEN_RW. Exits 0 written · 2 refused · 1 write failed.
- `loop-review.py` — The reviewer: the only thing in the loop permitted to merge.
- `night-watch.py` — What we said the night would do, beside what it did.
- `nos-ops-harness.py` — nos-ops measurement harness — WHERE does the chain/tool-use boundary sit?
- `run-agent.sh` — tools/run-agent.sh — run an AgentKit agent against the LIVE estate.
- `run-journeys.sh` — tools/run-journeys.sh — run the e2e journeys against the LIVE estate.
- `run-playwright.sh` — tools/run-playwright.sh — the Playwright e2e suite on a host without node: provisions the tester on the host, runs the matching Playwright image, tears down.
- `run-librarian.sh` — operator-driven knowledge judgment (cortex Layer 2)
- `run-phase5-ceremony.sh` — operator-driven conductor self-test (Anatomy A8/A9)
- `run-surveyor.sh` — operator-driven surface survey (Anatomy A20)
- `run-upgrade-architect.sh` — operator-driven recipe authoring (W5-B5, 2026-05-27)

### Roadmap, devlog, docs

- `design-sync.py` — Vendor the AIT design system (thisisait/design tokens.json + components.css) and regenerate its consumers (the nos-cc theme, the face tokens); `--check` diffs only.
- `devlog-compile.py` — devlog-compile — validate nos-core devlog entries, emit the committed bundle.
- `devlog-post.py` — devlog-post — publish a devlog entry to an ON-SITE namespace via WP REST.
- `devlog-release.sh` — mechanical pre-flight for a release cut.
- `devlog-render.py` — devlog-render — static site generator for the nos-core devlog.
- `roadmap-apply-view.py` — Apply the roadmap definition's `view:` block to the live table.
- `digest-teardown.py` — Tear a bundle/fixture's rows down leaf-first (inverse of seed-bundle.yml); referrers-gated so shared rows survive. From-blank reset + agency client-data removal. Dry-run by default.
- `digest-import.py` — The importer harness round-trip + first reference importer (CSV counterparties → EN-16931 party table): parse → normalize → GATE → absorb (upsert by deterministic party-ico slug). Dry by default; --absorb writes.
- `digest-import-repos.py` — Second digest importer (git repos → repo/application/package chain); owners resolved to the party table (dedup, never mint). Dry by default; --absorb writes, --fixture-mode resolves synthetic IČOs.
- `digest-import-isdoc.py` — Third digest importer (ISDOC e-invoices → invoice facet); seller AND buyer resolved to the party table (dual resolve, never mint). Dry by default; --absorb writes, --fixture-mode resolves synthetic IČOs.
- `digest-import-vision.py` — Fourth digest importer (vision-extracted invoice sidecars → invoice facet); VisionImporter(IsdocImporter) overrides only parse(), inheriting normalize/compose/_resolve. An unverified or below-confidence-floor sidecar is skipped in parse() and never reaches absorb. Dry by default; --absorb writes, --fixture-mode.
- `gen-invoice-images.py` — render those stand-ins as JPEG intake whose data matches the seeded party table.
- `invoice-vision-pipeline.py` — joins the two invoice-pipeline one_shot agents end to end: invoice-vision-ocr (image → OCR text) feeds invoice-extract (text → ISDOC record) via two `run-agent.php` calls, then writes the `.extract.json` sidecar. Every field is stamped confidence=0.0 (no logprobs in this transport yet), so a pipeline sidecar always lands in the operator-verify queue.
- `invoice-vision-intake.py` — Pulse sweep: extract incoming images, upsert pending-invoice-verify for held sidecars. Does not book.
- `invoice-verify.py` — approve / reject / onboard a pending-invoice-verify row (HMAC table.upsert). Batch: POSTs KEAP; the next digest-import-vision --absorb honours it.
- `offboard-book-owner.py` — Erase one client's book (book_owner slug): dry-run plan, `--confirm` rmtree inbox + KEAP DELETE leaf-first. Espo Account stays operator-run.
- `espo-party-sync.py` — KEAP party table → EspoCRM Account; join key `nos:party:<slug>` in description. Dry-run default; `--write` autowires Espo's bootstrap admin from the running container (same credential the OIDC PUT uses).
- `cnb-dtt.py` — parse ČNB denni_kurz.txt and project onto a DTT schema; optional --push to KEAP. Oracle for the n8n ČNB templates.
- `digest-import-doli.py` — digest importer (hydrator): Dolibarr thirdparties (IČO required) → KEAP party / party-tax-identity through the digest gate. Reads the MariaDB schema directly, never Dolibarr REST; Bone is not a hydrator. Dry by default; --absorb writes.
- `n8n-pack.py` — the n8n pack contract in one tool: `lint` (docs/doctrine/n8n-packs.md §8 gate), `encryption-key` (REM-202 adopt-or-mint), `sync` (post.yml harvester — upsert graphs keyed on meta.nos.id, inject nos-keap-rw), `watch` (Pulse exec reader: staleness vs cron, UNKNOWN when n8n is unreachable).
- `derive-postings.py` — The invoice→ledger tie: reads invoices + accounts from KEAP, derives one BALANCED journal entry per invoice from --own-party's books (double-entry, gated). Dry by default; --absorb writes.
- `keap-apply-view.py` — Apply a KEAP table definition's `view:` block to the live table for the digest OUTPUT tables (invoice, account) — same refuse-before-write / verify-by-reading discipline as roadmap-apply-view.py, kept separate since those UNSEEDED tables are importer-populated, not playbook-seeded.
- `party-graph.py` — The kmenová-data (master-data) view: walk the live rowRef graph around a party (facets + derived rows) and render it as mermaid; --dump json is the {nodes,edges} a face graph view consumes. Reader only.
- `roadmap-apply-columns.py` — Reconcile a NAMED column's shape (kind/options) from the roadmap definition to the live table; per-column, never touches the column set.
- `roadmap-extract.py` — One-time: live roadmap table → per-row `<slug>.md` files in the PRIVATE seed repo.
- `roadmap-seed.py` — Seed / --sync the roadmap table from per-row files in the private seed repo (NOS_SEED_DIR).
- `roadmap-update.py` — Move a roadmap row's CLAIM. Not its verdict — that has a different writer.
- `roadmap-verify.py` — Write a roadmap row's VERDICT — which is an exit code, never an argument.

### KEAP / cortex

- `cortex-seed-fixtures.sh` — give the corpus diff something to measure
- `keap-branches-to-canonical.py` — Convert a fable branches-authoring JSON (structured pillars+blocks for empty
- `keap-fable-bundle.py` — Generate the raw-data bundle for the fable ontology-review pass.
- `keap-fable-to-bundles.py` — Transform the fable ontology-review output into per-domain import bundles.
- `dtt-capture.py` — File an idea/plan/spec into dtt as a per-row seed file in the private repo (the /dtt-capture skill's machinery).
- `dtt-table.py` — Per-user DataTable verbs from the shell (list/create/share/visibility) through the KEAP identity outpost; the `nos dtt` table surface on the DGX recipe.
- `paperclip-company.py` — A Paperclip company declared in its repo (`ssot/company.yml` + `agents/<name>/AGENTS.md`) made real through Paperclip's API: names, roles, model, budget, concurrency, paused/active, prompts (`login`, `plan`, `apply --confirm`).
- `keap-tables.py` — Every KEAP DataTable (rows + history) to a bundle before a blank and back after it (`nos dtt export|import`, dry run unless --confirm); the blank runs both.
- `morning-verdict.py` — What each reader said this morning, one `morning-verdict` row per reader (the reader's own verdict, never a second judge; UNKNOWN on no answer in 60 s); Pulse `keap-base:morning-verdict` runs `--write` at 07:10 UTC, exits 0 / 10 RED / 11 UNKNOWN / 1 write failed.
- `chronos-dtt.py` — chronos stories and turning points → the KEAP DataTables chronos-story / chronos-pivot for Iris (contract `files/anatomy/contracts/chronos-keap.yml`); dry run unless --absorb, `--watch` reports chronos's lasting problems (Pulse `chronos-mirror-base`).
- `keap-recall-queries.py` — Emit the KEAP recall-query set from the estate's SKILLS.md trigger lines.
- `keap-recall.py` — Read-only KEAP recall (RO bearer): ranked passages with node ids; wraps keap-semantic-search.py + keap-recall-queries.py; empty recall is a miss.
- `keap-reid-rows.py` — Make every row of a KEAP DataTable addressable by its own business key.
- `mcp-tables-server.py` — stdio MCP server giving external agents (Cursor/Codex/Claude Code) the DataTables verb surface.
- `mcp-tables-http.py` — the HTTP door to the same MCP, read-only, as the Authentik person Traefik forwards (row keap-mcp-door; behind an edge token).
- `report-chain-synth-gen.py` — synthesize report-prepare training chains from SCHEMA ALONE (keap-tables + relation ontology + frozen opcodes), so the expected.yml needs no live model.

### Release, CI, git

- `forge-sync.py` — The trunk's four holders, and the only tool that moves refs between them.
- `migration-pr.sh` — tools/migration-pr.sh — validate an authored migration record + its version
- `recipe-pr.sh` — tools/recipe-pr.sh — validate an upgrade recipe and (optionally) open a PR/MR
- `nos-molt.py` — `nos molt`: sheds build caches and old one-way copies by the storage genome's rules (`state/genome/storage.yml`, the plan storage-status.py computes) minus anything a running process holds open, and lists what a kind's `proposal` would shed after a ruling without ever removing it; dry run by default, `--confirm` removes after re-checking each entry (no symlink, inside its root, clear of nos_data_root, stacks_dir, restic_repo, ~/.nos) and appends each removal to `~/.nos/events/molt.jsonl`. A protected path, molt rule, open-file answer or record that does not resolve = UNKNOWN, exit 2, nothing removed; a record line that fails to write stops it (exit 1). Operator-run.
- `nos-plexus.py` — `nos plexus verdict --run <id> --base <ref> [--json]`: each job of one CI run by its own conclusion — green, known (same failing step, last TASK and first unignored fatal, or a subset of FAILED nodeids, as that job in an earlier run of the 7 days, dev first, not on the batch's branches), baseline_green, UNKNOWN, not_run (cancelled); missed lanes = test-tiers select() over `git diff base...head` minus the Bonus jobs that ran; `needs_judgement` to branch on. Reads only, exit 0, unreadable gh = UNKNOWN. assemble/dispatch to come (row ganglion-plexus).
- `worktree-prune.py` — Every worktree of a repo: branch, state (merged-clean / dirty / unmerged / locked / recent / holds-kept-child), size; dry run by default, `--confirm` runs a plain worktree remove on the merged clean ones only (never dirty, unlanded, used in the last `--min-age-hours` (24), or a parent of a kept nested worktree or of one whose removal failed); git runs without optional locks. Base ref unresolvable = UNKNOWN. Operator-run.
- `worktree-lease.py` — A lease over a worktree's SHAPE, so a long agent run cannot be cut from under.
- `ci-local.sh` — tools/ci-local.sh — run a command inside a FROZEN venv that reproduces the CI
- `deploy-from-ci.sh` — host-side deploy wrapper invoked by Wing's
- `frankenphp-repin.py` — checks frankenphp_checksums against our mirror release (`mirror-frankenphp-v<version>`); `--mirror` copies upstream's assets there, only those `gh attestation verify` proves its release workflow built from the tag or main, never overwriting a mirrored asset, and writes the pins.
- `ears-asr-bench.py` — score Czech ASR models (parakeet, whisper-turbo cs, Canary-1B-v2) on the operator's own recordings: WER/CER, wake hits, latency, peak RSS; `--record`/`--setup` need NOS_LIVE=1.
- `estate-adopt.sh` — give a host's estate its own main clone (origin = upstream, push disabled; fork as a second remote), carrying config/credentials and repointing NOS_SRC; dry-run unless `--confirm`.
- `deploy-sync.sh` — make this checkout a clean, current mirror of upstream before a converge (ends the scan-drift reconcile dance).
- `promote-public.sh` — tools/promote-public.sh — promote a VETTED local change to a PUBLIC GitHub PR.
- `sync-trunk-to-gitea.sh` — tools/sync-trunk-to-gitea.sh — keep the writable Gitea agent forge's trunk
- `sync-trunk-to-gitlab.sh` — tools/sync-trunk-to-gitlab.sh — keep the GitLab agent forge's trunk

### Provisioning, secrets, identity

- `session-trace-status.py` — Did a persistence surface of the operator session (shell rc, git hooks, Claude settings hooks/permissions, crontab) change since it was accepted? Hashes only, exit 0; a limb because `--accept` writes the baseline (~/.nos/session-trace.json, 0600).
- `fetch-authentik-bootstrap-token.py` — Retrieve the ``nos-api`` Authentik token and persist it to secrets.yml.
- `woodpecker-token.py` — Mint the Woodpecker personal token as an SSO identity — no browser, no form.
- `nos-image-cache.py` — A verified local cache of container images, so a rebuild does not re-pull.
- `nos-first-login.py` — Signs every declared identity in to every SSO app once, so its account exists from install.
- `nos-invite.py` — Gives each `invite: true` person (tiers 2-4) in nos_extra_identities a single-use Authentik link in ~/.nos/invites (0600), never printed; revokes the undeclared.
- `outline-roles.py` — Makes Outline's admins exactly Authentik's tier-1 people (Outline takes no role from OIDC).
- `anatomy-graph-gen.py` — Compile the anatomy graph — every declared actor and edge, one address space.
- `body-plan-gen.py` — Project the anatomy graph onto biology's levels via the lexicon's graph_kind names (state/genome/lexicon.yml, kind → level) into state/body-plan.json.
- `model-catalog-gen.py` — Every LLM backend and model in one generated catalog (state/genome/model-catalog.yml) with EU/local badges derived from llm-backends.yml, processors.yml and models.yml; display only, binding.rs decides.
- `imprint-gen.py` — Render IMPRINT.md, the first page a newborn model reads, from the body plan, readers, task types and doors (`--check`, ≤ 200 lines).
- `ci-circadian.py` — Pulse job (plugin ci-circadian, off by default): `gh workflow run --ref dev` of every workflow with both `schedule` and `workflow_dispatch`, because GitHub fires schedules only on master; `--dry-run` lists them.
- `ci-tag-check.py` — nightly CI lane: `ansible-playbook main.yml --check --tags <tag>` for each tag in `ci-tag-check.yml`; red only on an evaluation error (undefined var, missing file/include), a check-mode halt at infra bring-up is the frontier, not a failure.
- `regenerate.py` — Rewrite every stale file in state/generated.yml with its writer, in registry order (graph → body plan → imprint), re-freezing the face layout pin; `--check` names what is stale. The one command for the one freshness gate.
- `organ-ring-gen.py` — Compile the apex organ-system ring order into the face's organ-ring.json (the Planner skill tree).
- `routing-graph-gen.py` — Compile the agent capability graph (nos-work://) into routing-graph.json for the Planner Routing view.
- `apex-sign.py` — Sign the apex ruling — after showing what changed since it was last signed.
- `d12-annotate-plugins.py` — D1.2.b — add `name` + `enabled` to each plugin's authentik block.
- `e2e-auth-helper.py` — Provision / teardown ephemeral tester identities for Playwright e2e tests.
- `gdpr-dpa-register.py` — Generate the GDPR Article-30 DPA register (`state/dpa-register.md`).
- `genome-codegen.py` — Emit per-runtime artifacts from the nOS genome. One declaration, N languages.
- `import-coolify-template.py` — import-coolify-template.py — fetch a Coolify service template and emit a
- `nos` — operator entry point for the nOS playbook.
- `nos-os-update-arm.sh` — arm the cross-reboot continuation BEFORE a macOS update.
- `nos-stacks.sh` — run the Docker stack layer autonomously (no sudo, no prompt).
- `nos-upgrade-detached.sh` — run an upgrade DETACHED from the controlling TTY.
- `post-blank.sh` — tools/post-blank.sh — operator-facing post-blank verification runner.
- `preconverge-snapshot.py` — Take the pre-converge Time Machine snapshot that can be taken; refuse to claim the rest.
- `scan-state-snapshot.py` — Record the nightly scan's output on its own branch, without touching yours.
- `tofu-authentik-adopt.sh` — tools/tofu-authentik-adopt.sh — ADR-0001 Phase 1 one-time tenant adoption.
- `tofu-authentik-gen-registry.py` — ADR-0001 Phase 1 — regenerate the OpenTofu Authentik service registry.
- `tofu-authentik-reconcile.sh` — tools/tofu-authentik-reconcile.sh — tofu-state ⇄ live-Authentik PK reconcile.
- `wing-telemetry-smoke.py` — wing-telemetry-smoke.py — end-to-end probe for the telemetry pipeline.

## Libraries (not body parts)

Imported by the tools above; not run on their own, not graph nodes.

- `_ledger_open.py` — One way to open the Wing ledger read-only, for readers that must not write.
- `nos-panic.py` — `nos panic`: the edge sanctions a panic would arm now (unjudged KEV or CRITICAL advisory matches on routed apps, never the door); `--confirm`, the operator's, arms them through nos-sanction.py.
- `nos-evacuate.py` — `nos evacuate <dest>`: what a host reinstall erases and the estate cannot re-derive; the secrets sealed by calling `spore/nos-spore.sh` (`--list` names them), the rest (the `_uninstall_source` set on the home disk, the seed repo, locally built app sources) copied with rsync (no delete, no sockets); dry run lists, `--confirm` runs backup.sh, seals, copies, names what changed and writes RESTORE.txt.
- `nos-sanction.py` — EFFECTOR, operator-armed: sanction a symbiont through its symbiosome. `edge` narrows its routers' `sanction-<router>@file` to 127.0.0.1/32 (403, live at once), `stop` also stops its containers; data untouched; record `~/.nos/sanctions.yml` (the converge renders the same cut); plan without `--confirm`, `--lift` reverses; red-status shows each as a HOLD.
- `advisory-patrol.py` — EFFECTOR (Pulse `advisory-patrol:nightly`): runs `advisory-status.py`, keeps the report in `~/.nos/advisory/last.json` (0600) for red-status, exits 0 clean / 10 unjudged HIGH/CRITICAL/KEV / 11 a source unreadable; judgements in `state/genome/advisory-judgements.yml`.
- `immune-crawl.py` — CRAWLER (Pulse `immune-crawler:git-history`): walks git history a slice per tick from its cursor (`~/.nos/immune/crawl/`) for injection shapes and bidi controls in added lines, records commit/path/line/shape only (no text), retires after `--lifespan` commits; exits 0 / 10 findings / 11 git unreadable / 12 lifespan spent; tolerance in `state/immune/crawl-tolerance.yml`.
- `image-sbom.py` — EFFECTOR (Pulse `advisory-patrol:image-sbom`): saves every running image without a cached SBOM (kept per image id until syft is bumped) to a tar and runs the pinned `syft_image`/`grype_image` containers over it, grype over every SBOM nightly, inside a 3300 s budget under Pulse's 3600 s kill (no docker.sock, `--network none`, your uid; the grype DB in `~/.nos/sbom/grype-db` is the only rw mount); keeps `~/.nos/sbom/last.json` (0600), exits 0 clean / 10 a fixable critical / 11 UNKNOWN (unsaved image, no usable or stale DB, a pin without a digest).
- `_advisory_cache.py` — The opt-in ETag cache behind `advisory-status.py --cache-dir` (no default, refused inside the repo, never stores a header). It writes, so it is not in the reader: operator ruling on PR #63, 2026-10-23.
- `_geo_db.py` — The shared "is there a geo database here" check: absent idles, a stopped container is an outage.
- `nos_identity.py` — The manifest row is the only place a service's spellings meet.
- `nos_deployed.py` — Which source ref each runtime runs: `git_ref` on Bone/Wing/face health, `~/.nos/deployed/<name>` stamps (thalamus, cortex, pulse, receptor), else `converged.<tag>` in state.yml; `unknown`, never a guess. The e2e run header freezes it; `e2e-status.py --rows` ships a row only on a ref that holds its commit.
- `nos_host.py` — The host's own answers, per platform, in one place: an organ's state, definition, running env and log by label (launchd / systemd --user), the listening TCP ports with their owners (netstat / ss), macOS-only sources (lsof, `log show`). None = UNKNOWN. The only tool that calls those binaries (`test_readers_ask_the_host_through_one_shim.py`); `nos_host.py env <label>` feeds run-agent.sh.
- `nos_cell_binding.py` — binding.rs ported (same cases) + the preflight: a cell bound to local ollama refuses without a model of at least llm_cell_min_params_b, and prints `WARN:` under llm_cell_recommended_params_b (`--warn-below-b`).
- `nos_security.py` — Resolve the live security notebook (`~/.nos/security`). The git copy under `docs/llm/security/` is frozen at cycle 125: the notebook is private since 2026-12-16 (operator ruling — a pending finding would have gone public on the next promotion).
- `nos_work_uri.py` — Parse + match the nos-work:// routing address (dtt-routing-address); the planner's capability/assignment matcher.
- `digest_absorb.py` — Shared absorb for digest importers (strip _prov, ensure output table exists, upsert by slug skipping present). Library, not a CLI.
- `invoice_extract.py` — invoice-structured-extractor unit: offline stand-in for the local schema-constrained ISDOC extractor's Stage A/B contract (validate_record() over isdoc-record.schema.yaml, build_sidecar() assembles the extract-sidecar shape). Never sets verified:true — that rung is digest-import-vision.py's parse(). Library, not a CLI.
- `invoice_fixture.py` — one reader of consulting-firm `*.image.txt` stand-ins, shared by the image generator and vision-bench.
- `keap_api.py` — Shared KEAP /api access for host tools: resolves the SEC-02 proxy secret + builds the human headers.
- `roadmap_seed_lib.py` — Parser + public slug-index writer for the per-row seed files (machinery; content stays private).
- `nos_sso.py` — Log in to Authentik and walk a URL as a person would — the one SSO walk for journeys and tools.

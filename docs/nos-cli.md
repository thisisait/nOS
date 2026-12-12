# `nos` CLI — operator reference

`nos` is the operator entry point for nOS: a thin bash wrapper (`tools/nos`)
around `ansible-playbook main.yml` that adds the **removal ladder**
(`remove=none|data|deep|all`), the **dry-run-by-default** consent surface, and
the non-interactive `-y` path. Everything it does is expressible as raw
`ansible-playbook` extra-vars — the CLI is convenience + refusal ergonomics,
the playbook-side asserts are the real guards.

## Install & bootstrap

- The playbook installs `tools/nos` into `{{ nos_cli_install_dir }}`
  (macOS: `{{ homebrew_prefix }}/bin/nos`; Linux: `~/.local/bin/nos`) via
  `tasks/nos-cli.yml` (`--tags nos-cli`), atomically (`copy`, temp-write +
  rename).
- **Bootstrap:** the first run on a fresh machine is
  `ansible-playbook main.yml` by hand from the checkout — that run installs
  `nos`; subsequent runs are just `nos`.
- **Checkout resolution:** `nos` finds the playbook checkout via, in order:
  1. `~/.nos/nos-cli.env` (written by the installer — records `NOS_SRC=<checkout>`),
  2. an exported `$NOS_SRC`,
  3. the `~/projects/nOS` fallback.
  After `nos --remove=all` (which deletes `~/.nos` and with it `nos-cli.env`),
  the fallback chain is what keeps an installed `nos` usable — export
  `NOS_SRC` or keep the checkout at `~/projects/nOS`.
- **Version handshake:** `nos` always passes `-e nos_cli_version=1`; the
  playbook refuses versions below `nos_cli_version_floor` so a stale installed
  `nos` can never emit vocabulary a future playbook no longer reads.

## Update nOS (pull, then converge)

The estate runs from its OWN clone, `~/.nos/estate` (`NOS_ESTATE_DIR`), never
from a development tree: a branch checked out where you develop must not change
what Pulse, the agents and launchd run. Build the clone once (it carries
`config.yml`, `credentials.yml` and the galaxy roles git does not track), then
move it with `nos update`:

```bash
tools/estate-adopt.sh --dir ~/.nos/estate --from ~/projects/nOS            # dry run: what it would do
tools/estate-adopt.sh --dir ~/.nos/estate --from ~/projects/nOS --confirm  # once per host
nos update [ref]   # fetch a branch or tag (default: the one the estate follows); refuses a
                   # dirty clone (3), an unsigned apex ruling (4), a non-fast-forward (5)
nos                # converge: the estate now runs that ref
```

With the clone present, preflight refuses a converge from any other tree
(`-e allow_non_estate_checkout=true` for a deliberate one-off). `config.yml`
now lives in the estate clone; edit it there. Verify: `tools/estate-status.py`
(host vs repo vs origin), then `tools/red-status.py`. Without an estate clone
(a fresh install, CI) nOS converges from the checkout `nos` was run from, as
before, and preflight prints the adopt command.

## Usage

```
nos [-y] [--remove=none|data|deep|all] [--confirm] [--leave]
    [--print-cmd] [-h|--help] [--version] [ansible-args...]

  (no flags)        converge:  ansible-playbook main.yml
  --remove=LEVEL    removal ladder (D1). WITHOUT --confirm/-y this is the
                    playbook DRY RUN: prints the resolved removal inventory
                    and stops, exit 0. (D2)
  --confirm         execute the removal INTERACTIVELY: all pauses fire
                    (ENTER gate, prefix prompt, source pause).  -> -e confirm=true
  -y, --yes         execute NON-INTERACTIVELY: confirm + skip every pause +
                    neutralise vars_prompt (D4). Never rotates the prefix (D3).
  --leave           stop after removal completes — no reconverge. (D1)
  --print-cmd       print the resolved ansible-playbook argv and exit 0.
  everything else   passed through to ansible-playbook VERBATIM (-e, --check,
                    --diff, -v, --limit, --skip-tags*, --tags*).
                    *refused when combined with --remove — see exit codes.
```

**A host's profile is remembered in config.yml** (`nos_profile: core` loads
`profiles/core.yml` on every run, UNDER config.yml, so your toggles win). The banner
prints it. `-e @profiles/x.yml` still works for a one-off run and, being extra-vars,
outranks config.yml; `nos` names each toggle it overrides.

**The ladder (D1):**

| Level | Scope |
|---|---|
| `none` | converge only (default; every ordinary run) |
| `data` | today's blank scope: derived state (docker, dbs, service data, configs), `~/.nos/secrets.yml` and its machine custody (Keychain `nos.secrets.*` / `nos.medulla.*`, `/etc/nos/*.env`). SOURCE (`~/nos/tenants/**` user files) and images KEPT. |
| `deep` | data + docker images/build cache + brew/npm/pip caches (`~/.ollama` opt-in via `flush_ollama`) |
| `all` | deep + user SOURCE: the full uninstall source set (`nos_data_root`, `~/.nos`, `~/bone`, `~/pulse`, `~/wing`, `~/keap`, `~/thalamus`, `~/receptor`, hermes dirs, `~/.openclaw`, service registry). With `leave=false` this then REINSTALLS from zero. |

**A data-level removal touches only what nOS owns.** Every path `remove=data` would delete must lie
under `nos_data_root`, `stacks_dir`, the external storage root (when configured) or a home declared in
`state/genome/owned-paths.yml`; anything else stops the run before any `rm` ("remove=data refused before
deleting anything. Outside every nOS root …"). A `*_dir` moved in config.yml to `~/Documents` is the
case it catches. `tools/managed-status.py` shows each managed dir's root, and `--gaps` lists a
blank-data dir that lies OUTSIDE every root, so the refusal is visible before a blank.

**Flag-ordering rule:** `nos` flags come BEFORE any passthrough tokens. The
parser stops at the first unrecognised token (or `--`) and passes the rest to
ansible verbatim — a `--remove=*` found INSIDE the passthrough is refused
(exit 64, "put `--remove` before passthrough tokens"), never silently ignored.

## Source-only converge — the host packages stay as they are

When only the repo changed (no first install, no host-package pin moved), skip the host package
managers:

    nos --skip-tags homebrew,mas,dock,apt,packages,python,node,nodejs,bun,go,golang,dotnet,csharp,extra-packages,claude-cli,sublime-text

It skips the Command Line Tools and brew/cask, pyenv, nvm/npm and the pip extras. The OpenClaw→ollama
pin, the anatomy organs and the stacks still run. The list is pinned by
`tests/anatomy/test_converge_host_skip_tags.py` (`SKIP`); a second playbook is forbidden there.

## `nos stacks|cc|ci|smoke` — the daily limbs by name

`nos stacks [tag]` runs `tools/nos-stacks.sh`, `nos cc` runs `tools/nos-cc.sh`, `nos ci` runs
`tools/ci-local.sh` and `nos smoke` runs `tools/nos-smoke.py`, each from `$NOS_SRC` with your
arguments, its own refusals and its exit code. The `tools/` paths keep working for one release.

## `nos journeys` — the e2e journeys against this estate

`nos journeys` runs `tools/run-journeys.sh` from the estate clone, after a converge: the face
Playwright journeys first (when the face is installed), then `tests/e2e` under pytest, all under one
run id in `~/.nos/e2e/results.jsonl`, one run at a time. It ends with `tools/e2e-status.py --rows`:
per roadmap row a test proves (`@pytest.mark.proves`, Playwright tag `@proves:<slug>`), passed,
failed or not run. Any argument (`-k approval`) is a filtered run: pytest only, and it never ships a row.
The run header freezes what each runtime runs (`tools/nos_deployed.py`: Bone, Wing and the face answer
`git_ref` on health, thalamus/cortex/pulse/receptor stamp `~/.nos/deployed/<name>`, the rest fall back to
`converged.<tag>` in `~/.nos/state.yml`). A pass ships only when every runtime the test `runs` holds the
commit; otherwise the row reads `not run` and names the `nos --tags` that is missing. A run that skipped
tags (beyond `stacks`/`core` for the organ stamps) or started with `--start-at-task` stamps `unknown`, not
its ref: what it skipped may be the part that moves the code.

## `nos worktrees` — the one door for removing worktrees

`nos worktrees [--base origin/dev]` runs `tools/worktree-prune.py` as a dry run: every worktree with its
state, and under "kept: local changes" the changed and untracked paths (up to 10 each) a removal would lose.
`nos worktrees --confirm` removes only the listed `merged-clean` ones, deepest first, with no `--force`.
A branch counts as landed when its HEAD is an ancestor of the base or every commit it adds is already there
by patch (`git cherry`): branches land here by cherry-pick. It never removes the main checkout, the worktree
it runs from, a parent of a kept worktree, or a branch ref; an unreadable base exits 2 and removes nothing.
Never `git worktree remove` by hand: it deletes every worktree nested inside the one removed.

## `nos molt` — shed what grows outside the estate

`nos molt` lists what the storage genome (`state/genome/storage.yml`, the one place the kinds, budgets and
day counts live) would shed: idle nOS build caches and one-way copies past their age, except the newest copy of
each service version (operator 2026-12-06). Job scratch, transcripts and the exit audit are measured, never
removed. Anything a running process holds open, or in a kind it could not fully read, is kept.
`nos molt --confirm` removes the list, re-checking each entry (no symlink, inside its root, clear of
nos_data_root, stacks_dir, restic_repo and ~/.nos), and appends each removal to `~/.nos/events/molt.jsonl`; a
protected path, molt rule, open-file answer or record that does not resolve exits 2 and removes nothing; a
record line that fails to write stops it before the next removal (exit 1).
`tools/storage-status.py` shows each kind against its budget.

## `nos panic` — cut the edge of what a critical advisory hits

`nos panic` (or `--plan`) reads the advisory patrol's kept report (`~/.nos/advisory/last.json`) and lists every
KEV-listed or CRITICAL match no judgement covers, on an app with a manifest router: the app, the advisory, the
fixed version, the sanction plan and its lift line. It writes nothing. `nos panic --confirm` arms
`tools/nos-sanction.py <id> --level edge` for each (the app's routers answer 403; data untouched) and prints the
sanctions in force. A missing, broken, blind or 48 h old report is UNKNOWN and arms nothing. The door (Authentik,
Traefik, Wing, the face) is never cut. Lift one with `tools/nos-sanction.py <id> --lift --confirm`.

## `nos evacuate` — carry what a host reinstall erases

`nos evacuate <dest>` lists what a reinstall would erase and the estate cannot re-derive, and writes nothing.
`--confirm` runs `~/.nos/backup.sh`, seals the secrets (`secrets.yml`, `config.yml` + `credentials.yml`,
`~/.ssh`, the mkcert CA) by calling the spore into `<dest>/spore/` (you type its passphrase), copies the rest
(`~/.nos`, the organ homes, backups, the seed repo, the source of each app you built here) with `rsync -a`
into `<dest>/home/`, names what changed during the copy and writes `<dest>/RESTORE.txt`. A precondition of
the seal that does not hold (a LOST row, no restic repo, an old restore drill) is named with how to meet it,
and `--confirm` refuses before writing. The set, the tips and the restore order: [host-evacuation.md](host-evacuation.md).

## `nos push` — push this checkout (not a converge)

`nos push [git push args]` runs `tools/nos-push` from `$NOS_SRC` on the checkout you stand in: the push,
then the Gitea/GitLab mirror sync and the pre-push score. Its refusals stay its own: an agent session
never pushes to `dev`/`master`, a commit with an attribution trailer is refused, and so is a remote that
is not this repo's. Use it instead of a raw `git push`, which skips the mirror sync.

```bash
nos push origin feat/my-branch        # push a branch
nos push -n origin feat/my-branch     # git push --dry-run (the mirror re-fetch still fires when a token is set)
```

## `nos dtt` — DataTables ops (not a converge)

`nos dtt <verb>` runs the roadmap/DataTables tools **from `$NOS_SRC`**, so an
installed `nos` reaches them from **any shell, branch, or cwd** — you never call
`tools/foo.py` by path (which only exists inside a pulled checkout). They operate
over the **private seed repo** (`NOS_SEED_DIR`, passed through your env) and the
live table. This is the systemic home for the operator directive "define
plans/specs via a skill + dtt".

```
nos dtt capture --slug <s> --title "<t>" --track <track> --task-type <type> \
                --status <status> [--parent <s>] [--when <YYYY-MM-DD>] \
                [--refs "…"] --body "<prose>"   # file an idea/plan/spec (dtt-capture skill)
nos dtt seed [--dry-run] [--sync]    # insert / reconcile the table from the seed files
nos dtt status [--all|--track T]     # read the board
nos dtt update --slug <s> --status … # move a row's CLAIM
nos dtt verify --slug <s>            # write a row's VERDICT (an exit code, not an arg)
nos dtt extract [--write]            # one-time: live table -> per-row seed files
nos dtt export [--confirm]           # every DataTable (rows + history) -> a bundle; dry run lists
nos dtt import [--confirm] [--since ISO] [--bundle DIR]  # a bundle back; only differing cells
```

- **Set `NOS_SEED_DIR`** to your private seed repo (export it in your shell
  profile once); `nos dtt` inherits it. Default `~/projects/nos-seed`.
- `nos dtt` needs `$NOS_SRC` to be a **pulled** checkout — a tool added on a
  branch is reachable only after that branch is pulled into `$NOS_SRC` (the same
  repo≠running-system lag as a converge). The CLI says so if the tool is absent.
- The git-owned/table-owned split holds: `capture` writes the file
  (title/parent/track/refs/body); `update`/`verify` move status/verdict. Never
  rewrite a filed row to change its status.

## `nos models` — what ollama holds, and handing it back

Reads and unloads local models. Neither verb converges anything; `unload` is the
only one that changes state, and what it changes is memory, not data.

```
nos models             # what is resident, its size, and when ollama would drop it
nos models unload      # hand it all back NOW (keep_alive 0, per resident model)
```

**Why this exists.** Nothing in nOS sets ollama's `keep_alive`, so its default
keeps a model resident for five minutes after the last call. On this host that
is not a detail — a resident 14.9 GB model took the KEAP API from 0.09 s to
25 s, timed out a digest absorb so its queue row was never filed, and on
2026-09-23 aborted two converges for reasons that had nothing to do with what
they were converging: Grafana was reported unhealthy while `docker ps` said
healthy-32h (it was slow, not broken), and an Authentik verify timed out at 30 s.

**Why a verb and not a shorter timer.** A short global `keep_alive` looks like
the obvious fix and is the wrong one: the invoice pipeline calls the same model
once per page, and reloading 14.9 GB between pages costs more than the residency
does. Only the caller knows when the *work* is finished, so unloading is an act,
not a timeout. Run it after a loop, or before a converge you need to trust.

The agent run lock calls it for you: the last run to leave `agent-run-lock.sh`
(no slot held by anyone) runs `nos models unload`; a peer still holding a slot keeps
the model. `NOS_MODELS_UNLOAD_ON_RELEASE=0` turns that off.

- `status` exits 2 and says **UNKNOWN** if ollama does not answer — an
  unreachable ollama is never reported as "none resident".
- Fetch and render are separate calls on purpose: the first version shared one
  error path and reported "ollama did not answer" about an ollama that had.

## `nos halt` — the emergency halt, break-glass

The same act as the big red button on Wing's `/admin` page. **The halt is one file,
`~/.nos/halt`** (`NOS_HALT_FILE`; on a system-user Linux host
`/var/lib/nos/settings/halt`, used whenever that directory exists — the loops pause
follows the same rule): while it exists every scheduler holds every due
Pulse job (the run ends `exit 3, PAUSED: emergency halt`). It flips no job row, so a
manual pause is neither set nor lifted by it (operator ruling 2026-10-25, row
medulla-admin-halt).

```
nos halt               # write ~/.nos/halt, then ask Wing to record the act
nos halt --status      # is the file there; Wing's GET /api/v1/admin/state if it answers
```

**`nos` has no verb that lifts it** (operator ruling 2026-12-11, break-glass removed): `nos resume`
exits 65 and touches nothing, and `medulla resume` from a terminal is refused (not a GUI). The halt
lifts only from nOS.app (Resume… in its menu) or Wing's `/admin` page. A converge
(`nos --tags thalamus,medulla`) rebuilds nOS.app and the thalamus when they are broken; no task of it
removes the halt, so the lift itself still needs one of those two doors. Ceiling: same-uid code can still `rm` the file, or
POST Wing's `/api/v1/admin/resume` with the `wing_halt_token` from `~/.nos/secrets.yml`.

**On Linux and over SSH the lift door is Wing's `/admin` page, behind SSO** (operator ruling 2026-12-11 R4).
Linux has no nOS.app and both decider lists are empty there, and an SSH session cannot reach the Mac's GUI.
Ceiling: while Wing or Authentik is down on such a host, nothing lifts the halt; it stands until `/admin`
answers, and removing the file by hand is the same-uid ceiling above, not a procedure.

**The loops pause goes the same way** (ruling R4). `nos loops pause [--reason "…"]` asks
`medulla loops pause` first (serve pauses at any listed decider, the safe direction, as for the halt) and
writes `~/.nos/loops-paused` itself when the medulla does not. `nos loops resume` exits 65 while a pause
stands; `medulla loops resume` from a terminal is refused (not a GUI); the pause lifts only from nOS.app
(Resume loops… in its menu) or Wing's `/admin` page (Resume loops, behind SSO; it removes the same file and
records `admin_setting_set` with key `loops.paused`). So on Linux and over SSH Wing's `/admin` lifts both the
halt and the loops pause, with the same ceiling: while Wing or Authentik is down nothing lifts either.

**The medulla sets it first** (row medulla-settings, increment 2): `nos` runs
`~/thalamus/bin/medulla halt` (`NOS_MEDULLA`), which asks the thalamus over
its socket. Serve sets the file only for a tier-1 person at a listed decider
executable (`thalamus_decider_cli_exes` or `_exes`; empty admits nobody for the halt) and
lifts it only from the signed GUI, nOS.app (ruling 2026-11-11), then sends
Wing the act with the same `wing-halt` bearer, read from `~/.nos/secrets.yml` by
the medulla (same user; no plist holds it). `nos` prints which path took effect:
"set by the medulla; Wing recorded the act", "set by the medulla; the act is NOT
recorded", or — the medulla absent, refusing or silent — "the shell writes the file
itself" and the break-glass below runs. `medulla halt --reason "…"` files a reason.

**The break-glass needs neither Wing, face, Traefik nor Authentik.** The shell writes the file
itself. Recording the act goes to Wing on loopback (`http://127.0.0.1:9000`,
override `NOS_WING_URL` / `WING_PORT`); when Wing is down or the token missing,
the halt still stands and the CLI says the act is NOT recorded.

**The proof is the `wing-halt` bearer**, scope `wing.halt`, read from
`wing_halt_token` in `~/.nos/secrets.yml` (or `WING_HALT_TOKEN`). It is minted
random on the first converge (`--tags wing` mints the row), never derived from
the password prefix, and rendered into no container or agent env. Agents run as
their own macOS user and cannot read `~/.nos`. `wing.halt` reaches halt,
resume and the record-only POST `/api/v1/admin/setting` (a setting the medulla
set, e.g. `medulla pause <job>`), and no other operator verb. Wing records the act as `admin_emergency_halt`
/ `admin_emergency_resume` with `actor_id = wing-halt` (the bearer) and
`operator_username` = the person (`{"by"}`: the medulla's kernel identity, or the
shell's `$USER`), so `/admin` lists it beside the page's own acts.

Not chosen: the forward-auth identity on loopback. Wing believes
`X-Authentik-*` from anyone holding the edge token, and the face container
holds that token, so it is not a proof that the operator is the caller.

- The exit code says whether the SET-POINT moved, not whether Wing recorded it:
  0 = the halt is set; the output says "Wing recorded the act" or
  "the act is NOT recorded" (no token, Wing down or refusing the medulla's record).
  1 = the shell's break-glass write failed, or Wing refused the shell's record
  (HTTP code on stderr; the file is already written). `medulla halt|resume` itself:
  0 set and recorded, 3 set NOT recorded, 1 refused (file untouched), 69 no thalamus.
- Gate: `tests/anatomy/test_halt_has_a_break_glass.py`.

## Rotating a leaked secret

```bash
nos -e secrets_rotate=wing_api_token     # the Wing bearer
nos -e bone_secret_rotate=true           # the audit-chain key, its own path
```

A copy of a leaked value in a log, a ledger row or a backup is dead only once the value is
replaced; a blank does not replace these (it regenerates 7 other keys). Wing drops the old
bearer when the new one is provisioned. Any other name is refused before a key moves; the
backup passphrase waits for a rotation that reads its outgoing value from the persisted store
(test_key_ring_captures_the_retired_key). Gate: `tests/anatomy/test_a_rotation_replaces_the_wing_bearer.py`.

## Flag → extra-var mapping

| CLI | emits | note |
|---|---|---|
| *(no `--remove`)* | *(nothing)* | never emits `-e remove=none` (it is the default) |
| `--remove=data\|deep\|all` | `-e remove=<level>` | |
| `--remove=none` | *(nothing)* | accepted for symmetry, emits nothing |
| `--confirm` | `-e confirm=true` | |
| `-y` / `--yes` | `-e confirm=true -e assume_yes=true`, redirects stdin `</dev/null`, and emits `-e nos_sudo_password=''` **only when the operator passthrough contains no `nos_sudo_password=` token** | `yes` is a YAML-1.1 truthy literal, hence the var is named `assume_yes` — the one naming exception |
| `--leave` | `-e leave=true` | |
| *(always)* | `-e nos_cli_version=1` | version handshake |

The CLI's own `-e` emissions are appended **after** the operator passthrough
(last `-e` wins in ansible; the CLI's resolved intent is the last word).
`--print-cmd` shows the final ordering.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success; also `--print-cmd`, `--help`, `--version`, and a playbook dry run |
| *n* | whatever `ansible-playbook` returned, verbatim |
| 64 | usage error: unknown `--remove` level (case-sensitive — `--remove=DATA` is refused here, and the playbook independently hard-fails on it), bare `--remove`, `--leave` without `--remove`, `--confirm` together with `-y`, or a `--remove=*` token inside the passthrough |
| 65 | refused combination: `--remove=<not none>` together with `--tags`/`--skip-tags` anywhere in the passthrough (R4 — the playbook-side assert is the backstop; the CLI refuses first) |

## `-y` (non-interactive) removal — sudo-path requirement

A `-y` removal escalates (`become:` in blank-reset + the remove-source loop)
with an EMPTY become password unless you provide one. It therefore **requires
a sudo path**: a NOPASSWD sudoers rule, a live sudo ticket (`sudo -v` right
before), or an explicit `-e nos_sudo_password=<real>` (the CLI never clobbers
an operator-passed one). Without any of these, the playbook's non-interactive
sudo preflight REFUSES up-front — before any teardown, never mid-wipe.

## Where to run a removal FROM (operator environment)

Run a removal from a terminal **outside the IDE** — Terminal.app, iTerm, or a
`tmux` session you can detach — never an editor's integrated terminal.

A removal ends in a full bring-up: ~50 containers whose RAM pressure alone can
make macOS terminate a heavy GUI app. When the editor dies it takes its
integrated terminal with it, and with it the controlling `ansible-playbook`
session — leaving a half-applied run. `tmux` also survives the SSH/terminal
drop, which a removal is long enough to meet.

This is a property of the operator's machine, not of the playbook, so no gate
can hold it. What the playbook itself does to the host session is bounded and
measured: the GUI killalls (`killall Dock` / `killall Finder`,
`tasks/macos-defaults.yml`) and the `sshd` `launchctl kickstart` handler in
`main.yml`. There is **no `reboot`, no `shutdown`, and no Docker-daemon
restart** in nOS's own tasks (the vendored `osx-command-line-tools` role's
`softwareupdate -i` can trigger an OS update, but `--tags upgrade` does not
reach it). The killalls defer by default (`defer_gui_restarts: true`,
`config.d/10-host-desktop.yml`), so a normal or blank run no longer flickers the GUI
mid-run, and `--tags upgrade` is provably free of all of them — gate
`tests/anatomy/test_upgrade_tag_host_quiet.py`. Background:
`docs/archive/upgrade-reset-scope-and-session-safety.md` §Run-hardening.

## Durable prefix advice

Put `global_password_prefix` in your gitignored `credentials.yml` — that is
the durable form. The run-mode phase also persists a fresh-machine explicit
`-e global_password_prefix=<x>` into `credentials.yml` automatically, so a
later bare run cannot silently flip back to `changeme`. `-y` never rotates the
prefix; a fresh machine with no prefix and no interactive terminal is refused.

## Verify scope — honesty note

The post-removal verify (R5) stats the CONTRACTED path set: `_blank_dirs` +
service registry + secrets + machine custody (Linux files; macOS Keychain items by lookup) + the ollama opt-in + the `remove=all` source set,
plus a docker named-volume probe. Non-path teardown steps that are
`failed_when: false` by design (e.g. the `/etc/resolver/dev.local` removal in
`blank-reset.yml`) are OUTSIDE the verify and can silently survive under `-y`.

---

## Invocation matrix

Legend: ENTER = blank-reset pause (not-assume_yes-gated); SRC-PAUSE =
remove-source pause; PREFIX = rotation prompt (ENTER = keep); SUDO =
`vars_prompt` (fires unless `-e nos_sudo_password=` passed; `-y` neutralises it).

### New vocabulary — via `nos`

| Invocation | Resolved argv (beyond `ansible-playbook main.yml -e nos_cli_version=1`) | Behavior |
|---|---|---|
| `nos` | — | ordinary converge. SUDO prompts. |
| `nos --tags keap` | `--tags keap` | tag-filtered converge (passthrough) |
| `nos --check` / `nos -e x=y` | verbatim passthrough | as ansible |
| `nos --remove=data` | `-e remove=data` | DRY RUN: prints data-level inventory (real post-override paths) + preserved list, `end_play`, exit 0. Nothing removed. SUDO still prompts (pre-phase). |
| `nos --remove=deep` | `-e remove=deep` | DRY RUN, deep inventory |
| `nos --remove=all` | `-e remove=all` | DRY RUN, all inventory incl. `~/nos/tenants/**` user files + GOV audit-chain warning |
| `nos --remove=data --confirm` | `-e remove=data -e confirm=true` | interactive execute: SUDO → PREFIX (rotate or ENTER-keep) → ENTER → blank-reset → verify (R5) → reconverge. |
| `nos --remove=deep --confirm` | `-e remove=deep -e confirm=true` | as above + flush-deep before verify. |
| `nos --remove=all --confirm` | `-e remove=all -e confirm=true` | inventory print (EXECUTE header) → SUDO → PREFIX → ENTER → blank-reset → flush-deep → SRC-PAUSE → source removal → verify → **reconverge from data-zero**. The persist-and-reuse identity group (incl. the bluesky PLC rotation key) SURVIVES in memory and re-persists — only the 7 destructive keys regen. Full identity reset needs `--leave` + a later fresh run. |
| `nos --remove=data -y` | `-e remove=data -e confirm=true -e assume_yes=true [-e nos_sudo_password='' if none passed]` `</dev/null` | non-interactive wipe+reconverge: no SUDO, no PREFIX (prefix NEVER changes), no ENTER. **Requires a sudo path** (above); without one the preflight REFUSES before any teardown. Fails before the removal phase on a fresh machine without an explicit prefix. |
| `nos --remove=all -y --leave` | `+ -e leave=true` | non-interactive full teardown: data+deep+source → verify → end_play. Machine handoff in one command. Same sudo-path requirement. Full identity reset (nothing re-persists). |
| `nos --remove=all --confirm --leave` | | interactive teardown (3 gates), then stop — closest analog of today's confirmed uninstall PLUS image prune (new-vocab `all` includes deep). Full identity reset. |
| `nos --remove=deep --leave -y` | | wipe + images, stop, no reconverge. Same sudo-path requirement. |
| `nos --remove=data --tags iiab` | — | **CLI exit 65** (refused; R4) |
| `nos --tags iiab --remove=data` (removal flag AFTER the first passthrough token) | — | **CLI exit 64** — post-parse scan finds `--remove=*` inside the passthrough and refuses with "put --remove before passthrough tokens". No ordering lets a removal request bypass both refusals. |
| `nos --leave` | — | **CLI exit 64** (leave without remove) |
| `nos --remove=DATA` | — | **CLI exit 64**; raw `-e remove=DATA` also hard-fails in the playbook |
| `nos --print-cmd --remove=all -y` | prints argv, exit 0 | nothing executed |

Every confirmed removal that reconverges (no `--leave`) appends to
`~/.nos/blank-runs.jsonl`: an open line after removal-verify, the smoke result after
the post-run smoke, and a closing line `{started, finished, nos_commit, failed, failed_task,
smoke_strict}` written by `callback_plugins/blank_record.py` once the play ends, failed or not.
`smoke_strict` is `{ok, total, failed: [ids], at, by}`: first from the `nos-smoke --strict` every blank
runs as evidence, and again whenever a later strict, unfiltered `nos-smoke --strict` lands within
`--blank-window-hours` (default 24) of the newest finished blank — that run re-appends the record's line
with its own result, and the reader takes the last line.
`tools/estate-status.py` shows the newest one and its age (no record = UNKNOWN; no strict smoke
or a red strict probe = red).

Every removal carries the KEAP DataTables over (`tools/keap-tables.py`): the dry run lists each
table and its row count; a confirmed run exports rows and row history to
`~/backups/staging/keap-tables/<UTC stamp>/` before the pre-wipe snapshot (so the bundle also goes
off-site), and refuses to wipe if the export fails (`-e keap_tables_export_required=false` overrides).
After the reinstall `pazny.keap` imports it: recreates a missing table, adds bundle-only columns,
upserts only the differing cells, and refuses a bundle exported before this blank began.
`remove=all` deletes `~/backups`, so there the bundle survives only off-site and nothing is imported.
By hand: `nos dtt export|import` (dry run unless `--confirm`).

### New vocabulary — raw `ansible-playbook` (protected equally)

| Invocation | Behavior |
|---|---|
| `ansible-playbook main.yml -e remove=data` | DRY RUN + end_play (identical to `nos --remove=data`, minus the CLI version var) |
| `... -e remove=data -e confirm=true` | interactive execute (SUDO, PREFIX, ENTER) |
| `... -e remove=all -e confirm=true -e assume_yes=true -e nos_sudo_password='' </dev/null` | non-interactive full removal + reconverge — **only with a NOPASSWD rule or live sudo ticket** (the become password is empty); otherwise the preflight refuses before teardown. With a real password: `-e nos_sudo_password=<real>` instead of `''`. |
| `... -e remove=garbage` (any off-allowlist/case/empty) | **hard assert FAIL** — never a silent converge (fail closed) |
| `... -e remove=data --tags iiab` | **hard assert FAIL** (R4 — the assert is `always`-tagged so it cannot itself be filtered) |
| `... -e leave=true` (alone) | **hard assert FAIL** (no green no-op) |
| `... -e remove=all -e confirm=true -e leave=true` | interactive teardown then stop |

### Retired vocabulary (operator 2026-11-23)

`blank=`, `flush=` and `uninstall=` no longer map to anything. A truthy value stops the run at
main.yml's first pre_task, before anything touches the host, and names the replacement. Nothing
is removed. The gate is `tests/anatomy/test_run_mode_journey.py` (`retired_*`).

| Invocation | Behavior |
|---|---|
| `ansible-playbook main.yml -e blank=true` (or `yes`, `1`, …) / `-e flush=true` | **FAIL**: `Retired, nothing was changed: blank=true -> nos --remove=data --confirm` |
| `... -e flush=deep` | **FAIL**, names `nos --remove=deep --confirm` |
| `... -e uninstall=true` | **FAIL**, names `nos --remove=all --leave --confirm` |
| `... -e blank=false` / `-e flush=false` / `-e uninstall=false` | nothing: ordinary converge |
| `... -e blank=false -e remove=data -e confirm=true` | **hard FAIL** (the extra-var `blank=false` would shadow the derived gate and a confirmed removal would complete green having removed nothing) |
| `... -e destroy_state=true` (alone) | not a removal: 7-key regen only |
| `nos -e blank=true` | passthrough, so the same FAIL |

### Guard surfaces

| Invocation | Behavior |
|---|---|
| `tools/nos-stacks.sh core -e remove=data` (any removal/confirm token) | exit 2, refused |
| `tools/nos-stacks.sh stacks -e retention_confirm=true` (also `export_confirm`/`forget_confirm`/`restore_auto_confirm`/`upgrade_confirmed`) | **NOT refused** — the `confirm=true` glob is anchored, so the documented GDPR/backup/restore workflow tokens keep working through the launcher |
| `tools/nos-upgrade-detached.sh ... -e remove=all ...` | refused |
| `ansible-bridge.sh run-tag blank` / `run-tag uninstall` / `run-tag reset` | exit 1 (BLOCKED/not-ALLOWED); the bridge has no extra-var surface at all |

## Proving the ladder — the staged first execution (2026-08-19)

The removal ladder has NEVER run, not once — no removal artefacts exist in
`~/.nos`. "Fully replicable — one command wipes everything and reinstalls
from scratch" is the project's central claim, and an untested removal path is
an unproven claim. This is the staged, reversible sequence that earns it.
Every stage is an OPERATOR act from a real terminal (the sudo pre-phase
refuses agents and IDE shells alike — see "Where to run a removal FROM").
Each stage has an evidence gate; do not climb without it.

**What a factory reset / SSD wipe would add: nothing.** Measured 2026-08-19:
zero `devboxnos-*` launchd bundles, no `~/.devboxnos`, 22 GB of ordinary
reclaimable Docker cache. The host is not rotten; the ladder is what is
unproven. The true from-nothing proof belongs to the portable-SSD replication
epic (a second Mac), which proves it without destroying the primary.

### Stage 0 — a backup that is PROVEN restorable (gate for everything below)

- The weekly `backup:backup-restore-drill` last failed; the next scheduled
  run is Sunday 04:00. A green drill — or a supervised manual restore of
  `wing.db`, the KEAP corpus, and one service DB into a scratch dir — is the
  entry ticket. A backup nobody has restored is a hope, not a backup.
- Snapshot the irreplaceables explicitly: `wing.db` (audit chain, loop
  ledger incl. 2026-08-19 history, agent sessions), KEAP corpus + review
  queue, Nextcloud/user files on `/Volumes/SSD1TB`, Vaultwarden, Infisical,
  `~/.nos/secrets.yml`.
- Baseline readers green/quiet: `tools/red-status.py`,
  `tools/identity-status.py`, `tools/rem-status.py`.

### Stage 1 — dry runs (no risk, still never done)

Run all three: `nos --remove=data`, `--remove=deep`, `--remove=all`.
Evidence gate: the printed inventories are READ, and (a) external-path
entries (`/Volumes/SSD1TB`, `/Volumes/KINGSTON`) appear with real
post-override paths, (b) the preserved list matches expectation, (c) the
known allowlist gap is checked by name — KEAP paths must appear in the
inventory (the blank allowlist has historically missed services; a wipe that
skips a service is drift, not mercy). Anything surprising stops the ladder
here and becomes a fix.

### Stage 2 — `nos --remove=data --confirm` (today's blank, ENTER-keep prefix)

WHAT IS LOST: every service's runtime data — Authentik users beyond the
declared roster (all invited users + their Infisical/Stalwart provisioning),
Gitea repos incl. the local `pzny` mirror, Woodpecker history + agent rows,
observability history, Wing's `wing.db`. Source, images, `~/nos` tenant
user-files survive.
Evidence gate: reconverge `failed=0` → `nos-smoke --strict` green →
`tools/identity-status.py` shows every declared identity ok and exactly ONE
Woodpecker agent row → restore ONE dataset from the Stage-0 backup (KEAP
corpus or a Nextcloud dir) and verify content — restore is the other half of
the claim.

### Stage 3 — `nos --remove=deep --confirm`

Adds image/build-cache/brew/npm/pip flush; the marginal loss is ~90 GB of
re-pull time, not data. Evidence gate: same greens as Stage 2 on a cold
image cache.

### Stage 4 — `nos --remove=all --confirm` (or `-y --leave` + fresh run for
full identity reset)

WHAT IS LOST beyond Stage 3: the user SOURCE set (`~/nos` tenants incl.
`~/nos/tenants/**` user files, `~/.nos`, `~/wing`, …); with `--leave` +
fresh run, the persist-and-reuse identity group too (incl. the Bluesky PLC
rotation key — federation identity is not recoverable). Evidence gate: R5
absence verify green → reconverge from data-zero `failed=0` → smoke green.
This stage, passed, is what a non-beta release claim stands on.

### What a blank does NOT restore, because nothing declares it

- `woodpecker_api_token` — an OAuth-derived PAT; the new server DB does not
  know the old token. Since 2026-09-29 the role probes it and re-mints it
  itself (`tools/woodpecker-token.py`), so this holds only until the next converge. Until re-minted,
  `tools/loop-review.py` reads CI as INDETERMINATE and the agent-row sweep
  skips (both say so rather than passing).
- Gitea/GitLab PATs of the same shape (`gitea_api_token` re-mints only via
  the `gitea_agent_forge` toggle; `gitlab_api_token` is manual).
- Anything living only in a realm: manually-created Grafana dashboards,
  Uptime-Kuma monitors beyond the plugin-provisioned set, KEAP ingestion
  bundles prepared-but-not-applied, invited users (the roster in
  `nos_identities` is the floor that reconverges; invited population is not).
- Hand-edited `config.yml` / `credentials.yml` SURVIVE (gitignored files in
  the source checkout, outside every removal scope except a manual repo
  delete) — but their realm-side counterparts (the OAuth apps, the PATs the
  values point at) do not. A value that survives pointing at a realm object
  that did not is the post-blank trap to check first.

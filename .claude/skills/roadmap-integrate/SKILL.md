---
name: roadmap-integrate
description: Batch the branches /roadmap-loop built into one integration branch: rebase on dev, resolve, regenerate, run the full suite ONCE, fix what it finds, turn GATE CONFLICTs into GATE CHANGE commits, and hand the operator one land command plus one combined e2e checklist. Run on demand or nightly, by the main session or a parallel Sonnet.
---

# /roadmap-integrate — one batch, one suite, one land

The full suite runs here, once per batch, not per row (operator 2026-11-08: the
operator must not be the bottleneck, and the suite must not run for every small
change). Input: `## Built` in `~/.cache/nos-roadmap-loop/ledger.md`.

## 1. Assemble

- Freeze the inputs first (row ganglion-evals step 1: the ledger is overwritten and the cache is
  no git, so past batches cannot be replayed): copy `ledger.md`, `watch.md`, `top-to-loop.md` and
  `notes/` to `~/.cache/nos-roadmap-loop/frozen/<YYYY-MM-DD>/`, with `shas.txt` holding
  `git rev-parse origin/dev origin/loop/dev` and each fix branch tip. Never edit a frozen dir.
- Run `git fetch -q origin`. The batch is `origin/loop/dev`: every `## Built`
  row is already in it, in order (roadmap-loop fast-forwards each one).
- Create `integrate/<YYYY-MM-DD>` at `origin/loop/dev`. If `origin/dev` is not
  an ancestor of it, merge `origin/dev` in.
- Run `tools/loop-branch-guard.py origin/dev origin/loop/dev` before anything else is added.
  Each `HELD` line is a loop commit that touched tests, gates, the ratchet, `.claude/`, CI
  workflows, the push guards or operator files, which the loop must not write. Read each one in
  a fresh context: drop its branch (a `## Roadblocks` line), or keep it only when a ruling in
  the row covers it and say so in the batch file. Never keep one silently (operator 2026-11-26).
- Then add the session's own fix branches by cherry-pick; they are outside that range.
- Generated files conflict by nature (the graph, the body plan, the imprint,
  the pin). Take either side, then run `tools/regenerate.py` after the last
  pick. Commit the result as
  `chore: regenerate generated files`.
- If a real conflict needs a judgement, drop that branch from the batch and add
  a Roadblocks line. Never guess at its intent.

## 2. Gate conflicts

For each branch whose notes flag **GATE CONFLICT**, read the gate and the
ruling it cites.
- The ruling is the operator's, in the row or the ledger: change the gate in a
  commit whose subject says `GATE CHANGE` and whose body cites the ruling. It
  may be the same commit as the code (gates.md §7, 2026-11-10). Show the gate
  red against `origin/dev`'s code and green on the batch.
- There is no ruling: drop the branch and put the question in
  `## Questions`.

## 3. Suite, once

- Create a fixed detached worktree, `~/.cache/nos-roadmap-loop/suite-wt`, at
  the batch head (`git worktree prune` first).
- Run `tests/fast.sh tests --ignore=tests/e2e > ~/.cache/nos-roadmap-loop/suite-<date>.log 2>&1` and
  wait for the `total:` line. Read the summary with
  `grep -E '^(total:|FAILED|ERROR)'`.
- Run repo-wide ansible-lint if any YAML under roles/, tasks/ or playbooks/
  changed.
- Fix reds on the batch branch, at their root cause. Rerun only the failed
  files, then the full suite once more at the end. If the batch is still red
  after two full runs, drop the guilty branch and put it in `## Roadblocks`.
- Remove the suite worktree on every exit path.
- Any other disk cleanup of worktrees goes through `nos worktrees` (dry run, then `--confirm`), never
  `git worktree remove` by hand: a removed parent takes every worktree nested in it (2026-11-14).

## 4. Journeys (operator 2026-11-29: the top writes them, a pass ships the row)

- For each row whose note has an E2E a browser, an HTTP door or a reader can check, write or
  extend ONE journey under `tests/e2e/journeys`, bound with
  `@pytest.mark.proves("<slug>", runs=("face", "wing"))` (Playwright: tags `@proves:<slug>`,
  `@runs:face`). `runs` names every runtime the journey exercises (`tools/nos_deployed.py` names
  them; `runs=()` for a tool in the clone). Undeclared = the whole roster, which rarely ships. pytest for doors, tiers and readers; Playwright only when
  layout or a click is the claim. One positive case and one negative; register every write with
  its undo (`ResidueLedger`). None for a refactor, a pin or docs.
- A state the journey cannot set up is a `pytest.skip` ("not run"), never a pass; its reason must
  not name a runner variable (`tools/run-journeys.sh` refuses those as switched-off tests).
- Check offline, never run: `pytest tests/e2e/journeys --collect-only -q` and
  `npx playwright test --list`. Commit as `test(e2e): journeys for batch <date>`.

## 5. Postproduction (every batch)

Run a Fable review of the batch diff (2026-11-12: 12 findings in 4 batches, none caught by the
loop's lanes) (`git diff origin/dev...integrate/<date>`)
for security, simplicity and coherence, and whether each journey asserts what its note says,
with a negative case. Fix what it finds and rerun the
affected lanes. If the fixes touch code, run the full suite once more.

## 6. Hand off

- After the LAST commit (review fixes included) run `python3 tools/regenerate.py --check`; stale
  means regenerate and commit again (2026-11-12: a fix after the regenerate turned dev CI red).
- A one-off check never reaches a live service: stub the client, or read a fixture.
- Push the batch with `tools/nos-push origin integrate/<date>`.
- Write `~/.cache/nos-roadmap-loop/batch-<date>.md` with:
  - the converge line: `nos update dev && nos --tags <union of the journeys' runs, plus the
    tags of rows with no journey> && nos journeys` (11-28 left out `face`; the 11-29 run caught it);
  - a table: row, journey, the one assertion; a row with no journey is marked "operator's";
  - the land command:
    `tools/nos-push origin origin/integrate/<date>:dev`. Afterwards loop/dev
    already holds every landed commit, so the loop's next fetch sees `dev` as
    its ancestor and carries on;
  - the branches and rows in the batch, and the ones dropped, with the reason;
  - the suite total line, and what was not verified;
  - one combined e2e checklist, merged from the `notes/` files, ordered by
    journey;
  - the security notes, merged.
- Move each included row with
  `nos dtt update --slug <row> --status review`. Success is written by a reader.
- After the operator's converge + `nos journeys`, read `tools/e2e-status.py --rows` (a file, no
  network) with `--contains <batch head>`: `passed` means every runtime the journey runs carries a
  deployed ref holding the batch head (operator 2026-12-03). Then
  `nos dtt update --slug <row> --status shipped`, the run id in the Log line and the batch file.
  `failed`: it stays `review`, the failure goes in the batch file and to the operator; the journey
  or the code is wrong, and the row goes back to `next` with the failure if it is the code.
  `not run` names the `nos --tags` a runtime lacks: hand that line, then `nos journeys` again.
  No journey: the operator's. Never write the `verified*` columns.
- Clear the included branches from `## Built`, and write a Log line.
- Tell the operator in short, plain Czech: the land command, the batch file,
  and anything that needs his decision.

Never land, never converge, never edit config.yml. No attribution trailers.

## The top agent's other duties (operator 2026-11-11)

The session that integrates is the top of the chain: loop → watcher → top → operator.
It runs on its own cadence (every ~2 h) and needs no prompt from the operator for these:
- **Integrate** when `watch.md` says `integrate:` or the loop has been idle with Built rows.
  Landing on dev stays the operator's: hand him one command.
- **Answer the explore drafts** in `~/.cache/nos-roadmap-loop/explore/`. Read the code the draft
  names; a complete draft that needs no ruling is `accepted` in round 1, and `revise: <what>`
  is only for a real gap (2026-11-14). On accept, capture or update the row with `/dtt-capture` (body = the
  spec, ruling line if any) and commit + `nos dtt seed --sync`.
- **Rule from precedent.** A choice the operator's earlier rulings or the doctrine already
  decide (done → review, ssot/doctrine/gates.md §7, organic names, no new Latte page…) is ruled by citing them.
- **Escalate only what is his:** security posture, money, identity and access, anything
  destructive on the live estate, a new external account. One questionnaire, at most 4 questions;
  22:00–07:00 collect them for the morning report instead of waking him.
- **SECURITY lines in watch.md** are read at once; a real one stops the batch until fixed.
- **End of every tick:** one `loop-ticks` row, `tools/loop-tick.py --role top --phase integrate|answer|idle
  --outcome <o> --ref <branch@sha7|-> --next-wake <s> --reason "<why>"`; the ledger line stays (refused or KEAP
  unreachable: say so there). One pane line per tick, not a narration.

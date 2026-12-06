# Before you reinstall the host: `nos evacuate`

A reinstall of macOS (or a new system disk) erases your home directory. nOS can rebuild every
container, image and organ from the repo, but not the things only this host holds: the secret
store, your `config.yml` and `credentials.yml`, the backups, your keys, the organ stores and
the source of apps you built yourself. `nos evacuate` copies exactly those to a disk that
survives the reinstall.

```bash
nos evacuate /Volumes/MyDisk/pre-reinstall            # dry run: what it would copy, writes nothing
nos evacuate /Volumes/MyDisk/pre-reinstall --confirm  # backup.sh, copy, check the copy, RESTORE.txt
```

## What it copies, and why that set

The list is read from the estate, not typed into the tool:

- **What a full removal would take** (`tasks/removal-set.yml`, the `remove=all` source set):
  `~/.nos` (secrets, `state.yml`, the estate clone with `config.yml` + `credentials.yml`),
  the organ homes (`~/wing`, `~/keap`, `~/cortex`, `~/thalamus`, …), `~/backups`, `~/.acme.sh`.
  A path on another disk than your home (for example `nos_data_root` already on an external SSD)
  is named and skipped: the reinstall does not touch it.
- **Yours, that nOS uses:** `~/.ssh`, `~/agents`, the roadmap seed repo (`NOS_SEED_DIR`).
- **The mkcert CA, only when `tenant_domain` is local** (`.local`, `.lan`, …). A public domain
  has public certificates and no local CA to keep.
- **Your own apps, only if you have any:** for each installed `apps/<name>.yml` whose image has
  no registry (you built it here), its source checkout and the build line. The source is found
  by matching the app's `meta.homepage` against `~/projects/*`; when that fails the tool says
  UNKNOWN and you pass `--app-source <name>=<dir>`. An image written without a registry
  (`nginx:1.27` rather than `docker.io/nginx:1.27`) reads as built here too. Build output
  (`node_modules`, `.venv`, `target`, `worktrees`) is not copied, and each skipped directory is printed.

Everything else in your home (dotfiles, other projects, editor and assistant settings) is yours
to copy; nOS does not guess at it.

## Tips from the first real drill (2026-12-06)

- **Run the dry run twice.** After `--confirm` the tool runs it again by itself; anything that
  changed during the copy (a live log, the seed repo) shows as MISSING and the exit is 1. Run
  `--confirm` again: it copies only the difference.
- **It never deletes**, at the source or the destination, and skips sockets and pipes
  (`~/.nos/thalamus.sock`): macOS `rsync` is openrsync, which has no `--info` and must be told
  to exclude them.
- **Pick a destination on another disk.** The tool warns when the destination is on the disk
  that holds your home. A destination it creates gets mode 0700 (it holds your secrets); an
  existing one keeps its mode, with a warning when others can read it.
- **The Keychain is not copied.** The first converge writes the secret custody back from the
  restored `~/.nos/secrets.yml` and mints the medulla's pair fresh.

## Restore order after the reinstall

The tool prints this and writes it, with your build lines, to `<dest>/RESTORE.txt`.

1. Mount the disk that held `nos_data_root` (and the Docker disk) at the same path as before.
2. Copy home back before anything else: `rsync -a <dest>/home/ ~/`.
3. Bootstrap from the estate clone, which keeps its `config.yml`: `cd ~/.nos/estate && ./bootstrap.sh`.
4. First converge from there: `ansible-playbook main.yml` (it installs `nos`).
5. Your own apps: step 4 stops at the apps image preflight ("Tier-2 image(s) cannot be resolved")
   while a locally built image is missing. Docker is installed by then: run each build line, then `nos` again.
6. Only for service data that was lost: [restore-runbook.md](restore-runbook.md).
   Then check: `tools/red-status.py` and `nos smoke --strict`.

Exit codes: 0 done (or a dry run); 1 incomplete (backup.sh failed, a copy failed, an app source
is unknown or a file is still missing); 64 a usage error (the destination lies inside a source,
`--app-source` without `=`).

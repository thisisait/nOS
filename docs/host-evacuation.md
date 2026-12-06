# Before you reinstall the host: `nos evacuate`

A reinstall of macOS (or a new system disk) erases your home directory. nOS can rebuild every
container, image and organ from the repo, but not the things only this host holds: the secret
store, your `config.yml` and `credentials.yml`, your keys, the backups, the organ stores and the
source of apps you built yourself. `nos evacuate` carries them to a disk that survives the
reinstall, in two parts:

- **`<dest>/spore/` — the secrets, sealed.** The tool calls the spore
  ([`tools/spore/nos-spore.sh`](../tools/spore/nos-spore.sh), rehearsal in
  [`REHEARSAL.md`](../tools/spore/REHEARSAL.md)): an AES-256 image whose passphrase you type.
  It holds `secrets.yml`, `config.yml` + `credentials.yml` from where the converge reads them
  (the estate clone, or the main checkout when there is no clone), `~/.ssh`, the mkcert CA, the
  OpenTofu state, the board keys and every repo's branches. `nos-spore.sh --list` names its files.
- **`<dest>/home/` — everything else, in the open.** Nothing the spore seals is copied here.

```bash
nos evacuate /Volumes/MyDisk/pre-reinstall            # dry run: the spore's inventory and the open set
nos evacuate /Volumes/MyDisk/pre-reinstall --confirm  # backup.sh, seal (asks a passphrase), copy, check
```

macOS only for now: the spore needs `hdiutil` and refuses a destination that `diskutil` does not
report as external (exit 2, nothing written).

## What the open part copies, and why that set

The list is read from the estate, not typed into the tool:

- **What a full removal takes from your home** (`tasks/removal-set.yml`, the `_uninstall_source`
  set): `~/.nos` (without the sealed files), the organ homes (`~/wing`, `~/keap`, `~/cortex`,
  `~/thalamus`, …), `~/backups`, `~/.acme.sh`. A path on another disk than your home (for example
  `nos_data_root` already on an external SSD) is named and skipped. Data directories in your home
  outside `nos_data_root` (`~/n8n`, `~/projects/wordpress`, …) are not copied: they come back from
  the backup, so a failed `backup.sh` is a problem to fix, not to skip.
- **Yours, that nOS uses:** `~/agents`, `~/.cache/nos-roadmap-loop` and `~/nos-exit-audit` when
  present, the roadmap seed repo (`NOS_SEED_DIR`).
- **Your own apps, only if you have any:** for each installed `apps/<name>.yml` whose image has
  no registry (you built it here), its source checkout and the build line. The source is found
  by matching the app's `meta.homepage` against `~/projects/*`; when that fails the tool says
  UNKNOWN and you pass `--app-source <name>=<dir>`. Directories named `node_modules`, `.venv`,
  `target`, `.svelte-kit` or `worktrees` are not copied (never inside `.git`); each is printed.

If the derivation comes out empty or a path does not render (an undefined variable), the tool
refuses with exit 2 instead of copying a partial set.

## Tips

- **The open copy holds backup dumps and keys of the backup tools.** Keep that disk as safe as
  the host; a destination the tool creates gets mode 0700.
- **Running organs keep writing.** The re-check after the copy names each file that changed
  meanwhile (a live log, a SQLite `-wal`) without failing the run; `--confirm` again copies the
  difference. Live databases are restored from the backup dumps, not from this copy.
- **A retry does not repeat the slow parts:** `backup.sh` runs once per destination (`--backup`
  runs it again) and a spore that sealed is not redone. An image left by a failed seal is named
  UNFINISHED and the run stays incomplete until you move it aside and seal again.
- **The spore refuses LOST rows** (a directory under `~/projects` that is no git repo, a worktree
  with uncommitted changes). Read them, commit what matters, then pass `--accept-loss`.
- **The Keychain is not copied.** The first converge writes the secret custody back from the
  restored `~/.nos/secrets.yml` and mints the medulla's pair fresh.
- **A plaintext copy you made by hand before this tool** (the 2026-12-06 drill copied
  `secrets.yml` and `credentials.yml` in the open) is yours to delete once the reinstall is done.

## Restore order after the reinstall

The tool prints this and writes it, with your build lines, to `<dest>/RESTORE.txt`. It is read
from the playbook and the spore, and has not yet been rehearsed end to end on a reinstalled host.

1. Mount the disk that held `nos_data_root` (and the Docker disk) at the same path as before.
2. Grow the sealed part back: `bash <dest>/spore/germinate.sh --confirm` (the passphrase). It
   places `~/.nos`, `~/.ssh`, the CA, every repo and the estate clone with its `config.yml`.
3. Then the open part, never over what step 2 placed: `rsync -a --ignore-existing <dest>/home/ ~/`.
4. First converge from the estate clone: `ansible-playbook main.yml` (it installs `nos`).
5. Your own apps: step 4 stops at the apps image preflight ("Tier-2 image(s) cannot be resolved")
   while a locally built image is missing. Docker is installed by then: run each build line, then `nos` again.
6. Service data: [restore-runbook.md](restore-runbook.md). Then check: `tools/red-status.py` and
   `nos smoke --strict`.

Exit codes: 0 done (or a dry run); 1 incomplete (`backup.sh`, the seal or a copy failed, an app
source is unknown); 2 refused (see above, or `config.yml` and `credentials.yml` resolve to
different directories); 64 a usage error.

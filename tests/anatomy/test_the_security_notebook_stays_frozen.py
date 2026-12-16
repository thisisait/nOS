"""The security notebook in git is frozen at cycle 125 and never promoted again.

WHY (operator ruling 2026-12-16): the repo is public, and the next promotion of
~/.nos/security would have published a pending finding about the operator's own
estate before it was fixed. It was caught before any push. The committed copy stays
as history (no rewrite); the live notebook is private.

Red when a commit changes, removes or adds a scanner file under docs/llm/security/.
Hashes are pinned in tests/fixtures/, not read from f4e15576f, so a shallow CI clone sees them.
The two agent prompts may change; they are instructions, not findings.
"""
import hashlib
import json
from pathlib import Path

NOTEBOOK = Path(__file__).resolve().parents[2] / "docs/llm/security"
PROMPTS = {"monitor-prompt.md", "pentest-task.md"}
# sha256 of each file as promoted by f4e15576f (cycle 125), kept out of this file:
# test_a_fixture_is_never_a_real_secret.py reads a 64-hex literal as a credential.
FROZEN = json.loads((Path(__file__).resolve().parents[1] / "fixtures/security-notebook-cycle125.json").read_text(encoding="utf-8"))


def test_no_scanner_file_moves_past_cycle_125():
    # scan.log is gitignored scanner output; dotfiles (.DS_Store) are never committed.
    on_disk = {p.name for p in NOTEBOOK.iterdir()
               if p.is_file() and p.name != "scan.log" and not p.name.startswith(".")}
    added = sorted(on_disk - set(FROZEN) - PROMPTS)
    assert not added, f"new notebook file(s) {added}: the notebook is private since 2026-12-16 — do not promote"
    changed = sorted(n for n, sha in FROZEN.items()
                     if not (NOTEBOOK / n).is_file()
                     or hashlib.sha256((NOTEBOOK / n).read_bytes()).hexdigest() != sha)
    assert not changed, f"{changed} moved off the cycle-125 copy: the notebook is private since 2026-12-16 — do not promote"
    assert json.loads((NOTEBOOK / "scan-state.json").read_text(encoding="utf-8"))["scan_cycle"] == 125

"""The security notebook in git is frozen at cycle 125 and never promoted again.

WHY (operator ruling 2026-12-16): the repo is public, and the next promotion of
~/.nos/security would have published a pending finding about the operator's own
estate before it was fixed. It was caught before any push. The committed copy stays
as history (no rewrite); the live notebook is private.

Red when a commit changes, removes or adds a scanner file under docs/llm/security/.
Hashes are pinned here, not read from f4e15576f, so a shallow CI clone sees them.
The two agent prompts may change; they are instructions, not findings.
"""
import hashlib
import json
from pathlib import Path

NOTEBOOK = Path(__file__).resolve().parents[2] / "docs/llm/security"
PROMPTS = {"monitor-prompt.md", "pentest-task.md"}
# sha256 of each file as promoted by f4e15576f (cycle 125).
FROZEN = {
    "2026-04-08-03-advisory.md": "45304ba25c4d7a230c8a334f87db59ad938b3440a5accf5b4cdc2e6f13a54ec4",
    "2026-04-08-cycle3-advisory.md": "7b4014ccb7820a6a33a10532332430a859a62af86391b2421a10f07015683084",
    "2026-04-08-vuln-report.md": "70e11247ee62eb748710a0f156c2fabfa8f08775b65708aa4c33a52da7530535",
    "2026-04-08-weekly-advisory.md": "dacf14a8873d385ceb7c93b107b098e8deeca6f995d640352682fb03cf0cd0c3",
    "2026-04-09-01-advisory.md": "b50029b6aef9ace4f2a37d828a0550a894d037b755b689b88e9f7816fbbb92df",
    "2026-04-09-02-advisory.md": "d818def18a29d3fd64a27b0d4c6411cd847271c8bdc6b9b4aab86a1d19eda2c9",
    "2026-04-09-weekly-advisory.md": "f4753e2a5254c650c020b10a16d764a3b863b39dbd724af61dc3dddb85e0ff48",
    "2026-04-10-01-advisory.md": "5207e0cad6a0d4be563bcbead9430e8c9fd5ae55326d7a8d2966e77661c251fc",
    "2026-04-10-02-advisory.md": "2b2406d0465223dd1a3b1ed10ca57adce321959c3a2fb16099ded57344faa87e",
    "2026-04-10-03-advisory.md": "1c383beb44fa5b845bed81d7093d404485af0f1c89d0afb680f9a09ffe9dc7b8",
    "2026-04-11-01-advisory.md": "013a90f10d1cdb4ae8de419c377a20fba5fff3f6ec6e5b17965ead1829b7cc12",
    "2026-04-11-02-advisory.md": "e9d3a5c1d384cf2f5c040f13f8c0267290d503174542e42385a2b935223a86ed",
    "2026-05-07-02-advisory.md": "a67024e66c86e0af2fdbfb76cd54e6603209ec7190608fc9046546e1f50c31eb",
    "2026-05-24-multiagent-review.md": "ccd0da3c242ab05c6bc6491575e3d2fbcaa179ca9f1b2bc8dc3cd847b97f986c",
    "attack-surface.json": "d8ec0e6e5da270ef5e8dcb2c0d85ef19f7d933e0cddf99965dd730cdd8ce5c8c",
    "audit-manifest.json": "a3835a6e12da7224ca23f2d22c9bb16f48b8b658a4d8b3373cb1c172f714e1a6",
    "misconfig-findings.json": "700fb829bf18d80414d62e5ea0b55036402a18aec885a22a3e9f3e4b439dc7f3",
    "pentest-journal.json": "e9364e6c966b52627d7d28bf95d4fc405623afb69a0e96f203a1e13b20b88676",
    "remediation-queue.json": "0429a7682e13e8a995c55083f14da2b476a4abb72bc5d3a08e7355ef9385fb99",
    "scan-state.json": "07d7af3406a7ac501e622fcddca3c1741baf6326d9ba9832190a505d3b63420e",
    "version-pins-proposal.json": "9a9b1c76b1efc2fc1ff3cac867ba7b0bb34fb64fab157c0020c2ae6587696541",
    "versions.json": "90649b4b490871342eec6e27390b0be5467fe89123b25c048bb6fe9440d6c256",
}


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

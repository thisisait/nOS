"""red-status must ask the scanner's own notebook whether the scan ran.

MEASURED 2026-09-23. red-status reported "security scan stale — last full scan
16 d ago". Both scan-state.json files exist and disagreed by 16 days and 9
cycles:

    ~/.nos/security/scan-state.json    last_full_scan 2026-09-23T02:19  cycle 64
    docs/llm/security/scan-state.json  last_full_scan 2026-09-07T02:05  cycle 55

The scanner had run that morning. What was stale was the git PROMOTION of its
notebook — and scan-runner.sh says which is which in its own header: "Live
notebook is ~/.nos/security. Git copies under docs/llm/security/ are the last
promotion, not this writer's target."

The cost was not academic. That false red sat in the report while a real
CVSS 9.2 went unnoticed, and it taught its reader that "scan stale" is
background noise — the exact way a reader stops being read.

The promotion lag was kept as its own red line until 2026-12-16, when the
operator ruled the notebook private: the git copy is frozen at cycle 125 and
never promoted again, so its lag is permanent and no longer a finding.
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

spec = importlib.util.spec_from_file_location("red_status", ROOT / "tools" / "red-status.py")
red = importlib.util.module_from_spec(spec)
spec.loader.exec_module(red)


def test_the_scan_state_read_is_the_writers_target_not_the_git_copy():
    live = str(red.SCAN_STATE)
    assert "docs/llm/security" not in live, (
        f"red-status reads the PROMOTED copy ({live}) — its age answers "
        "'when was the notebook last committed', never 'did the scan run'"
    )
    assert live.endswith("scan-state.json")
    assert ".nos/security" in live or "NOS_SECURITY_DIR" in live


def test_a_live_cycle_past_the_frozen_copy_is_not_red():
    """Ruling 2026-12-16: the notebook is private, the git copy frozen at 125."""
    lines = red.reds({"security_scan": {
        "stale": False, "age": "13 h ago", "cycle": 130, "scan_failed": [],
        "promoted_cycle": 125, "promoted_age": "11 d ago", "promotion_behind": True,
    }})
    assert not any("not promoted" in x for x in lines), lines
    assert not hasattr(red, "SCAN_STATE_PROMOTED"), "red-status reads the frozen git copy again"

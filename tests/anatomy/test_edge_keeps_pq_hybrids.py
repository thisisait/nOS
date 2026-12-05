"""Gate (row pqc-readiness, slice 5): nothing sets curvePreferences, so the edge keeps ML-KEM.

Go's crypto/tls offers X25519MLKEM768 (+ two more hybrids) when curvePreferences is empty;
measured live on every edge name 2026-12-05. A set list is an allow-set: a "hardening" that
names only classical curves turns the edge into harvest-now-decrypt-later bait with no error.
Nothing sets it today, so any mention is the change to look at (text, not a parser to fool).
"""
from __future__ import annotations

import pathlib

REPO = pathlib.Path(__file__).resolve().parents[2]
WHERE = ("roles/*/templates/**/*", "files/anatomy/plugins/**/*", "apps/*.yml")


def mentions(text: str) -> bool:
    return "curvepreferences" in text.lower()


def test_nothing_sets_curve_preferences():
    hits = sorted({str(p.relative_to(REPO)) for g in WHERE for p in REPO.glob(g)
                   if p.is_file() and mentions(p.read_text(errors="ignore"))})
    assert not hits, f"curvePreferences can silently drop the ML-KEM hybrids; leave it unset: {hits}"


def test_the_detector_sees_any_spelling():
    assert mentions("      curvePreferences:\n        - CurveP384\n")
    assert mentions("CurvePreferences = {{ x | to_json }}")

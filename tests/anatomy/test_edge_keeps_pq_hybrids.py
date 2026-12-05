"""Gate (row pqc-readiness, slice 5): no Traefik TLS option silently drops the ML-KEM hybrids.

Go's crypto/tls offers X25519MLKEM768 (+ two more hybrids) when curvePreferences is empty.
A set list is an allow-set: a "hardening" that names only classical curves turns the edge
back into harvest-now-decrypt-later bait with no error anywhere (research 2026-12-03).
So: no curvePreferences at all, or one that names every hybrid.
"""
from __future__ import annotations

import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[2]
HYBRIDS = {"X25519MLKEM768", "SecP256r1MLKEM768", "SecP384r1MLKEM1024"}
_LIST = re.compile(r"curvePreferences:\s*(\[[^\]]*\]|(?:\n\s*-\s*\S+)+)", re.I)


def missing(text: str) -> list[set[str]]:
    return [HYBRIDS - set(re.findall(r"[A-Za-z0-9]+", m.group(1))) for m in _LIST.finditer(text)
            if HYBRIDS - set(re.findall(r"[A-Za-z0-9]+", m.group(1)))]


def test_no_tls_option_drops_a_hybrid():
    bad = {str(p.relative_to(REPO)): miss for p in [*REPO.glob("roles/pazny.traefik/templates/**/*.j2"),
                                                    *REPO.glob("apps/*.yml")]
           for miss in missing(p.read_text())}
    assert not bad, f"curvePreferences without every ML-KEM hybrid (leave it unset): {bad}"


def test_the_detector_sees_a_classical_list():
    assert missing("tls:\n  options:\n    x:\n      curvePreferences:\n        - CurveP384\n        - X25519\n")
    assert missing("curvePreferences: [X25519MLKEM768, X25519]")
    assert not missing("curvePreferences: [X25519MLKEM768, SecP256r1MLKEM768, SecP384r1MLKEM1024, X25519]")

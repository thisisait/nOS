"""Wing takes the person from a delegation token bound to the door's bearer (identity plan B2).

WHY (rulings 2026-12-11 #6/#7). Wing believed X-Nos-User-* from any process holding the
face-bff or thalamus bearer. A Txn-Token is signed by Bone (files/anatomy/contracts/delegation.yml),
names one audience (Wing), lives <= 300 s, and names its door: act.sub must be the door of the
bearer row that presents it, so a stolen token without its bearer, or one door's token on the
other's bearer, speaks for no one. A forged person reads another's sessions, so this is a gate.
Dual-accept: the legacy headers still work while wing_delegation_required is false.

What runs: the REAL Api presenters through Presenter::run (the harness of
test_face_user_owns_its_sessions.py plus a thalamus row and the Txn-Token header). Tokens are
signed here with the contract fixture's FAKE seed; nothing leaves the process.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time

import shlex

import pytest
import test_a_host_job_runs_under_its_organ_name as R
from test_face_user_owns_its_sessions import (_PRESENTERS, _PURE, AUTOLOAD, REPO, WING, _agents, _php,
                                              needs_php, needs_vendor)

ed25519 = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
from cryptography.hazmat.primitives import serialization  # noqa: E402

FIXTURE = json.loads((REPO / "files/anatomy/contracts/fixtures/delegation/delegation.fixture.json").read_text())
JWK = FIXTURE["jwks"]["keys"][0]
S = f"spiffe://{FIXTURE['trust_domain']}"
_KEY = ed25519.Ed25519PrivateKey.from_private_bytes(hashlib.sha256(FIXTURE["seed_leaf"].encode()).digest())
_OTHER = ed25519.Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"FAKE-not-bone").digest())


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def txn(door="face-bff", aud="wing", sub="alice", groups=("nos-users",), ttl=300, age=0,
        header=None, key=_KEY, **claims) -> str:
    """A compact Txn-Token as Bone mints it (delegation.py), with one thing changed per case."""
    now = int(time.time()) - age
    head = _b64(json.dumps(header or {"alg": "EdDSA", "kid": JWK["kid"], "typ": "txntoken+jwt"}).encode())
    body = {"iss": f"{S}/organ/bone", "aud": f"{S}/organ/{aud}", "sub": sub, "act": {"sub": f"{S}/door/{door}"},
            "tctx": {"groups": list(groups)}, "scope": "wing.read wing.write", "txn": "FAKE-txn-0001",
            "iat": now, "exp": now + ttl, "jti": "00000000-0000-4000-8000-000000000001", "nos_deleg": 1, **claims}
    signing = f"{head}.{_b64(json.dumps(body).encode())}"
    return f"{signing}.{_b64(key.sign(signing.encode()))}"


@pytest.fixture(autouse=True)
def _verifier_env(monkeypatch):
    """What wing.plist.j2 renders: the JWKS, the trust domain, and the flag (off)."""
    monkeypatch.setenv("NOS_DELEGATION_JWKS", json.dumps(FIXTURE["jwks"]))
    monkeypatch.setenv("NOS_TRUST_DOMAIN", FIXTURE["trust_domain"])
    monkeypatch.delenv("WING_DELEGATION_REQUIRED", raising=False)


_IRIS = "thalamus:e1e1e1e1-0000-4000-8000-000000000001"
_TOKENS = "$cache = new Nette\\Caching\\Storages\\DevNullStorage;"
_HEADERS = "'x-nos-user-groups' => $c['groups'] ?? null]"


def _harness() -> str:
    for anchor in (_TOKENS, _HEADERS):
        assert _PRESENTERS.count(anchor) == 1, f"the borrowed harness moved: {anchor!r}"
    return (_PRESENTERS
            .replace(_TOKENS, "$pdo->query('INSERT INTO api_tokens', ['token' => hash('sha256', 'thal'), "
                              "'name' => 'thalamus', 'scopes' => 'wing.write']);\n" + _TOKENS)
            .replace(_HEADERS, "'x-nos-user-groups' => $c['groups'] ?? null, 'txn-token' => $c['txn'] ?? null]"))


def _run(tmp_path, cases: list[dict]) -> list[dict]:
    return _php(_harness(), str(AUTOLOAD), str(_agents(tmp_path)), json.dumps(cases))


def _list(token="bff-secret", **who) -> dict:
    return {"presenter": "Agents", "method": "GET", "params": {"action": "sessions", "name": "helper"},
            "token": token, **who}


def _start(token="bff-secret", **who) -> dict:
    body = {"prompt": "hi", **({"parent": _IRIS} if token == "thal" else {})}
    return {"presenter": "Agents", "method": "POST", "params": {"action": "sessions", "name": "helper"},
            "body": body, "token": token, **who}


def _actors(res: dict) -> list[str]:
    return sorted(r["actor_id"] for r in res["body"]["data"])


@needs_php
@needs_vendor
def test_a_token_bound_to_its_door_is_the_person(tmp_path):
    """RED on the base: the face-bff bearer with a Txn-Token and no X-Nos-User-* was 401."""
    raw = _KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    assert _b64(raw) == JWK["x"] and hashlib.sha256(raw).hexdigest()[:16] == JWK["kid"], "the harness key is the contract's"
    listed, started, thal, forged, ro_list, ro_start, ro_thal = _run(tmp_path, [
        _list(txn=txn()),
        _start(txn=txn()),
        _start(token="thal", txn=txn(door="thalamus")),
        _list(txn=txn(), uid="bob", groups="nos-admins"),   # the headers beside a token are not read
        _list(txn=txn(scope="wing.read")),
        _start(txn=txn(scope="wing.read")),
        _start(token="thal", txn=txn(door="thalamus", scope="wing.read wing.writer")),
    ])
    # Narrowed 2026-12-11 (KEAP's rule): a token without wing.write reads, and writes nothing.
    assert ro_list["code"] == 200 and _actors(ro_list) == ["user:alice"], ro_list
    for ro in (ro_start, ro_thal):
        assert ro["code"] == 403 and ro["body"]["error"] == "delegation token lacks wing.write", ro
    assert listed["code"] == 200 and _actors(listed) == ["user:alice"], listed
    assert started["code"] == 202 and started["body"]["actor_id"] == "user:alice", started
    assert thal["code"] == 202 and thal["body"]["actor_id"] == "user:alice", thal
    assert forged["code"] == 200 and _actors(forged) == ["user:alice"], forged


def _systemd_jwks(jwks: dict) -> list:
    """NOS_DELEGATION_JWKS as each Linux EnvironmentFile renders it, read the systemd way. shlex (posix) is close
    enough: quotes and backslashes are read, nothing expands (review 2026-12-11: bare JSON lost its quotes)."""
    got = []
    for rel in ("roles/pazny.wing/templates/wing.env.j2", "roles/pazny.thalamus/templates/thalamus.env.j2"):
        text = R._render((REPO / rel).read_text(encoding="utf-8"), nos_delegation_jwks=jwks, medulla_read_routes=["pulse"])
        lines = [ln for ln in text.splitlines() if ln.startswith("NOS_DELEGATION_JWKS=")]
        assert len(lines) == 1, f"{rel} renders no NOS_DELEGATION_JWKS line"
        words = shlex.split(lines[0])
        assert len(words) == 1, f"{rel}: systemd splits the line: {lines[0]}"
        got.append(json.loads(words[0].split("=", 1)[1]))
    return got


@needs_php
def test_the_end_user_names_the_door_that_spoke(monkeypatch):
    # The env file's JWKS is the JWKS, a ' in it included (tojson writes \u0027); Wing then verifies with it.
    quoted = {"keys": [{**JWK, "kid": "it's"}]}
    assert _systemd_jwks(quoted) == [quoted, quoted]
    wing_env, thalamus_env = _systemd_jwks(FIXTURE["jwks"])
    assert wing_env == thalamus_env == FIXTURE["jwks"]
    monkeypatch.setenv("NOS_DELEGATION_JWKS", json.dumps(wing_env))
    pure = _PURE.replace("[$tok, $uid, $groups]", "[$tok, $uid, $groups, $t]").replace(
        "EndUser::fromRequest($tok, $uid, $groups)", "EndUser::fromRequest($tok, $uid, $groups, $t)").replace(
        "[$u->actorId(), $u->scope()]", "[$u->actorId(), $u->scope(), $u->actor]")
    got = _php(pure, str(WING / "app/Security/CanonicalUid.php"), str(WING / "app/Security/EndUser.php"), json.dumps([
        ["face-bff", None, None, txn(groups=["nos-users", "NOS-ADMINS"])],
        ["face-bff", "alice", "nos-users", None],
        ["ansible-provisioned", None, None, txn()],
    ]))
    assert got == [["user:alice", None, f"{S}/door/face-bff"], ["user:alice", "user:alice", None], None]


@needs_php
@needs_vendor
def test_a_token_that_does_not_hold_is_no_one(tmp_path, monkeypatch):
    """Each refused token is 401 and never falls back to the X-Nos-User-* beside it."""
    alice = {"uid": "alice", "groups": "nos-users"}
    cases = {
        "thalamus door on the face-bff bearer": _list(txn=txn(door="thalamus")),
        "face-bff door on the thalamus bearer": _start(token="thal", txn=txn()),
        "keap audience": _list(txn=txn(aud="keap")),
        "expired": _list(txn=txn(age=301)),
        "lives longer than 300 s": _list(txn=txn(ttl=301)),
        "issued in the future": _list(txn=txn(age=-120)),
        "signed by another key": _list(txn=txn(key=_OTHER)),
        "unknown kid": _list(txn=txn(header={"alg": "EdDSA", "kid": "61fec0e3ae1c6f95", "typ": "txntoken+jwt"})),
        "alg none": _list(txn=txn(header={"alg": "none", "kid": JWK["kid"]})),
        "another issuer": _list(txn=txn(iss=f"{S}/organ/wing")),
        "another trust domain": _list(txn=txn(act={"sub": "spiffe://other.example/door/face-bff"})),
        "not a delegation": _list(txn=txn(nos_deleg=0)),
        "non-canonical sub": _list(txn=txn(sub="Alice")),
        "fixture valid (keap, expired)": _list(txn=".".join(FIXTURE["samples"]["valid"][k] for k in ("protected", "payload", "signature"))),
        "bad signature beside good headers": _list(txn=txn()[:-4] + "AAAA", **alice),
        "garbage": _list(txn="not.a.jws", **alice),
    }
    got = _run(tmp_path, list(cases.values()))
    assert {k: g["code"] for k, g in zip(cases, got)} == dict.fromkeys(cases, 401)
    # Fail closed: no JWKS rendered means no token holds; the headers still do.
    monkeypatch.setenv("NOS_DELEGATION_JWKS", "{}")
    (tmp_path / "nokey").mkdir()
    token, legacy = _run(tmp_path / "nokey", [_list(txn=txn()), _list(**alice)])
    assert token["code"] == 401 and legacy["code"] == 200, (token, legacy)


@needs_php
@needs_vendor
def test_required_ends_the_legacy_headers(tmp_path, monkeypatch):
    monkeypatch.setenv("WING_DELEGATION_REQUIRED", "1")
    legacy, token, thal = _run(tmp_path, [
        _list(uid="alice", groups="nos-users"),
        _list(txn=txn()),
        _start(token="thal", uid="alice", groups="nos-users"),
    ])
    assert legacy["code"] == 401 and thal["code"] == 401, (legacy, thal)
    assert token["code"] == 200 and _actors(token) == ["user:alice"], token

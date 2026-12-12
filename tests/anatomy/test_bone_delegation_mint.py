"""Bone mints a delegation token: this door speaks for this person to this one service.

WHY (identity plan B2, rulings 2026-12-11 #6/#7). Authentik 2026.5.9 has no RFC 8693
exchange, and the face, thalamus and receptor hold no subject token, so one organ signs
with an asymmetric key. A forged token speaks for any person, so this stays a gate.
Contract: files/anatomy/contracts/delegation.yml; fixture beside it.

What runs: Bone's real main.py over TestClient with the real verify_token and a FAKE
RS256 client key in its JWKS cache; the FAKE Ed25519 seed from the fixture. Nothing
leaves the process.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import pathlib
import subprocess
import sys
import time

import pytest
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
BONE = REPO / "files/anatomy/bone"
FIXTURE = json.loads((REPO / "files/anatomy/contracts/fixtures/delegation/delegation.fixture.json").read_text())
FACE_WING = json.loads((REPO / "files/anatomy/contracts/face-wing.fixture.json").read_text())
ISSUER = "https://auth.test.example/"
TD = FIXTURE["trust_domain"]
SPIFFE = f"spiffe://{TD}"

sys.path.insert(0, str(REPO / "tools"))
from nos_identity import canonical_actor, default_config  # noqa: E402

pytest.importorskip("fastapi")
jwt = pytest.importorskip("jwt")
pytest.importorskip("cryptography")
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

_RSA = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture()
def bone(monkeypatch):
    from starlette.testclient import TestClient  # noqa: PLC0415

    groups = ",".join(g["name"] for g in default_config()["authentik_default_groups"])
    for k, v in {"AUTHENTIK_OIDC_ISSUER": ISSUER, "AUTHENTIK_JWKS_URL": ISSUER + "jwks/",
                 "BONE_REQUIRE_JWT_AUTH": "1", "BONE_DELEGATION_SEED": FIXTURE["seed_leaf"],
                 "NOS_TRUST_DOMAIN": TD, "BONE_DELEGATION_GROUPS": groups}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.syspath_prepend(str(BONE))
    for name in ("migrations", "upgrades", "patches", "coexistence", "state", "events", "auth", "otel", "delegation"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    spec = importlib.util.spec_from_file_location("bone_main_under_test", BONE / "main.py")
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    auth = sys.modules["auth"]
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(_RSA.public_key(), as_dict=True) | {"kid": "fake-kid", "alg": "RS256"}
    auth._jwks_cache._keys = {"fake-kid": jwt.PyJWK(jwk)}
    auth._jwks_cache._cached_at = time.time()
    return TestClient(main.app)


def _client_jwt(client_id: str, scope: str) -> str:
    now = int(time.time())
    claims = {"iss": ISSUER, "azp": client_id, "aud": client_id, "sub": f"ak-{client_id}",
              "iat": now, "exp": now + 600, "scope": scope}
    return jwt.encode(claims, _RSA, algorithm="RS256", headers={"kid": "fake-kid"})


def _mint(client, client_id, granted, **body):
    body = {"sub": "akadmin", "groups": ["nos-admins"], "aud": "keap"} | body
    return client.post("/api/v1/delegation/token", json=body,
                       headers={"Authorization": f"Bearer {_client_jwt(client_id, granted)}"})


def _verify(token: str, aud: str) -> dict:
    key = jwt.PyJWK(FIXTURE["jwks"]["keys"][0])
    return jwt.decode(token, key.key, algorithms=["EdDSA"], audience=aud, issuer=f"{SPIFFE}/organ/bone")


def test_a_door_mints_a_keap_token_the_fixture_key_verifies(bone):
    r = _mint(bone, "nos-mcp-tables", "nos:delegate:keap", scope="keap.read", txn="act-42")
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    header = jwt.get_unverified_header(token)
    assert header == {"alg": "EdDSA", "typ": "txntoken+jwt", "kid": FIXTURE["jwks"]["keys"][0]["kid"]}
    c = _verify(token, f"{SPIFFE}/organ/keap")
    assert c["sub"] == "akadmin" and c["act"] == {"sub": f"{SPIFFE}/door/mcp-tables"}
    assert c["tctx"] == {"groups": ["nos-admins"]} and c["scope"] == "keap.read" and c["txn"] == "act-42"
    assert c["nos_deleg"] == 1 and c["jti"] and 0 < c["exp"] - c["iat"] <= 300


def test_an_audience_without_its_scope_is_forbidden(bone):
    assert _mint(bone, "nos-mcp-tables", "nos:delegate:keap", aud="wing").status_code == 403


def test_a_client_that_is_not_a_door_cannot_mint_even_with_the_scope(bone):
    assert _mint(bone, "nos-openclaw", "nos:delegate:keap nos:delegate:wing").status_code == 403


def test_a_read_only_door_cannot_ask_for_write(bone):
    assert _mint(bone, "nos-receptor", "nos:delegate:keap", scope="keap.write").status_code == 403


# Loops, not parametrize: tests/anatomy's size feeds the loop judge ratchet (test_loop_judge_runner).
def test_the_face_wing_fixture_decides_which_sub_mints(bone):
    canonical = {c["uid"] for c in FACE_WING["fold"] + FACE_WING["claims"] if c["uid"]}
    got = {sub: _mint(bone, "nos-face-bff", "nos:delegate:keap", sub=sub).status_code
           for sub in [*canonical, *FACE_WING["not_canonical"]]}
    assert got == {sub: 200 if sub in canonical else 400 for sub in got}


def test_an_undeclared_value_is_refused(bone):
    for body in ({"groups": ["authentik Admins"]}, {"groups": "nos-admins"}, {"aud": "bone"},
                 {"scope": "wing.read"}, {"txn": "x" * 129}, {"ttl": 3600}):
        assert _mint(bone, "nos-face-bff", "nos:delegate:keap nos:delegate:wing", **body).status_code in (400, 422), body


def test_no_client_bearer_no_token(bone):
    assert bone.post("/api/v1/delegation/token", json={"sub": "akadmin", "aud": "keap"}).status_code == 401


def test_jwks_route_and_the_converge_render_serve_one_key(bone):
    served = bone.get("/api/v1/delegation/jwks").json()
    rendered = subprocess.run([sys.executable, str(BONE / "delegation.py")], input=FIXTURE["seed_leaf"],
                              capture_output=True, text=True, check=True).stdout
    assert served == json.loads(rendered) == FIXTURE["jwks"]
    k = served["keys"][0]
    raw = base64.urlsafe_b64decode(k["x"] + "==")
    import hashlib  # noqa: PLC0415
    assert k["kid"] == hashlib.sha256(raw).hexdigest()[:16]


def test_an_empty_leaf_renders_no_jwks(bone, monkeypatch):
    # A _pw_ leaf is one the password prefix computes (operator ruling 2026-12-11 R2): refused like none.
    pw = "changeme_pw_delegation_signing"
    for leaf in ("", " \n", pw):
        r = subprocess.run([sys.executable, str(BONE / "delegation.py")], input=leaf, capture_output=True, text=True)
        assert r.returncode != 0 and not r.stdout, leaf
    monkeypatch.setenv("BONE_DELEGATION_SEED", pw)
    assert bone.get("/api/v1/delegation/jwks").status_code == 503


def test_the_converge_passes_the_seed_on_stdin_never_argv():
    tasks = yaml.safe_load((REPO / "main.yml").read_text())[0]
    flat = [t for blk in ("pre_tasks", "tasks") for t in tasks.get(blk) or []]
    task = next(t for t in flat if "delegation.py" in json.dumps(t))
    cmd = task["ansible.builtin.command"]
    assert "bone_delegation_seed" in str(cmd["stdin"]) and "seed" not in json.dumps(cmd["argv"])
    assert task.get("no_log") is True and "always" in task.get("tags", [])


# ── The fixture the verifiers (B2-VERIFY, B2-KEAP) read ───────────────────────


def _compact(sample: dict) -> str:
    return ".".join((sample["protected"], sample["payload"], sample["signature"]))


def test_bone_reproduces_the_valid_fixture_byte_for_byte(bone):
    import delegation  # noqa: PLC0415 - loaded by main.py from BONE
    v = FIXTURE["samples"]["valid"]
    claims = json.loads(base64.urlsafe_b64decode(v["payload"] + "=="))
    assert delegation.sign(claims, FIXTURE["seed_leaf"]) == _compact(v)


def test_each_fixture_sample_meets_its_expectation():
    assert set(FIXTURE["samples"]) == {"valid", "wrong_aud", "expired", "bad_sig", "unknown_kid"}
    for name, s in FIXTURE["samples"].items():
        _check_sample(name, s)


def _check_sample(name, s):
    key = jwt.PyJWK(FIXTURE["jwks"]["keys"][0])
    token = _compact(s)
    opts = {"algorithms": ["EdDSA"], "audience": f"{SPIFFE}/organ/keap", "issuer": f"{SPIFFE}/organ/bone"}
    reasons = {jwt.InvalidAudienceError: "wrong_aud", jwt.ExpiredSignatureError: "expired",
               jwt.InvalidSignatureError: "bad_sig"}
    try:
        if jwt.get_unverified_header(token)["kid"] != key.key_id:
            raise LookupError
        claims = jwt.decode(token, key.key, options={"verify_exp": False, "verify_iat": False}, **opts)
        if not claims["iat"] <= FIXTURE["verify_at"] < claims["exp"]:
            raise jwt.ExpiredSignatureError
        outcome = "accept"
    except LookupError:
        outcome = "unknown_kid"
    except jwt.PyJWTError as e:
        outcome = reasons.get(type(e), repr(e))
    assert outcome == ("accept" if s["expect"] == "accept" else name), (name, outcome)
    assert s["expect"] == ("accept" if name == "valid" else "refuse")


# ── The door table is the config's, and each door is one roster principal ───────


def test_the_door_table_is_the_config_clients_that_may_delegate(bone):
    delegation = sys.modules["delegation"]
    declared = {}
    for c in default_config()["authentik_agent_clients"]:
        caps = c.get("capabilities")
        caps = caps if isinstance(caps, list) else []
        if any(s.startswith("nos:delegate:") for s in caps):
            declared[c["client_id"]] = sorted(s.split(":")[-1] for s in caps if s.startswith("nos:delegate:"))
    assert set(declared) == set(delegation.DOORS)
    for cid, (door, _scopes) in delegation.DOORS.items():
        assert canonical_actor(cid) == f"door:{door}", cid
    for scope in ("nos:delegate:wing", "nos:delegate:keap"):
        assert scope in default_config()["authentik_agent_scopes"]

"""Delegation tokens: this door speaks for this person to this one service (identity plan B2).

Contract: files/anatomy/contracts/delegation.yml (claims, header, refusals, fixture).
Authentik has no RFC 8693 exchange, so Bone signs with Ed25519 (rulings 2026-12-11 #6/#7).
`sub` is asserted by the door, as today; the gain is one audience, <= 300 s and a named door.

Run as a script (the converge's nos_delegation_jwks render): the leaf on stdin, the JWKS on stdout.
"""
from __future__ import annotations

import base64
import hashlib
import json
import sys
from functools import lru_cache

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


@lru_cache(maxsize=2)
def _key(leaf: str) -> tuple[Ed25519PrivateKey, dict]:
    """The leaf string -> its Ed25519 key: seed = sha256(utf-8 leaf), kid = first 16 hex of sha256(raw pub).
    Callers pass the leaf stripped; an empty one would be sha256(""), a key anyone can compute."""
    if not leaf:
        raise ValueError("empty delegation leaf")
    priv = Ed25519PrivateKey.from_private_bytes(hashlib.sha256(leaf.encode("utf-8")).digest())
    raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    x = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return priv, {"kty": "OKP", "crv": "Ed25519", "x": x, "kid": hashlib.sha256(raw).hexdigest()[:16],
                  "alg": "EdDSA", "use": "sig"}


def jwks(leaf: str) -> dict:
    return {"keys": [_key(leaf)[1]]}


def usable(leaf: str) -> bool:
    """A seed minted at random (operator ruling 2026-12-11 R2): never empty, never a _pw_ derivation,
    which anyone who knows the password prefix can compute."""
    return bool(leaf) and "_pw_" not in leaf


if __name__ == "__main__":
    _leaf = sys.stdin.read().strip()
    if not usable(_leaf):
        sys.exit("delegation.py: an empty or _pw_-shaped seed on stdin, no JWKS")  # exit 1: never publish it
    print(json.dumps(jwks(_leaf)))
    sys.exit(0)

# ── The minter (Bone only; the script path above needs nothing below) ─────────────────────────
import os  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402
import uuid  # noqa: E402

import jwt  # noqa: E402
from fastapi import APIRouter, Header, HTTPException  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field  # noqa: E402

import auth  # noqa: E402

TTL = 300  # contract: exp - iat <= 300, never read from the request
AUDS = ("wing", "keap")
#: client_id -> (door, scopes it may carry). Closed: a scope alone never makes a door
#: (nos-openclaw and nos-conductor hold every agent scope). The receptor and the MCP door read only.
DOORS: dict[str, tuple[str, frozenset[str]]] = {
    "nos-face-bff": ("face-bff", frozenset({"wing.read", "wing.write", "keap.read", "keap.write"})),
    "nos-thalamus": ("thalamus", frozenset({"wing.read", "wing.write", "keap.read", "keap.write"})),
    "nos-receptor": ("receptor", frozenset({"keap.read"})),
    "nos-mcp-tables": ("mcp-tables", frozenset({"keap.read"})),
}
_CANONICAL_UID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")  # a fixed point of the face-wing.yml section 1 fold
_TXN = re.compile(r"[A-Za-z0-9._:-]{1,128}")

router = APIRouter(prefix="/api/v1/delegation", tags=["delegation"])


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sub: str
    aud: str
    groups: list[str] = Field(default_factory=list)
    scope: str | None = None
    txn: str | None = None


def _config() -> tuple[str, str, frozenset[str]]:
    leaf, td = os.getenv("BONE_DELEGATION_SEED", "").strip(), os.getenv("NOS_TRUST_DOMAIN", "")
    groups = frozenset(g for g in os.getenv("BONE_DELEGATION_GROUPS", "").split(",") if g)
    if not (usable(leaf) and td and groups):
        raise HTTPException(503, "delegation not configured (seed unset or _pw_-shaped, trust domain or groups unset)")
    return leaf, td, groups


def sign(claims: dict, leaf: str) -> str:
    priv, pub = _key(leaf)
    return jwt.encode(claims, priv, algorithm="EdDSA", headers={"typ": "txntoken+jwt", "kid": pub["kid"]})


@router.get("/jwks")
def get_jwks() -> dict:
    return jwks(_config()[0])


@router.post("/token")
def post_token(body: TokenIn, authorization: str = Header(default="")) -> dict:
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Authorization: Bearer <client_credentials JWT> required")
    if body.aud not in AUDS:
        raise HTTPException(400, f"aud must be one of {list(AUDS)}")
    claims = auth.verify_token(authorization.split(" ", 1)[1].strip(), required_scopes=[f"nos:delegate:{body.aud}"])
    door = DOORS.get(claims.get("azp") or claims.get("client_id") or "")
    if door is None:
        raise HTTPException(403, "this client is not a door")
    leaf, td, declared = _config()
    if not (len(body.sub) <= 64 and _CANONICAL_UID.fullmatch(body.sub)):
        raise HTTPException(400, "sub is not a canonical uid")
    if not set(body.groups) <= declared:
        raise HTTPException(400, "a group outside the declared RBAC groups")
    scope = (body.scope or f"{body.aud}.read").split()
    if not scope or any(not s.startswith(f"{body.aud}.") for s in scope):
        raise HTTPException(400, f"scope must name {body.aud}.*")
    if not set(scope) <= door[1]:
        raise HTTPException(403, f"door {door[0]} may not carry {sorted(set(scope) - door[1])}")
    if body.txn is not None and not _TXN.fullmatch(body.txn):
        raise HTTPException(400, "txn is not an id")
    now = int(time.time())
    spiffe = f"spiffe://{td}"
    token = sign({"iss": f"{spiffe}/organ/bone", "aud": f"{spiffe}/organ/{body.aud}", "sub": body.sub,
                  "act": {"sub": f"{spiffe}/door/{door[0]}"}, "tctx": {"groups": body.groups},
                  "scope": " ".join(scope), "txn": body.txn or str(uuid.uuid4()), "iat": now, "exp": now + TTL,
                  "jti": str(uuid.uuid4()), "nos_deleg": 1}, leaf)
    return {"token": token, "token_type": "txntoken+jwt", "expires_in": TTL}

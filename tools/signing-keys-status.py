#!/usr/bin/env python3
"""Which signing keys this host can use, where each one lives, and which ones nOS pins.

WHY. nOS trusts a signature only from a key pinned in a reviewed `*.allowed_signers` file (chronos
releases, later the operator's signed land: rows secretive-onboarding, operator-signed-land). The
private half must live in hardware that asks the person for every signature: the Secure Enclave
through Secretive on macOS, a FIDO2 key (sk-*) elsewhere. On a Linux host such as the DGX the same
key is reached through an agent forwarded from the Mac (`ssh -A`), and Touch ID still asks on the Mac.
This reader says what the agent holds and how it matches the pins; it never sees a private key.

It reads: `ssh-add -L` on the Secretive agent socket (macOS) or $SSH_AUTH_SOCK, and the repo's
tracked `*.allowed_signers` files. Exit 0 always; an agent it cannot read is UNKNOWN, never empty.

    tools/signing-keys-status.py
    tools/signing-keys-status.py --json
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SECRETIVE_SOCK = Path.home() / "Library/Containers/com.maxgoedjen.Secretive.SecretAgent/Data/socket.ssh"
KEY_TYPES = ("ssh-", "ecdsa-", "sk-")


def fingerprint(blob_b64: str) -> str:
    """OpenSSH's SHA256 fingerprint of a public key blob, as `ssh-keygen -l` prints it."""
    try:
        digest = hashlib.sha256(base64.b64decode(blob_b64, validate=True)).digest()
    except ValueError:
        return "UNREADABLE (not base64)"
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def parse_agent(text: str) -> list[dict]:
    """`ssh-add -L` lines -> [{type, blob, comment}]."""
    keys = []
    for line in text.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].startswith(KEY_TYPES):
            keys.append({"type": parts[0], "blob": parts[1], "comment": parts[2] if len(parts) > 2 else ""})
    return keys


def parse_allowed(text: str, path: str) -> list[dict]:
    """allowed_signers lines (principals [options] keytype key) -> [{principals, namespaces, type, blob, file}]."""
    pins = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        toks = line.split()
        at = next((i for i, t in enumerate(toks) if t.startswith(KEY_TYPES)), None)
        if at is None or at + 1 >= len(toks):
            continue
        opts = " ".join(toks[1:at])
        ns = next((o.split("=", 1)[1].strip('"') for o in opts.split() if o.startswith("namespaces=")), "any")
        pins.append({"principals": toks[0], "namespaces": ns, "type": toks[at], "blob": toks[at + 1], "file": path})
    return pins


def origin(key: dict, via_secretive: bool) -> str:
    if key["type"].startswith("sk-"):
        return "fido2"
    if via_secretive:
        return "secure-enclave"
    return "unknown"


def report(agent_keys: list[dict] | None, pins: list[dict], via_secretive: bool) -> dict:
    """Join what the agent holds with what the repo pins; pure, so the shape is checkable offline."""
    by_blob = {p["blob"]: p for p in pins}
    keys = None if agent_keys is None else [{
        "type": k["type"], "comment": k["comment"], "fingerprint": fingerprint(k["blob"]),
        "origin": origin(k, via_secretive),
        "pinned": (f'{by_blob[k["blob"]]["principals"]} [{by_blob[k["blob"]]["namespaces"]}] in {by_blob[k["blob"]]["file"]}'
                   if k["blob"] in by_blob else None),
    } for k in agent_keys]
    held = {k["blob"] for k in agent_keys or []}
    pinned = [{"principals": p["principals"], "namespaces": p["namespaces"], "file": p["file"],
               "fingerprint": fingerprint(p["blob"]),
               "here": None if agent_keys is None else p["blob"] in held} for p in pins]
    return {"agent": "UNKNOWN" if agent_keys is None else "OK", "keys": keys, "pinned": pinned}


def read_agent() -> tuple[list[dict] | None, str, bool]:
    sock = str(SECRETIVE_SOCK) if SECRETIVE_SOCK.exists() else os.environ.get("SSH_AUTH_SOCK", "")
    if not sock:
        return None, "no Secretive socket and no SSH_AUTH_SOCK", False
    try:
        r = subprocess.run(["ssh-add", "-L"], env={**os.environ, "SSH_AUTH_SOCK": sock},
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"ssh-add: {e}", False
    if r.returncode == 1 and "no identities" in (r.stdout + r.stderr).lower():
        return [], sock, sock == str(SECRETIVE_SOCK)
    if r.returncode != 0:
        return None, (r.stderr.strip() or f"ssh-add exit {r.returncode}")[:200], False
    return parse_agent(r.stdout), sock, sock == str(SECRETIVE_SOCK)


def read_pins() -> list[dict]:
    files = subprocess.run(["git", "-C", str(REPO), "ls-files", "*.allowed_signers"],
                           capture_output=True, text=True).stdout.split()
    return [p for f in files for p in parse_allowed((REPO / f).read_text(encoding="utf-8"), f)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    keys, where, via_secretive = read_agent()
    out = report(keys, read_pins(), via_secretive)
    out["source"] = where
    if a.json:
        print(json.dumps(out, indent=2))
        return 0
    print(f"SIGNING KEYS  agent {out['agent']}  ({where})")
    for k in out["keys"] or []:
        pin = f"pinned: {k['pinned']}" if k["pinned"] else "not pinned"
        print(f"  {k['fingerprint']}  {k['type']:<22} {k['origin']:<15} {k['comment'][:40]:<40} {pin}")
    if out["keys"] == []:
        print("  (the agent holds no key)")
    for p in out["pinned"]:
        here = {True: "held here", False: "not held here", None: "UNKNOWN here"}[p["here"]]
        print(f"  pin {p['principals']} [{p['namespaces']}] {p['fingerprint']}  {here}  ({p['file']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

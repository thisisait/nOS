#!/usr/bin/env python3
"""Turn backrest's local auth ON in a daemon-owned config.json (seed-once file).

Password on stdin. Re-hashing every run would churn (bcrypt salts randomly), so
this is a no-op while the stored hash verifies; a hash of another password (the v1 one
after the v2 scheme, 2026-12-06) is rewritten. protojson OMITS `disabled: false`, so a
MISSING key means auth is on — reading it as "off" would re-hash forever.
"""
import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile


def _htpasswd() -> str:
    exe = shutil.which("htpasswd") or shutil.which("htpasswd", path="/usr/sbin:/usr/bin")
    if not exe:
        sys.exit("htpasswd not found (macOS: /usr/sbin; Linux: apt install apache2-utils)")
    return exe


def htpasswd_bcrypt(password: str) -> str:
    out = subprocess.run([_htpasswd(), "-niBC", "10", "admin"], input=password + "\n",
                         capture_output=True, text=True, check=True).stdout
    return out.strip().split(":", 1)[1]


def verifies(stored_b64: str, password: str) -> bool:
    try:
        hashed = base64.b64decode(stored_b64 or "").decode()
    except ValueError:
        return False
    with tempfile.NamedTemporaryFile("w", suffix=".htpasswd") as fh:  # 0600, removed on close
        fh.write(f"admin:{hashed}\n")
        fh.flush()
        return subprocess.run([_htpasswd(), "-vi", fh.name, "admin"], input=password + "\n",
                              capture_output=True, text=True).returncode == 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--user", default="admin")
    # Repos/plans the role would seed on a fresh install. The live file is
    # daemon-owned, so a seed-once template never reaches an existing daemon;
    # this adds each repo/plan whose id is ABSENT and touches nothing else.
    ap.add_argument("--seed", help="rendered config.json.j2 to merge absent repos/plans from")
    # A plan nOS stopped declaring: removed from the live config (its snapshots stay; forgetting is the operator's).
    ap.add_argument("--retire-plan", action="append", default=[])
    args = ap.parse_args()

    password = sys.stdin.read().strip()
    if not password:
        sys.exit("empty password on stdin")

    with open(args.config) as fh:
        cfg = json.load(fh)
    seeded = 0
    if args.seed:
        with open(args.seed) as fh:
            seed = json.load(fh)
        for key in ("repos", "plans"):
            have = {x.get("id") for x in cfg.get(key) or []}
            fresh = [x for x in seed.get(key) or [] if x.get("id") not in have]
            if fresh:
                cfg[key] = (cfg.get(key) or []) + fresh
                seeded += len(fresh)
        # The keys nOS declares follow the seed on an existing daemon too: prune on a fixed clock
        # (maxFrequencyDays restarted with every daemon start and never fired — 159 GiB, 11-04)
        # and the retention numbers the operator set. Everything else stays the daemon's.
        for key, owned in (("repos", ("prunePolicy", "checkPolicy")), ("plans", ("retention",))):
            want = {x.get("id"): x for x in seed.get(key) or []}
            for x in cfg.get(key) or []:
                for k in owned:
                    if x.get("id") in want and k in want[x["id"]] and x.get(k) != want[x["id"]][k]:
                        x[k] = want[x["id"]][k]
                        seeded += 1
    kept = [p for p in cfg.get("plans") or [] if p.get("id") not in args.retire_plan]
    if len(kept) != len(cfg.get("plans") or []):
        seeded += len(cfg["plans"]) - len(kept)
        cfg["plans"] = kept
    auth = cfg.get("auth") or {}
    users = auth.get("users") or []
    user = next((u for u in users if u.get("name") == args.user), None)
    current = not auth.get("disabled", False) and user is not None and verifies(user.get("passwordBcrypt"), password)
    if not seeded and current:
        print("UNCHANGED")
        return

    if not current:
        users = [u for u in users if u.get("name") != args.user]
        users.append({"name": args.user,
                      "passwordBcrypt": base64.b64encode(htpasswd_bcrypt(password).encode()).decode()})
        cfg["auth"] = {**auth, "disabled": False, "users": users}
    tmp = args.config + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(cfg, fh, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, args.config)
    print("CHANGED")
    print(f"seeded={seeded}", file=sys.stderr)


if __name__ == "__main__":
    main()

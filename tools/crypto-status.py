#!/usr/bin/env python3
"""What cryptography the estate actually negotiates, and where it is classical or obsolete.

WHY. The ONCD/NSA/CISA statement of 2026-12-02 asks for an inventory first and "Do not leave
non-PQC defaults in place" (row pqc-readiness; report ~/.cache/nos-roadmap-loop/research/reports/).
A config file says what was asked for; only a handshake says what a client gets. Every routed
hostname comes from the same resolver nos-smoke probes (manifest services + installed apps), and
every port a container publishes beyond loopback is probed too, so a NEW app is judged on its
first converge without anyone adding it here.

Verdicts, worst first:
  CLEARTEXT  a port published beyond loopback that speaks no TLS (anyone on the LAN reads it)
  CLASSICAL  a key exchange a recorded session could be broken by later (harvest now, decrypt later)
  STALE      acme.sh renewed a certificate the edge does not serve yet (an expiring one is served)
  WEAK       works, but below the advisory's interim floor: RSA < 3072 / EC < 384 certificates,
             TLS 1.2 still accepted beside 1.3
  OK         hybrid ML-KEM key exchange (X25519MLKEM768, SecP256r1MLKEM768, SecP384r1MLKEM1024)
  UNKNOWN    unreachable, or no OpenSSL >= 3.5 to ask with (macOS /usr/bin/openssl is LibreSSL
             3.3.6 and cannot see ML-KEM) — never green

It reads: TLS handshakes to the estate's own names and ports, `ssh -G` (no connection),
`tailscale version`, `docker ps`, the deployed thalamus binary, Authentik's public JWKS,
~/.acme.sh/*/fullchain.cer (public certificates). Exit 0 always.

    tools/crypto-status.py            # summary + every non-OK line
    tools/crypto-status.py --json
    NOS_OPENSSL=/path/to/openssl      # the probe binary (>= 3.5), else Homebrew openssl@3
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[1]
ORDER = ["CLEARTEXT", "CLASSICAL", "STALE", "WEAK", "UNKNOWN", "OK"]
PQ_GROUP = re.compile(r"MLKEM", re.I)
STARTTLS = {25: "smtp", 587: "smtp", 143: "imap", 110: "pop3"}
CURVE_BITS = {"prime256v1": 256, "secp384r1": 384, "secp521r1": 521}
TAILSCALE_PQ = (1, 106)        # ML-KEM-768 in the WireGuard handshake, both peers (changelog 2026-12-02)


def _run(argv: list[str], timeout: int = 10, stdin: str = "") -> str:
    try:
        r = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout)
        return r.stdout + r.stderr
    except (OSError, subprocess.TimeoutExpired):
        return ""


def find_openssl() -> tuple[str | None, str]:
    cands = [os.environ.get("NOS_OPENSSL"), "/opt/homebrew/opt/openssl@3/bin/openssl",
             "/usr/local/opt/openssl@3/bin/openssl", shutil.which("openssl")]
    seen = []
    for c in filter(None, cands):
        v = _run([c, "version"], timeout=5).strip()
        seen.append(f"{c}: {v or 'no answer'}")
        m = re.match(r"OpenSSL (\d+)\.(\d+)", v)
        if m and (int(m[1]), int(m[2])) >= (3, 5):
            return c, v
    return None, "; ".join(seen) or "no openssl found"


def handshake(openssl: str, host: str, port: int, sni: str | None, extra: list[str] = ()) -> dict:
    argv = [openssl, "s_client", "-connect", f"{host}:{port}", *extra]
    if sni:
        argv += ["-servername", sni]
    out = _run(argv, timeout=8)
    proto = re.search(r"^Protocol: (\S+)", out, re.M)
    cipher = re.search(r"Cipher is (\S+)", out)
    group = re.search(r"Negotiated TLS1\.3 group: (\S+)", out)
    # OpenSSL 3.5 prints RSA as "RSA, 4096 (bit)" but EC as "EC, (secp384r1)" (2026-12-05: EC went unjudged).
    key = re.search(r"a:PKEY: (\w+), (?:(\d+) \(bit\)|\((\w+)\))", out)
    bits = key and (key[2] or str(CURVE_BITS.get(key[3], 0)))
    end = re.search(r"v:NotBefore: .*?; NotAfter: (.+? GMT)", out)
    return {"tls": bool(cipher and cipher[1] != "(NONE)"), "protocol": proto[1] if proto else None,
            "group": group[1] if group else None, "cert": f"{key[1]} {bits}" if key else None,
            "not_after": end[1] if end else None, "_raw": "" if out else "no answer"}


def judge_tls(main: dict, tls12: dict | None) -> tuple[str, list[str]]:
    if not main["tls"]:
        return "UNKNOWN", ["no TLS handshake"]
    why, verdict = [], "OK"
    if main["group"] and not PQ_GROUP.search(main["group"]):
        verdict, why = "CLASSICAL", [f"key exchange {main['group']}"]
    elif not main["group"]:
        verdict, why = "CLASSICAL", [f"{main['protocol']}: no TLS 1.3 group (classical ECDHE at best)"]
    if main["cert"]:
        kind, bits = main["cert"].split()
        if (kind == "RSA" and int(bits) < 3072) or (kind in ("EC", "ECDSA") and int(bits) < 384):
            why.append(f"certificate {kind} {bits} (interim floor RSA-3072 / P-384)")
            verdict = verdict if verdict != "OK" else "WEAK"
    if tls12 and tls12["tls"]:
        why.append("TLS 1.2 accepted")
        verdict = verdict if verdict != "OK" else "WEAK"
    return verdict, why


def edge_hosts() -> tuple[list[str], str | None]:
    try:
        spec = importlib.util.spec_from_file_location("nos_smoke", REPO / "tools/nos-smoke.py")
        smoke = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(smoke)
        vars_ = smoke.load_vars()
        manifest = smoke.load_yaml(REPO / "state" / "manifest.yml")
        probes = smoke.derive_from_manifest(manifest, vars_, {}) + smoke.derive_from_apps(vars_)
    except Exception as exc:                                    # noqa: BLE001 — a reader reports, never raises
        return [], f"hostnames unresolved ({exc.__class__.__name__}: {exc})"
    hosts = {urlparse(p["url"]).hostname for p in probes if p["url"].startswith("https://")}
    return sorted(h for h in hosts if h), None


def published_ports() -> tuple[list[dict], str | None]:
    """Ports a container publishes beyond loopback (0.0.0.0 / [::] / a LAN address)."""
    if not shutil.which("docker"):
        return [], "docker not on PATH"
    out = _run(["docker", "ps", "--format", "{{.Names}}\t{{.Ports}}"], timeout=30)
    if not out:
        return [], "docker ps gave nothing"
    seen, ports = set(), []
    for line in out.splitlines():
        name, _, spec = line.partition("\t")
        for m in re.finditer(r"(\[::\]|[\d.]+):(\d+)->\d+/tcp", spec):
            addr, port = m[1], int(m[2])
            if addr.startswith("127.") or (name, port) in seen:
                continue
            seen.add((name, port))
            ports.append({"container": name, "port": port, "bind": addr})
    return ports, None


def probe_port(openssl: str | None, p: dict) -> dict:
    if "traefik" in p["container"] and p["port"] in (80, 443):
        return {**p, "verdict": "OK", "why": ["the edge (judged per hostname above)"]}
    if not openssl:
        return {**p, "verdict": "UNKNOWN", "why": ["no OpenSSL >= 3.5 to probe with"]}
    extra = ["-starttls", STARTTLS[p["port"]]] if p["port"] in STARTTLS else []
    hs = handshake(openssl, "127.0.0.1", p["port"], None, extra)
    if not hs["tls"]:
        return {**p, "verdict": "CLEARTEXT", "why": [f"published on {p['bind']} and speaks no TLS"]}
    v, why = judge_tls(hs, handshake(openssl, "127.0.0.1", p["port"], None, extra + ["-tls1_2"]))
    return {**p, **{k: hs[k] for k in ("group", "cert", "protocol")}, "verdict": v, "why": why}


def host_checks() -> list[dict]:
    out = []
    kex = re.search(r"^kexalgorithms (\S+)", _run(["ssh", "-G", "github.com"], timeout=5), re.M)
    if not kex:
        out.append({"subject": "ssh client", "verdict": "UNKNOWN", "why": ["ssh -G gave no kexalgorithms"]})
    else:
        first = kex[1].split(",")[0]
        pq = first.startswith(("mlkem", "sntrup"))
        out.append({"subject": "ssh client", "verdict": "OK" if pq else "CLASSICAL",
                    "why": [f"first key exchange offered: {first}"]
                    + ([] if pq else ["a server that offers ML-KEM still gets this (macOS /etc/ssh/crypto.conf)"])})
    ts = os.environ.get("NOS_TAILSCALE_BIN") or shutil.which("tailscale") or next(   # as tools/tailscale-status.py
        (p for p in ("/Applications/Tailscale.app/Contents/MacOS/Tailscale",) if Path(p).exists()), None)
    if ts:
        m = re.match(r"(\d+)\.(\d+)", _run([ts, "version"], timeout=5).strip())
        if not m:
            out.append({"subject": "tailscale", "verdict": "UNKNOWN", "why": ["tailscale version gave nothing"]})
        else:
            ok = (int(m[1]), int(m[2])) >= TAILSCALE_PQ
            out.append({"subject": "tailscale", "verdict": "OK" if ok else "CLASSICAL",
                        "why": [f"{m[0]}: " + ("ML-KEM in the handshake when the peer is >= 1.106" if ok
                                                 else "WireGuard handshake without ML-KEM (needs >= 1.106)")]})
    # What runs: the organ's binary (pazny.thalamus, thalamus_home/bin/nos-thalamus). aws-lc leaves aws_lc_
    # names even in a release build; ring alone does not (2026-12-04: the 11-28 binary 0, a fresh build 9).
    binary = Path(os.environ.get("NOS_THALAMUS_BIN") or Path.home() / "thalamus/bin/nos-thalamus")
    try:
        aws = b"aws_lc_" in binary.read_bytes()
        out.append({"subject": "thalamus outbound TLS", "verdict": "OK" if aws else "CLASSICAL",
                    "why": [f"{binary}: " + ("rustls on aws-lc-rs (offers hybrid ML-KEM)" if aws
                                            else "rustls on ring only: no hybrid ML-KEM; nos --tags thalamus,medulla")]})
    except OSError:
        out.append({"subject": "thalamus outbound TLS", "verdict": "UNKNOWN",
                    "why": [f"{binary} unreadable (thalamus not installed here, or NOS_THALAMUS_BIN)"]})
    return out


def oidc_signing() -> dict:
    """The key Authentik signs OIDC tokens with, from the JWKS Bone verifies against (public)."""
    subj = "OIDC signing key"
    try:
        sys.path.insert(0, str(REPO / "tools"))
        import nos_identity as ni
        dom = ni.resolved(["authentik_domain"])["authentik_domain"]
        url = f"https://{dom}/application/o/nos-state-manager/jwks/"   # as roles/pazny.bone bone_jwks_url
        import urllib.request
        keys = json.loads(urllib.request.urlopen(url, timeout=8).read()).get("keys") or []
        seen, weak, unknown = [], False, False
        for k in keys:
            if k.get("kty") == "RSA":
                bits = (len(k.get("n", "")) * 6) // 8 * 8      # base64url digits -> bits, whole bytes
                seen.append(f"RSA {bits} ({k.get('alg', '?')})")
                weak |= bits < 3072
            elif k.get("kty") == "EC":
                seen.append(f"EC {k.get('crv')} ({k.get('alg', '?')})")
                weak |= k.get("crv") not in ("P-384", "P-521")
            else:                                               # a key this reader cannot judge
                seen.append(f"{k.get('kty')} {k.get('alg', '?')}")
                unknown = True
    except Exception as exc:                                    # noqa: BLE001 — a reader reports, never raises
        return {"subject": subj, "verdict": "UNKNOWN",
                "why": [f"JWKS unread ({exc.__class__.__name__}: {exc}); an mkcert estate's CA is not trusted here"]}
    if not keys:
        return {"subject": subj, "verdict": "UNKNOWN", "why": [f"{url}: no keys"]}
    verdict = "UNKNOWN" if unknown else "WEAK" if weak else "OK"
    return {"subject": subj, "verdict": verdict,
            "why": [", ".join(seen) + {"UNKNOWN": "; a key type this reader does not judge",
                                       "WEAK": "; interim floor RSA-3072 / P-384",
                                       "OK": "; ML-DSA waits for Authentik >= 2026.11 and Bone off PyJWT"}[verdict]]}


def _gmt(x: str) -> datetime:
    return datetime.strptime(" ".join(x.split()), "%b %d %H:%M:%S %Y GMT")


def cert_renewal(edge: list[dict]) -> dict | None:
    """acme.sh renewed a certificate the edge does not serve yet (row acme-renewal-never-reaches-traefik).
    Only lineages installed for the edge count (their <domain>.conf names Le_RealFullChainPath); a legacy or
    removed lineage does not. OK when some hostname serves the newest one; STALE only when EVERY served
    certificate is older (a CDN or default cert on one name is not the edge's); anything else is UNKNOWN."""
    home = Path(os.environ.get("NOS_ACME_HOME") or Path.home() / ".acme.sh")
    installed = []
    for d in home.glob("*"):
        conf = d / f"{d.name.removesuffix('_ecc')}.conf"
        try:
            if (d / "fullchain.cer").exists() and "Le_RealFullChainPath=" in conf.read_text(errors="replace"):
                installed.append(d / "fullchain.cer")
        except OSError:
            continue
    if not installed:
        return None
    try:
        served = {_gmt(x["not_after"]) for x in edge if x.get("not_after")}
        ends = [_gmt(m[1]) for c in installed
                if (m := re.search(r"notAfter=(.+GMT)", _run(["openssl", "x509", "-enddate", "-noout", "-in", str(c)])))]
    except ValueError as exc:
        return {"subject": "edge certificate renewal", "verdict": "UNKNOWN", "why": [f"unparsed date: {exc}"]}
    if not served or not ends:
        return {"subject": "edge certificate renewal", "verdict": "UNKNOWN",
                "why": ["no served certificate" if not served else "acme.sh certificate unreadable"]}
    newest = max(ends)
    if newest in served:
        return {"subject": "edge certificate renewal", "verdict": "OK", "why": [f"served until {newest:%Y-%m-%d}"]}
    if max(served) < newest:
        return {"subject": "edge certificate renewal", "verdict": "STALE",
                "why": [f"served until {max(served):%Y-%m-%d}, acme.sh renewed to {newest:%Y-%m-%d}: nos --tags acme"]}
    return {"subject": "edge certificate renewal", "verdict": "UNKNOWN",
            "why": [f"no hostname serves acme.sh's {newest:%Y-%m-%d} certificate, and one serves a later one"]}


def collect() -> dict:
    openssl, version = find_openssl()
    report: dict = {"sources_missing": [], "openssl": version}
    if not openssl:
        report["sources_missing"].append(f"no OpenSSL >= 3.5 ({version}): every TLS verdict is UNKNOWN")
    hosts, err = edge_hosts()
    if err:
        report["sources_missing"].append(err)

    def edge(h: str) -> dict:
        if not openssl:
            return {"host": h, "verdict": "UNKNOWN", "why": ["no OpenSSL >= 3.5"]}
        main = handshake(openssl, h, 443, h)
        if not main["tls"]:
            return {"host": h, "verdict": "UNKNOWN", "why": ["unreachable or no TLS on :443"]}
        v, why = judge_tls(main, handshake(openssl, h, 443, h, ["-tls1_2"]))
        return {"host": h, "group": main["group"], "cert": main["cert"], "not_after": main["not_after"], "verdict": v, "why": why}

    ports, perr = published_ports()
    if perr:
        report["sources_missing"].append(perr)
    with ThreadPoolExecutor(max_workers=16) as pool:
        report["edge"] = list(pool.map(edge, hosts))
        report["ports"] = list(pool.map(lambda p: probe_port(openssl, p), ports))
    report["host"] = host_checks() + [oidc_signing()] + [r for r in [cert_renewal(report["edge"])] if r]
    every = report["edge"] + report["ports"] + report["host"]
    report["counts"] = {v: sum(1 for r in every if r["verdict"] == v) for v in ORDER}
    return report


def summary(r: dict) -> list[str]:
    """One red phrase per CLEARTEXT / CLASSICAL / STALE subject — red-status joins them. WEAK is not red:
    the interim certificate floor waits on the operator and on Let's Encrypt (no PQ certs before 2027)."""
    out = []
    for x in r["edge"] + r["ports"] + r["host"]:
        if x["verdict"] in ("CLEARTEXT", "CLASSICAL", "STALE"):
            who = x.get("host") or x.get("subject") or f"{x['container']}:{x['port']}"
            out.append(f"{x['verdict'].lower()}: {who} — {x['why'][0]} (tools/crypto-status.py)")
    return out


def render(r: dict) -> None:
    for m in r["sources_missing"]:
        print(f"crypto: UNKNOWN — {m}")
    print(f"probe: {r['openssl']}")
    e = r["edge"]
    groups = sorted({x.get("group") or "-" for x in e if x.get("group")})
    certs = sorted({x.get("cert") for x in e if x.get("cert")})
    print(f"EDGE   {len(e)} hostnames · " + " · ".join(f"{sum(1 for x in e if x['verdict'] == v)} {v}"
                                                  for v in ORDER if any(x['verdict'] == v for x in e)))
    print(f"       groups: {', '.join(groups) or '-'} · certificates: {', '.join(certs) or '-'}")
    for x in sorted(e, key=lambda x: ORDER.index(x["verdict"])):
        if x["verdict"] not in ("OK",) and not (x["verdict"] == "WEAK" and len(certs) == 1 and len(x["why"]) == 1):
            print(f"  {x['verdict']:9} {x['host']}: {'; '.join(x['why'])}")
    if any(x["verdict"] == "WEAK" for x in e) and len(certs) == 1:
        print(f"  WEAK      every hostname: {next(w for x in e for w in x['why'] if w.startswith('certificate'))}")
    print(f"PORTS  {len(r['ports'])} published beyond loopback")
    for x in sorted(r["ports"], key=lambda x: ORDER.index(x["verdict"])):
        print(f"  {x['verdict']:9} {x['container']}:{x['port']} ({x['bind']}): {'; '.join(x['why'])}")
    print("HOST")
    for x in r["host"]:
        print(f"  {x['verdict']:9} {x['subject']}: {'; '.join(x['why'])}")
    print("TOTAL  " + " · ".join(f"{n} {v}" for v, n in r["counts"].items() if n))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    r = collect()
    if args.json:
        json.dump(r, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    else:
        render(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())

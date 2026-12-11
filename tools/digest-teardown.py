#!/usr/bin/env python3
"""digest-teardown — the inverse of seed-bundle.yml.

Delete a bundle's rows LEAF-FIRST (reverse dependency order, nos_digest.teardown_plan),
RETAINING any row another firm still references (the referrers probe = the
onDelete:restrict-safe check). One mechanism for two jobs the operator named:
a fast from-blank reset to tune the digest pipeline, and an agency removing a
client firm's data. Symmetric with the seeder: seed-bundle.yml grows a bundle in
dependency order, this tears the same bundle down in reverse.

DRY RUN BY DEFAULT (destructive-op doctrine — a delete is asked for in so many
words). --confirm deletes; each delete is still gated by the referrers probe, so
a shared party row survives even under --confirm.

  tools/digest-teardown.py state/fixtures/kolben-it.seed.yml            # plan + delete-safety, no writes
  tools/digest-teardown.py state/fixtures/kolben-it.seed.yml --confirm  # delete the unreferenced rows
  tools/digest-teardown.py --erase-party party-ico-00000112             # GDPR: a party's whole rowRef footprint
  tools/digest-teardown.py --erase-party party-ico-00000112 --confirm   # erase it (party row retained, referrers-gated)
                                                                        # + its PostGIS projection (geo.party_site)
  tools/digest-teardown.py --tables invoice,invoice-line,journal-entry,posting   # from-blank: the money rows, whatever wrote them
  tools/digest-teardown.py --merge-party LOSER WINNER           # a forked party: cells to repoint, no writes
  tools/digest-teardown.py --merge-party LOSER WINNER --confirm # repoint, delete the loser once unreferenced, audit

The third mode exists because a seed file can only tear down what a seed file
WROTE: half the live ledger is importer output and derive-postings entries that
no fixture lists, and those are exactly the rows a pipeline test must reset
between runs. Name the tables in DEPENDENCY order; the plan reverses it.

Exit 0 done/dry · 1 a delete failed · 2 KEAP unreadable.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

import yaml

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "files" / "anatomy" / "module_utils"))
from keap_api import TruncatedTable, human_headers, proxy_header  # noqa: E402
import digest_absorb  # noqa: E402
import nos_digest  # noqa: E402

API = "http://127.0.0.1:8091/api/tables"
AGENT = "http://127.0.0.1:8091/agent/v1/tables"


def _ro_token() -> str:
    tok = os.environ.get("KEAP_AGENT_TOKEN_RO", "").strip()
    if tok:
        return tok
    return subprocess.run(["docker", "exec", "iiab-keap-1", "printenv", "KEAP_AGENT_TOKEN_RO"],
                          capture_output=True, text=True).stdout.strip()


def _json(url: str, headers: dict, method: str = "GET"):
    req = urllib.request.Request(url, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read()
        return json.loads(body) if body else {}


def _row_exists(table: str, row: str, ro_hdr: dict) -> bool:
    """The reliable absent-check: the ROW endpoint 404s for a missing row. The
    referrers endpoint does NOT — it returns 200 [] for a deleted row, so it
    cannot tell 'absent' from 'present, unreferenced' (measured 2026-09-10)."""
    try:
        _json(f"{AGENT}/{table}/rows/{row}", ro_hdr)
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def _referrers(table: str, row: str, ro_hdr: dict):
    """The list of {fromTable, fromRow, columnKey} rows that point AT this one
    (the onDelete:restrict back-references). Only called for a row known present."""
    d = _json(f"{AGENT}/{table}/rows/{row}/referrers", ro_hdr)
    return (d.get("data") or {}).get("referrers") or []


def _table_rows(table: str, ro_hdr: dict) -> list:
    """Every row of a table (for the erasure rowRef-closure walk), cursor-walked.
    A 404 or a truncated read raises TruncatedTable: the closure is UNKNOWN."""
    return digest_absorb.read_rows(table, ro_hdr)


def _closure_reader(ro_hdr: dict):
    """The rowRef-closure reader: KEAP's table list asked once; a closure table not in
    it is not installed here and holds no rows (logged); a listed one reads strictly."""
    listed, told = None, set()

    def read(table: str) -> list:
        nonlocal listed
        if listed is None:
            listed = digest_absorb.listed_tables(ro_hdr)
        if table in listed:
            return _table_rows(table, ro_hdr)
        if table not in told:
            told.add(table)
            print(f"  · {table}: not installed here — no rows", file=sys.stderr)
        return []
    return read


def _merge(loser: str, winner: str, H: dict, ro_hdr: dict, confirm: bool) -> int:
    """--merge-party: nos_digest.merge_party wired to KEAP (row upsert by slug, the
    referrers probe as the delete gate) and to a Bone audit event."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("invoice_verify", REPO / "tools" / "invoice-verify.py")
    iv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(iv)
    rw_hdr = {"Authorization": f"Bearer {digest_absorb.rw_token()}", **proxy_header()} if confirm else {}

    def audit(entry: dict) -> None:
        secret = iv.hmac_secret()
        body = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "type": "table.upsert", "run_id": f"party-merge-{loser}",
                           "source": "digest-teardown", "actor_action_id": loser,
                           "result": entry}, separators=(",", ":"), sort_keys=True).encode()
        print(f"  audit {body.decode()}")
        if not secret:
            print("WARN: WING_EVENTS_HMAC_SECRET unset — merge has no Bone audit", file=sys.stderr)
            return
        try:
            urllib.request.urlopen(urllib.request.Request(
                iv.bone_events_url(), data=body, headers=iv.hmac_headers(secret, body),
                method="POST"), timeout=10)
        except (urllib.error.URLError, OSError) as exc:
            print(f"WARN: Bone audit missed ({exc})", file=sys.stderr)

    try:
        out = nos_digest.merge_party(
            loser, winner, _closure_reader(ro_hdr), REPO / "state" / "keap-tables",
            write_row=lambda t, r: digest_absorb._post_row(t, r, rw_hdr),
            delete_row=lambda t, s: _json(f"{API}/{t}/rows/{s}", H, method="DELETE"),
            referrers=lambda t, s: _referrers(t, s, ro_hdr), audit=audit, confirm=confirm)
    except TruncatedTable as exc:
        print(f"UNKNOWN: {exc} — not merging over rows unseen", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"REFUSING: {exc}", file=sys.stderr)
        return 1
    except urllib.error.HTTPError as exc:
        print(f"FAILED: {exc.code} {exc.read().decode()[:160]}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError) as exc:
        print(f"REFUSING: KEAP unreadable ({exc})", file=sys.stderr)
        return 2
    tag = "  (DRY RUN)" if out["dry"] else ""
    print(f"merge {loser} -> {winner}: {len(out['cells'])} cell(s){tag}")
    for c in out["cells"]:
        print(f"  {'[dry] would repoint' if out['dry'] else 'repointed'} {c['table']}/{c['slug']}.{c['column']}")
    if not out["loser_present"]:
        print(f"  · party/{loser}: already absent")
    elif out["dry"]:
        print(f"  [dry] would delete party/{loser} once unreferenced")
    elif out["refused"]:
        print(f"  RETAIN party/{loser}: {out['refused']}")
    elif out["deleted"]:
        print(f"  deleted party/{loser}")
    if out["repointed"]:
        print("  · geo.party_site catches up at the nightly projection (geo-project-sites.py)")
    return 1 if out["refused"] else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle", nargs="?", help="path to a state/fixtures/<name>.seed.yml (or any bundle)")
    ap.add_argument("--erase-party", metavar="SLUG",
                    help="erase everything importers wrote about a party (rowRef-DOWN closure); "
                         "the party row itself is retained (referrers-gated)")
    ap.add_argument("--tables", metavar="T1,T2",
                    help="every LIVE row of these tables, named in DEPENDENCY order "
                         "(the plan reverses it): the from-blank reset for rows no seed "
                         "file lists — importer output, derived ledger")
    ap.add_argument("--merge-party", nargs=2, metavar=("LOSER", "WINNER"),
                    help="fold a duplicate party into its winner: repoint every rowRef cell, "
                         "then delete the loser once nothing references it")
    ap.add_argument("--confirm", action="store_true", help="delete (default is dry-run)")
    args = ap.parse_args()
    modes = [bool(args.bundle), bool(args.erase_party), bool(args.tables), bool(args.merge_party)]
    if sum(modes) != 1:
        ap.error("give exactly one of: a bundle path, --erase-party SLUG, --tables T1,T2, "
                 "or --merge-party LOSER WINNER")

    H = human_headers()
    ro_hdr = {"Authorization": f"Bearer {_ro_token()}", **proxy_header()}

    if args.merge_party:
        return _merge(*args.merge_party, H, ro_hdr, args.confirm)

    if args.erase_party:
        try:
            seed = nos_digest.erasure_plan(
                args.erase_party, _closure_reader(ro_hdr), REPO / "state" / "keap-tables")
        except (urllib.error.URLError, OSError) as exc:
            print(f"REFUSING: KEAP unreadable ({exc}) — cannot build the erasure closure", file=sys.stderr)
            return 2
        except TruncatedTable as exc:
            print(f"UNKNOWN: {exc} — the closure would miss rows; nothing erased", file=sys.stderr)
            return 2
        source = f"erasure of {args.erase_party}"
    elif args.tables:
        tables = [t.strip() for t in args.tables.split(",") if t.strip()]
        try:
            seed = {t: [{"slug": r["slug"]} for r in _table_rows(t, ro_hdr) if r.get("slug")]
                    for t in tables}
        except (urllib.error.URLError, OSError) as exc:
            print(f"REFUSING: KEAP unreadable ({exc}) — cannot list the tables", file=sys.stderr)
            return 2
        except TruncatedTable as exc:
            print(f"UNKNOWN: {exc} — the table list is partial; nothing deleted", file=sys.stderr)
            return 2
        source = f"live rows of {', '.join(tables)}"
    else:
        path = pathlib.Path(args.bundle)
        if not path.is_absolute():
            path = REPO / path
        seed = yaml.safe_load(path.read_text(encoding="utf-8"))
        source = path.name

    plan = nos_digest.teardown_plan(seed)
    print(f"teardown plan: {len(plan)} row(s), leaf-first, from {source}"
          f"{'  (DRY RUN)' if not args.confirm else ''}")
    deleted = retained = missing = failed = 0
    # Rows we've decided to remove. A referrer that is itself scheduled for
    # removal does NOT retain its target — this simulates the leaf-first cascade
    # so the dry run matches what --confirm actually does (and a referrer from a
    # SURVIVING row, i.e. another firm, correctly retains it).
    planned: set[tuple[str, str]] = set()

    for table, row in plan:
        try:
            if not _row_exists(table, row, ro_hdr):
                print(f"  · {table}/{row}: already absent")
                missing += 1
                continue
            refs = _referrers(table, row, ro_hdr)
        except (urllib.error.URLError, OSError) as exc:
            print(f"REFUSING: KEAP probe unreadable ({exc}) — not deleting blind", file=sys.stderr)
            return 2
        survivors = nos_digest.retained_by_survivors(refs, planned)
        if survivors:
            who = survivors[0]
            print(f"  RETAIN {table}/{row}: referenced by {len(survivors)} surviving row(s) "
                  f"(e.g. {who.get('fromTable')}/{who.get('fromRow')}) — shared, not this firm's alone")
            retained += 1
            continue
        planned.add((table, row))
        if not args.confirm:
            print(f"  [dry] would delete {table}/{row}")
            continue
        try:
            _json(f"{API}/{table}/rows/{row}", H, method="DELETE")
            print(f"  deleted {table}/{row}")
            deleted += 1
        except urllib.error.HTTPError as e:
            print(f"  FAILED  {table}/{row}: {e.code} {e.read().decode()[:120]}", file=sys.stderr)
            failed += 1
            planned.discard((table, row))

    # The PostGIS projection (geo.party_site) is outside KEAP's rowRef graph, so
    # the closure above cannot reach it; erase it here, not at the next nightly run.
    if args.erase_party:
        if not args.confirm:
            print(f"  [dry] would erase geo.party_site rows of {args.erase_party} (PostGIS projection)")
        elif subprocess.run([sys.executable, str(REPO / "tools/geo-project-sites.py"),
                             "--erase-party", args.erase_party]).returncode:
            print(f"  FAILED  geo.party_site for {args.erase_party}", file=sys.stderr)
            failed += 1

    verb = "deleted" if args.confirm else "would delete"
    ndel = deleted if args.confirm else len(planned)
    print(f"\n{verb} {ndel} · retained {retained} · absent {missing}"
          + (f" · FAILED {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

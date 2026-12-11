#!/usr/bin/env python3
"""invoice-vision-intake — the Pulse-job body behind files/anatomy/plugins/
invoice-vision-base/plugin.yml.

Pulse cannot glob a directory or pass space-bearing paths as args, so the batch
loop lives here (one tools/*.py, which auto-passes the command allowlist). On a
cadence it sweeps the invoice intake dir:

  <intake>/incoming/*.{pdf,jpg,jpeg,png}
     -> tools/invoice-vision-pipeline.py <img> --out <intake>/extracts/<stem>.extract.json
     -> for every HELD sidecar (verified:false or any field < CONFIDENCE_FLOOR),
        UPSERT a `pending-invoice-verify` row so the consultant has a real queue.

This closes the "reader with no writer" gap (adversarial review #2 / dtt
verify-writeback-needs-writer): VisionImporter.parse() READS pending-invoice-verify
but nothing WROTE it, so a below-floor sidecar existed only as an inert file. Now
the sweep populates the queue. Booking stays a later, deliberate step: an operator
approves rows via tools/invoice-verify.py (resolution=approved, HMAC-audited),
and a `digest-import-vision --absorb` run honors it (the table's own batch
semantics — approval posts nothing by itself). That absorb run is itself
manual/unscheduled today — this job fills the queue; it does NOT book.

Idempotent: an image whose sidecar already exists is not re-extracted; a queue row
whose slug already exists is not re-posted. Read-only w.r.t. the invoice/party
tables — it only ever writes pending-invoice-verify.

Exit: 0 swept, nothing held, or the data root exists but has no incoming/
dirs yet · 10 swept, N invoices need operator verify (a finding,
declared in the plugin's findings_exit_codes) · 2 could not run (data
root missing, or every extraction failed — e.g. qwen2.5vl:7b not pulled)
· 1 crashed (an uncaught exception), never a finding.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.error

REPO = pathlib.Path(__file__).resolve().parents[1]
#: Not 1 — an uncaught exception exits 1 and would read as "invoices held".
EXIT_FINDINGS = 10
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "files" / "anatomy" / "module_utils"))
import digest_absorb  # noqa: E402  (reuse the ONE KEAP write path)
import job_readiness  # noqa: E402
from keap_api import proxy_header  # noqa: E402
import nos_digest  # noqa: E402
import yaml  # noqa: E402

PIPELINE = REPO / "tools" / "invoice-vision-pipeline.py"
SCHEMA = REPO / "state" / "schema" / "isdoc-extract-sidecar.schema.yaml"
CONFIDENCE_FLOOR = float(yaml.safe_load(SCHEMA.read_text(encoding="utf-8"))["confidence_floor"])
TABLE = "pending-invoice-verify"
IMAGE_EXT = (".pdf", ".jpg", ".jpeg", ".png")


def is_held(sidecar: dict, floor: float = CONFIDENCE_FLOOR) -> bool:
    """The SAME gate VisionImporter.parse() applies: a sidecar is held for
    operator verify unless it is verified AND every field is at/above the floor.
    Pure → testable without a model or KEAP."""
    if sidecar.get("verified") is not True:
        return True
    for f in (sidecar.get("fields") or {}).values():
        if not isinstance(f, dict) or float(f.get("confidence", 0.0)) < floor:
            return True                    # a malformed field is held, never crashes (matches parse())
    return False


def _slug(name: str) -> str:
    return "piv-" + re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", name.lower())).strip("-")


def book_owner_of(sc_path: pathlib.Path, parties: set) -> str | None:
    """The client this sidecar's book belongs to: the accounting/<slug>/ leaf, only
    when that slug is a party row (book_owner is a restrict rowRef). Pure."""
    slug = nos_digest.infer_book_owner_slug(sc_path.parent)
    return slug if slug in parties else None


def verify_row(sidecar_name: str, sidecar: dict, source_path: str = "",
               book_owner: str | None = None) -> dict:
    """The pending-invoice-verify row for a held sidecar. sidecar_id is the STABLE
    JOIN KEY VisionImporter.parse() looks up by (the sidecar filename).
    source_path is the USER-ROOT-RELATIVE path of the parked original (Bone VFS
    coordinates) so the approve surface can show WHAT is being approved —
    a queue row without the evidence next to it is a rubber stamp (operator,
    2026-09-23). Pure."""
    row = {"slug": _slug(sidecar_name), "sidecar_id": sidecar_name,
           "fields": sidecar.get("fields") or {}, "resolution": "pending",
           "source_path": source_path}
    if book_owner:
        row["book_owner"] = book_owner     # septum: client_scope book_owner
    return row


def source_rel(sc_path: pathlib.Path) -> str:
    """User-root-relative path of the parked original for this sidecar:
    inbox/accounting/<client>/processed/<stem>.<ext>. Empty string when the
    original is not there (deleted by hand, or a pre-source_path sweep) — the
    UI then says so instead of showing a broken image. ponytail: the viewer's
    own tree is assumed (Model C, one consultant); a second manager viewing
    another user's queue row gets a 404 from the VFS, not a leak."""
    client_dir = sc_path.parent.parent
    stem = sc_path.name[: -len(".extract.json")]
    for p in sorted((client_dir / "processed").glob(f"{stem}.*")):
        if p.suffix.lower() in (".pdf", ".jpg", ".jpeg", ".png"):
            return str(pathlib.Path("inbox/accounting") / client_dir.name / "processed" / p.name)
    return ""


def park_incoming(img: pathlib.Path) -> pathlib.Path:
    """incoming/ is the work queue — a finished extract leaves the original in processed/."""
    dest_dir = img.parent.parent / "processed"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / img.name
    if dest.exists():
        dest = dest_dir / f"{img.stem}-dup{img.suffix}"
    return img.rename(dest)


def _extract_one(image: pathlib.Path, out: pathlib.Path) -> bool:
    if out.exists():
        return True                                    # idempotent — already extracted
    r = subprocess.run([sys.executable, str(PIPELINE), str(image), "--out", str(out)],
                       capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        print(f"  extract failed {image.name} (exit {r.returncode}): {r.stderr[-200:]}", file=sys.stderr)
        return False
    return True


def discover_intakes(root: pathlib.Path) -> list[pathlib.Path]:
    """Every per-client incoming/ under the runtime tenants tree
    (<root>/tenants/<t>/users/<uid>/inbox/accounting/<book_owner>/incoming) —
    the storage-subdir convention (nos_digest.infer_book_owner_slug). A Pulse
    job cannot glob, so the sweep discovers them here."""
    return sorted(p for p in root.glob("tenants/*/users/*/inbox/accounting/*/incoming") if p.is_dir())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--intake", default=None,
                    help="a single dir with incoming/ (images) + extracts/ (sidecars); "
                         "default walks every per-client incoming/ under the tenants tree")
    ap.add_argument("--root", default=None,
                    help="data root to walk for per-client incoming/ dirs "
                         "(default: NOS_DATA_ROOT, else config.yml nos_data_root, else ~/nos)")
    args = ap.parse_args(argv)

    if args.intake:
        d = pathlib.Path(args.intake)
        incomings = [d / "incoming" if (d / "incoming").is_dir() else d]
        walked = str(d)
        if not incomings:
            print(f"REFUSING: no intake incoming/ dirs under {walked}", file=sys.stderr)
            return 2
    else:
        root = pathlib.Path(args.root) if args.root else nos_digest.resolve_data_root(REPO)
        tenant = nos_digest.resolve_tenant_slug(REPO, root)
        users = root / "tenants" / tenant / "users" if tenant else None
        uids = sorted(p.name for p in users.iterdir() if p.is_dir()) if users and users.is_dir() else []
        if tenant and not uids:
            uids = ["akadmin"]
        elif "akadmin" in uids:
            uids = ["akadmin"]
        owners: list[str] = []
        try:
            owners = sorted({r.get("book_owner") for r in digest_absorb.read_rows("invoice")
                             if r.get("book_owner")})
        except Exception as exc:
            print(f"WARN: cannot list invoice book_owner ({exc}) — not creating inbox leaves",
                  file=sys.stderr)
        if tenant and uids and owners:
            nos_digest.ensure_accounting_inboxes(root, tenant, uids, owners)
        incomings = discover_intakes(root)
        walked = str(root)
        if not incomings:
            if root.is_dir():
                print(f"no intake incoming/ dirs under {root} — nothing to sweep", file=sys.stderr)
                return 0
            print(f"REFUSING: data root does not exist: {root}", file=sys.stderr)
            return 2

    imgs = [(inc, p) for inc in incomings for p in sorted(inc.glob("*")) if p.suffix.lower() in IMAGE_EXT]
    # No new images is NOT "nothing to do": existing extracts/ still need the
    # queue pass — a sidecar whose row was never queued (a killed run), or a
    # pre-source_path row awaiting backfill. The early return here was measured
    # skipping the backfill on the first empty-incoming sweep (2026-09-23).
    extract_dirs = {inc.parent / "extracts" for inc in incomings
                    if (inc.parent / "extracts").is_dir()}
    if not imgs and not extract_dirs:
        print(f"no intake images or extracts under {walked} — nothing to sweep", file=sys.stderr)
        return 0

    if imgs:  # only extraction needs the models; the queue pass below does not
        held = job_readiness.hold("invoice-vision:intake-sweep")
        if held:
            return held

    extracted = 0
    for inc, img in imgs:
        extracts = inc.parent / "extracts"
        extracts.mkdir(parents=True, exist_ok=True)
        extract_dirs.add(extracts)
        if _extract_one(img, extracts / f"{img.stem}.extract.json"):
            extracted += 1
            park_incoming(img)
    if imgs and extracted == 0:
        print("REFUSING: every extraction failed — is ollama_vision_model set, pulled and ollama armed?", file=sys.stderr)
        return 2

    # populate the operator-verify queue for held sidecars (idempotent upsert)
    hdr = {"Authorization": f"Bearer {digest_absorb.rw_token()}", **proxy_header()}
    try:
        digest_absorb.ensure_table(TABLE, hdr)
        present_rows = digest_absorb.read_rows(TABLE, hdr)
        present = {r.get("slug") for r in present_rows}
        parties = {r.get("slug") for r in digest_absorb.read_rows("party", hdr, missing_ok=True)}
    except urllib.error.HTTPError as exc:
        print(f"REFUSING: {TABLE} schema HTTP {exc.code}", file=sys.stderr)
        return 2
    except (urllib.error.URLError, OSError) as exc:
        print(f"REFUSING: KEAP unreadable ({exc})", file=sys.stderr)
        return 2

    held = queued = 0
    sidecars = sorted(sc for ed in extract_dirs for sc in ed.glob("*.extract.json"))
    for sc_path in sidecars:
        sidecar = json.loads(sc_path.read_text(encoding="utf-8"))
        if not is_held(sidecar):
            continue
        held += 1
        row = verify_row(sc_path.name, sidecar, source_rel(sc_path), book_owner_of(sc_path, parties))
        if row["slug"] in present:
            # Backfill: pre-source_path rows were approve-blind. POST is an
            # upsert by slug (the ARES pack overwrites its rows the same way),
            # and resolution is NOT resent — a live approved/rejected verdict
            # must never be reset by a re-sweep.
            live = next((r for r in present_rows if r.get("slug") == row["slug"]), {})
            fill = {k: row[k] for k in ("source_path", "book_owner") if row.get(k) and not live.get(k)}
            if fill:
                try:
                    digest_absorb._post_row(TABLE, {**live, "slug": row["slug"], **fill}, hdr)
                    print(f"  ~ {row['slug']}: backfilled {', '.join(fill)}")
                except urllib.error.HTTPError as e:
                    print(f"  FAILED backfill {row['slug']}: {e.code}", file=sys.stderr)
            else:
                print(f"  · {row['slug']}: already queued")
            continue
        try:
            digest_absorb._post_row(TABLE, row, hdr)
            print(f"  + queued {row['slug']} ({sc_path.name})")
            queued += 1
        except urllib.error.HTTPError as e:
            print(f"  FAILED queue {row['slug']}: {e.code} {e.read().decode()[:160]}", file=sys.stderr)
            return 2

    print(f"\nswept {len(imgs)} image(s), extracted {extracted}, held {held}, newly queued {queued}")
    return EXIT_FINDINGS if held else 0  # held == a finding (invoices await operator verify)


if __name__ == "__main__":
    raise SystemExit(main())

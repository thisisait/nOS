"""Anatomy gate — every seeded DataTable column declares WHAT IT MEANS (L1).

A column carries two machine facts today: `kind` (how the value is stored) and
`role` (how OLAP may aggregate it). Neither says what the column MEANS. `status`
appears in four of the five seeded tables as four unrelated strings; `owner`,
`slug` and `taxonomy_ref` appear in all five. Nothing ties them together, so no
consumer — face, Wing, an agent, a future Rust runtime — can ask "every column
meaning lifecycle status" across the estate. That is the "no common
denominator" problem, stated for one organ.

L1 closes it with a CLOSED vocabulary (`shared/contracts/field-concepts.ts` in
the KEAP repo, vendored here) plus a membership gate. This test is the nOS half:
the definitions in `state/keap-tables/` must declare a concept for every column,
from that vocabulary, at most once per table.

THE SECOND HALF MATTERS MORE, and is `test_keap_table_seeder_reconciles`:
before 2026-08-01 `data_tables.schema_json` had exactly one writer (the create
INSERT) and no UPDATE anywhere, and the seeder gated its create on a 404. So a
concept declared here would have landed in git, turned this very test green, and
never reached a converged install — a gate passing while delivering nothing.
Declaring meaning is only worth anything if the declaration can travel.

CI-safe: pure file parsing. No Docker, no live host, no KEAP checkout required
(the vocabulary is read from the vendored contract when present, else from the
concepts the definitions actually use, which still enforces internal
consistency).
"""
from __future__ import annotations

import pathlib
import re

import pytest
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
TABLE_DIR = REPO / "state" / "keap-tables"
# Vendored copy of the KEAP contract, when the cortex organ is vendored in.
VENDORED_VOCAB = REPO / "files" / "anatomy" / "cortex" / "shared" / "contracts" / "field-concepts.ts"

CONCEPT_ID = re.compile(r"^[a-z][a-z0-9]*(\.[a-z][a-z0-9_]*)+$")


def _definitions() -> list[tuple[str, dict]]:
    files = sorted(TABLE_DIR.glob("*.table.yml"))
    assert files, f"no table definitions under {TABLE_DIR} — path drift?"
    return [(f.stem.replace(".table", ""), yaml.safe_load(f.read_text())) for f in files]


def _vendored_concept_ids() -> set[str] | None:
    """Concept ids from the vendored KEAP contract, or None when not vendored."""
    if not VENDORED_VOCAB.is_file():
        return None
    ids = set(re.findall(r"\{\s*id:\s*'([^']+)'", VENDORED_VOCAB.read_text()))
    return ids or None


# Columns deliberately WITHOUT a concept, each with the reason — the same
# idiom as UNSEEDED below, and subject to the same pruning discipline
# (test_the_conceptless_excuse_is_not_stale). Added 2026-08-14 with the
# label-printer fixture (w-fixture), whose EN 16931 tables hold data the
# CLOSED vocabulary has no words for yet: postal geography, tax identifiers,
# measures, counterparties, validity windows. The alternative was stretching
# a neighbour — country as `class.group`, a VAT id as `identity.name` — and a
# WRONG meaning poisons exactly the cross-table queries concepts exist for:
# "every column meaning identity.name" must never return a tax number.
# The vocabulary grows in KEAP (`shared/contracts/field-concepts.ts`), then
# re-vendors, then these rows are PRUNED — that order is this gate's own
# instruction in test_declared_concepts_exist_in_the_vendored_vocabulary,
# and the concepts to propose upstream are named per row.
CONCEPTLESS = {
    "chronos-story.impact": "chronos's impact score 1-100, a numeric measure — needs measure.score (same family as apiary-reading.weight_kg)",
    "chronos-story.causes": "the causes a person approved, [{slug, title, date}]; not a dependency (graph.depends_on) nor a citation — needs graph.caused_by",
    "loop-ticks.at": "ISO-8601 UTC text (KEAP has no datetime kind); time.occurred_at binds date and holds the day — needs a datetime kind + concept",
    "loop-ticks.row": "the roadmap row slug the tick worked on, or '-'; not a parent of the tick — needs graph.subject (rowRef across tables)",
    "loop-ticks.ref": "branch@sha7 or '-'; a commit is provenance, not identity.* — needs vcs.commit (same as repo.head_sha)",
    "loop-ticks.outcome": "the tick's own claim about itself; evidence.verification is reserved for an independent check — needs lifecycle.outcome",
    "loop-ticks.next_wake_s": "seconds to the next wake; no duration concept — needs measure.duration (same as kolben-time-entry.hours)",
    "loop-ticks.inputs": "what the tick read before deciding; evidence.observation is claimed once-per-table by lanes — needs evidence.inputs",
    "efferent-queue.command": "the exact text a person runs; no concept for it yet — needs action.command (ruling 2026-11-12, efferent-queue)",
    "efferent-queue.occurred_at": "ISO-8601 UTC text (KEAP has no datetime kind; tick compares it within a day) — needs a datetime kind + concept",
    "efferent-queue.seen_why": "why tick could not judge a row; evidence.observation is json-only — needs a text evidence.reason",
    "efferent-queue.reader_args": "arguments of a closed-list reader; needs evidence.args alongside evidence.verification",
    "roadmap.origin": "where the work was born (intent|immune|germline|symbiont); prov.source is taken by `source` (the filing process) — needs prov.origin",
    "party.trading_name": "secondary name; identity.name is (rightly) the legal name — needs identity.alias",
    "party.country": "no geography concept exists — needs place.country",
    "party-address.street": "no postal concepts exist — needs place.street",
    "party-address.street2": "same — place.street2 or a structured place.address",
    "party-address.city": "same — place.city",
    "party-address.postcode": "same — place.postcode",
    "party-address.subdivision": "same — place.subdivision (NUTS/ISO 3166-2)",
    "party-address.country": "same — place.country",
    "party-contact.value": "one column, three channels (email|phone|web); net.url fits only one of them",
    "party-contact.role": "free-text qualifier of the channel, not a class.* of the row",
    "party-tax-identity.value": "a tax identifier is not identity.name; needs identity.registration",
    "party-tax-identity.valid_to": "an expiry is neither time.target nor time.occurred_at — needs time.valid_to",
    "print-order.customer": "no counterparty concept; graph.parent would claim the order nests under the customer",
    "caddy.value": "the value of an operator setting is not identity.* or lifecycle.status — needs config.value",
    "engram.role": "who spoke (user|assistant|tool) is not a class of the row — needs conv.speaker",
    "engram.text": "what was remembered is not identity.description — needs memory.content",
    "loop-config.enabled": "an on/off switch is not lifecycle.status (select/text) — needs lifecycle.enabled",
    "engram.observed_at": "RFC3339 text as the wire sends it — time.occurred_at is kind date — needs a text-time concept",
    "engram.labels": "the wire's envelope labels are not one category — needs class.tag",
    "caddy-sessions.model": "a model URI is not deploy.image (that is a container) — needs llm.model",
    "caddy-sessions.transcript": "a speech transcript is not identity.description — needs media.transcript",
    "caddy-sessions.chain": "a cortex-lang program is not any closed concept — needs lang.program",
    "caddy-sessions.rating_before": "an operator label is not a lifecycle or a measure of the row — needs eval.rating",
    "caddy-sessions.rating_after": "same — eval.rating, with the phase as the column name",
    "print-job.quantity": "no measure concept — needs measure.quantity",
    "print-material.unit": "the measure's unit, not a class.* of the material — needs measure.unit",
    "print-job-step.planned_end": "time.target is claimed by planned_start (once-per-table rule); needs a window pair",
    "print-job-step.actual_start": "time.occurred_at is claimed by actual_end (same) — same window pair",
    "kolben-project.client": "no counterparty concept; graph.parent would claim the project nests under the client — same as print-order.customer",
    "apiary-site.member": "no counterparty concept — needs graph.counterparty (same as halyard-project.client)",
    "apiary-hive.queen_year": "a year the queen was raised, not an event — no concept fits a bare year",
    "apiary-reading.weight_kg": "a numeric measure — evidence.observation binds json, there is no measure concept yet",
    "apiary-reading.brood_temp_c": "a numeric measure — evidence.observation binds json, there is no measure concept yet",
    "halyard-project.client": "no counterparty concept — needs graph.counterparty (same as kolben-project.client)",
    "halyard-build.deployed_at": "time.occurred_at is claimed by built_at (once-per-table rule) — needs a second event concept (same as print-job-step.actual_start)",
    "kolben-project.budget": "no money/measure concept — needs measure.amount (a budget is not identity.* or a lifecycle)",
    "kolben-time-entry.hours": "no measure concept — needs measure.duration (hours logged is a quantity, like print-job.quantity)",
    "current-state.where": "no execution-locus concept — needs deploy.locus (local/eu-cloud/ext-cloud is the nos-work:// WHERE segment, not access.tier)",
    "current-state.kam": "no routing-scope concept — needs routing.scope (the nos-work:// KAM segment: repo/dtt/keap/... a tool-scope set, not a class.*)",
    "repo.remote": "a git remote URL is the repo's locator, not net.url (a page to fetch) — needs identity.locator",
    "repo.head_sha": "a commit hash is provenance, not identity.* or a lifecycle — needs vcs.commit",
    "application.path": "a manifest's directory inside a repo — no path concept exists — needs fs.path",
    "application.archetype": "the manifest kind that spawned the app (npm/pypi/go) is not class.kind of the app itself — needs class.archetype",
    "package.version": "a dependency version string is not identity.name — needs identity.version",
    "package.is_direct": "direct-vs-transitive is a property of the edge to the app, not a class.kind of the package — needs graph.edge_kind",
    "invoice.buyer": "the counterparty rowRef — graph.parent is claimed once-per-table by seller; needs graph.counterparty (same as kolben-project.client)",
    "invoice.currency": "ISO-4217 code — no currency concept exists — needs class.currency",
    "cnb-fx.currency": "ISO-4217 code — no currency concept exists — needs class.currency (same as invoice.currency)",
    "cnb-fx.amount": "quoted units per rate row (ČNB quotes JPY per 100) — no measure concept — needs measure.quantity",
    "cnb-fx.rate": "CZK per amount of currency — no money/measure concept — needs measure.amount (same as invoice.net_amount)",
    "invoice.payable_amount": "a money total — no money/measure concept exists — needs measure.amount (same as kolben-project.budget)",
    "invoice.net_amount": "the ex-VAT total — no money/measure concept exists — needs measure.amount",
    "invoice.vat_amount": "the VAT total — no money/measure concept exists — needs measure.amount",
    "invoice.vat_breakdown": "per-rate {rate,base,vat} rows — no money/measure concept exists — needs measure.amount (same as invoice.net_amount)",
    "invoice.rounding_amount": "PayableRoundingAmount — no money/measure concept — needs measure.amount",
    "invoice.document_kind": "invoice vs credit_note — class.kind is free; use it or class.document",
    "invoice.vat_regime": "standard vs reverse_charge — class.kind already used if document_kind takes it; needs class.vat_regime",
    "invoice.book_owner": "the client this import run is FOR — a counterparty rowRef, graph.parent already claimed by seller — needs graph.counterparty (same as invoice.buyer)",
    "invoice.verified": "the sidecar's own operator-verify flag, not an independent check (evidence.verification is select-kind, for that) — needs evidence.verified (boolean)",
    "invoice.overall_confidence": "the floor a vision extract cleared, min across its per-field confidences — no confidence concept exists — needs evidence.confidence",
    "invoice.raw_archive_ref": "pointer at raw-archive-store, not this row's identity — needs prov.archive (same gap named at device-extraction.raw_archive_ref)",
    "invoice-line.line_no": "ordinal within the parent invoice — no identity.ordinal — needs identity.line_no",
    "invoice-line.quantity": "no measure concept — needs measure.quantity (same as print-job.quantity)",
    "invoice-line.net_amount": "a money amount — no money/measure concept — needs measure.amount",
    "invoice-line.vat_rate": "a percent — no rate concept — needs measure.rate",
    "invoice-line.vat_amount": "a money amount — no money/measure concept — needs measure.amount",
    "book-access.book_owner": "the client book this principal may read — graph.parent would claim access nests under the party — needs graph.counterparty",
    "invoice-review.book_owner": "the client the disputed invoice is for (septum) — a review row does not nest under the party — needs graph.counterparty (same as invoice.book_owner)",
    "pending-invoice-verify.book_owner": "the client the held sidecar is for (septum) — a queue row does not nest under the party — needs graph.counterparty (same as invoice.book_owner)",
    "account.code": "the ledger code 311 — an identifier, not identity.name — needs identity.code",
    "account.reporting_concept": "maps the account to a reporting-standard concept (taxonomy anchor) — a soft text link today; upgrade to a taxonomyRef kind + needs class.reporting_concept",
    "account.party": "the counterparty an analytical account is scoped to — graph.parent is claimed by `parent`; needs graph.counterparty (same as kolben-project.client)",
    "journal-entry.source": "the invoice that generated the entry — a provenance link, not graph.parent — needs prov.source",
    "posting.account": "the account this line hits — graph.parent is claimed by `entry`; needs graph.account or graph.counterparty",
    "posting.amount": "a positive money amount — no money/measure concept exists — needs measure.amount",
    "device.model": "a hardware model string is not identity.name (party legal name) — needs identity.product",
    "device.identifier_hash": "hash of a non-secret device id — not identity.name (that poisons person/name queries) — needs identity.hash",
    "device-client.fingerprint": "hash of a pairing token — not identity.name — needs identity.hash",
    "device-client.scopes": "granted gateway scopes as text — not access.tier — needs access.scopes",
    "device-client.paired_at": "ISO pairing instant as text — time.occurred_at is kind date — needs time.paired_at",
    "device-client.last_seen": "ISO last-seen instant as text — same window pair as paired_at — needs time.last_seen",
    "device-client.revoked_at": "ISO unpair instant as text — the retention clock (docs/compliance/devices.md) — needs time.revoked_at",
    "device-extraction.owner": "not identity.name (that would imply a party) — scheme B display label until party-review-rung; needs identity.display",
    "device-extraction.operator_owns_device": "an attestation flag is not ui.pinned or lifecycle.status — needs consent.attestation",
    "device-extraction.profile_id": "named deny-default parse profile — not identity.slug of this row — needs digest.profile",
    "device-extraction.art6_consent_ref": "Wing gdpr_consent pointer — not identity.slug or graph.parent — needs consent.ref",
    "device-extraction.art9_consent_ref": "same — Art. 9 explicit consent pointer; needs consent.ref",
    "device-extraction.retain_until": "withdrawal/ISO horizon — not time.target (a plan) or time.occurred_at — needs time.valid_to",
    "device-extraction.raw_archive_ref": "pointer at raw-archive-store, not this row's identity — needs prov.archive",
    "device-extraction.report_path": "human HTML path, never ingested — stretching fs.path would mix reports with app paths — needs fs.report_path",
    "device-extraction.unnamed_skip_count": "count of denied unnamed classes — not a measure of the device — needs measure.skip_count",
    "party.role": "the Art-30 relationship to THIS firm (client/own_firm/counterparty) — "
                  "class.kind is claimed by party_kind (org/individual); needs class.relationship",
    "party-registry-status.ico": "a tax identifier is not identity.name; needs identity.registration",
    "party-registry-status.ares_found": "boolean existence in ARES — not evidence.verification (that is select) — needs evidence.found",
    "party-registry-status.dic": "DIČ from ARES — same registration gap as party-tax-identity.value",
    "party-address.ruian_adm": "a RÚIAN address-point code is a registry key into PostGIS, not identity.* — needs place.address_point",
    "party-registry-status.sidlo_ruian_adm": "same RÚIAN key, ARES's word for the seat — needs place.address_point",
    "party-site.ruian_adm": "same — place.address_point",
    "party-site.ku_kod": "a cadastral-territory code — no cadastral concept exists — needs place.cadastral_unit",
    "party-site.parcel_no": "a parcel number within the KÚ — needs place.parcel",
    "party-site.kod_so": "a building (stavební objekt) registry code — needs place.building",
    "party.training_opt_in": "client-train consent flag — not consent.ref (that is a Wing pointer) — needs consent.opt_in",
}


def test_every_seeded_column_declares_a_concept():
    missing = [
        f"{name}.{c['key']}"
        for name, doc in _definitions()
        for c in doc["schema"]["columns"]
        if not c.get("concept") and f"{name}.{c['key']}" not in CONCEPTLESS
    ]
    assert not missing, (
        "columns with no declared meaning — they carry a storage kind and an "
        "OLAP role, and nothing a cross-table consumer can key on:\n  "
        + "\n  ".join(missing)
        + "\nDeclare a concept from the vendored vocabulary, or — ONLY when "
        "the vocabulary genuinely lacks the meaning — add a CONCEPTLESS row "
        "naming the concept KEAP should grow."
    )


def test_the_conceptless_excuse_is_not_stale():
    """Every excused column must exist and still be concept-less.

    The excuse list is a debt register, not a bypass: a row for a column that
    gained a concept (pay-down) or that no longer exists (ghost) is a stale
    entry hiding future drift — the same pruning contract UNSEEDED carries.
    """
    cols = {
        f"{name}.{c['key']}": c.get("concept")
        for name, doc in _definitions()
        for c in doc["schema"]["columns"]
    }
    stale = [
        key for key in CONCEPTLESS
        if key not in cols or cols[key] is not None
    ]
    assert not stale, (
        "CONCEPTLESS rows that no longer excuse anything — the column gained "
        "a concept or is gone; prune them so the gate covers it again:\n  "
        + "\n  ".join(stale)
    )


#: KEAP's `tableVisibilitySchema` (~/keap/src/shared/contracts/table.ts). Copied,
#: because it lives in another repo and nothing here can import it — which makes
#: this the THIRD instance in one day of the same seam (the `chat` style and the
#: system-table flag are the others; roadmap row `ext-contract`).
KEAP_VISIBILITY = {"private", "tier-managers", "tier-users", "tier-guests", "shared"}


def test_visibility_is_a_value_keap_will_accept():
    """MEASURED THE HARD WAY 2026-08-31: `tier-admins` is not a KEAP visibility.

    It reads like the obvious tightening of `tier-managers`, it passed every
    offline gate here, and it 400'd on the converge — `Invalid enum value.
    Expected 'private' | 'tier-managers' | 'tier-users' | 'tier-guests' |
    'shared', received 'tier-admins'` — after the play had already done 431
    tasks of work. A definition this repo owns and another repo validates is
    exactly the shape that must be checked BEFORE the converge, not by it.
    """
    bad = [
        f"{name}: visibility: {doc.get('visibility')}"
        for name, doc in _definitions()
        if doc.get("visibility") and doc["visibility"] not in KEAP_VISIBILITY
    ]
    assert not bad, (
        "visibility values KEAP's enum does not contain — the seeder will 400 "
        "mid-converge:\n  " + "\n  ".join(bad)
        + f"\nAllowed: {sorted(KEAP_VISIBILITY)}"
    )


def test_concept_ids_are_well_formed():
    bad = [
        f"{name}.{c['key']} -> {c['concept']}"
        for name, doc in _definitions()
        for c in doc["schema"]["columns"]
        if c.get("concept") and not CONCEPT_ID.match(str(c["concept"]))
    ]
    assert not bad, "concept ids must be lowercase namespace.name:\n  " + "\n  ".join(bad)


def test_one_concept_is_declared_at_most_once_per_table():
    """Two columns claiming one meaning makes every query-by-concept ambiguous,
    which is the entire thing concepts are for. Reuse ACROSS tables is the point
    and stays legal."""
    offenders = []
    for name, doc in _definitions():
        seen: dict[str, str] = {}
        for c in doc["schema"]["columns"]:
            con = c.get("concept")
            if not con:
                continue
            if con in seen:
                offenders.append(f"{name}: {c['key']} and {seen[con]} both claim {con}")
            seen[con] = c["key"]
    assert not offenders, "\n  ".join(["duplicate meanings within one table:"] + offenders)


def test_declared_concepts_exist_in_the_vendored_vocabulary():
    """The vocabulary is CLOSED. A typo must be a failure here, not a silently
    accepted free-text string that no consumer will ever match."""
    known = _vendored_concept_ids()
    if known is None:
        pytest.skip("cortex organ not vendored in this checkout — KEAP's own gate covers it")
    unknown = sorted(
        {
            f"{name}.{c['key']} -> {c['concept']}"
            for name, doc in _definitions()
            for c in doc["schema"]["columns"]
            if c.get("concept") and c["concept"] not in known
        }
    )
    assert not unknown, (
        "concepts not in the vendored vocabulary — add them to KEAP's "
        "shared/contracts/field-concepts.ts and re-vendor first:\n  " + "\n  ".join(unknown)
    )


def test_a_concept_binds_only_the_kinds_it_allows():
    """KEAP refuses a concept on a column kind the vocabulary does not list for it
    (400 on POST /agent/v1/tables). engram.observed_at bound time.occurred_at
    (kinds: date) on a text column: offline green, and the 2026-10-10 converge
    died on the seeder's retry."""
    # The schema-pin copy (contracts/keap), the one KEAP's zod validates against — not the cortex copy.
    text = (REPO / "files/anatomy/contracts/keap/field-concepts.ts").read_text()
    kinds = {i: re.findall(r"'([^']+)'", k)
             for i, k in re.findall(r"\{\s*id:\s*'([^']+)'[^}]*?kinds:\s*\[([^\]]*)\]", text)}
    assert len(kinds) == len(re.findall(r"\{\s*id:\s*'", text)), "a vocabulary entry the parse missed"
    bad = sorted(
        f"{name}.{c['key']}: {c['concept']} binds {kinds[c['concept']]}, the column is {c['kind']}"
        for name, doc in _definitions()
        for c in doc["schema"]["columns"]
        if c.get("concept") in kinds and c["kind"] not in kinds[c["concept"]]
    )
    assert not bad, "concept on a kind KEAP refuses:\n  " + "\n  ".join(bad)


# Definitions that exist but are deliberately NOT seeded, with the reason.
# Measured live 2026-08-01: GET /agent/v1/tables/face-{apps,systems} both 404,
# while controls/layouts/wallpapers are 200. So 44 of the 76 columns annotated
# with an L1 concept belong to tables that do not exist on a converged host.
#
# That is not an oversight to paper over: both catalogs are fed from elsewhere
# (the service registry, the app generator), and seeding them here would create
# two empty tables whose rows another writer then has to reconcile against.
# Wiring them is a decision, not a fix. What this allowlist buys is that the
# NEXT definition to drift out of the seeder is caught the day it happens
# instead of being found by hand a release later.
UNSEEDED = {
    "efferent-queue": "rows are written at runtime by tools/efferent.py through KEAP's human door "
                      "(ruling 2026-11-12, efferent-queue slice 1); nothing to seed.",
    "loop-ticks": "rows are written at runtime, one per loop/watch/top tick, by tools/loop-tick.py with the "
                  "agent RW bearer (row loop-ticks-table, slice 2); nothing to seed.",
    "morning-verdict": "rows are written each morning by the keap-base job tools/morning-verdict.py with the "
                       "agent RW bearer (ruling 2026-11-12, morning-verdict 2a); nothing to seed.",
    "apps": "fed by the app generator, not the playbook seeder — wiring it is a decision",
    "systems": "fed by the service registry — same",
    "repo": "digest OUTPUT — rows come from the repos importer (digest-import-repos.py) "
            "walking a git remote at runtime, not the playbook seeder. Same split as "
            "apps/systems: the definition is git-owned, the rows are absorbed live.",
    "application": "digest output — rows are applications discovered inside a repo by "
                   "the repos importer, not seeded. Same split as repo.",
    "package": "digest output — rows are dependencies parsed from a manifest by the "
               "repos importer, not seeded. Same split as repo.",
    "invoice": "digest output — rows are e-invoice headers absorbed from ISDOC by the "
               "invoice importer (digest-import-isdoc.py), not seeded. Same split as repo.",
    "invoice-review": "digest output — rows are ISDOC-vs-vision mismatches composed by "
               "nos_digest.compose_invoice_review (isdoc-vision-crosscheck unit), not "
               "seeded. Same split as invoice/repo.",
    "loop-config": "the one row (harness_proposals_enabled) has NO READER — "
                   "ledger.py refuses `harness` unconditionally. Seeding it puts "
                   "a flippable switch in front of the operator that changes "
                   "nothing, which is the fabricated-affordance shape this estate "
                   "keeps paying for. The committed fixture is the value Wing "
                   "/loop-editor renders; wiring the rows through the playbook "
                   "belongs to the cycle that teaches the ledger to read it.",
    "roadmap":"rows come from tools/roadmap-seed.py, not the playbook seeder — "
               "same split as apps and systems. The DEFINITION is git-owned here; "
               "wiring the rows through the playbook is a decision, not an oversight.",
    "current-state": "rows are RUNTIME agent claims/assignments (filed live via "
               "the dtt door, mutated by claims, leases expiring) — git-seeding "
               "ephemeral claim state would let a re-converge wipe a live claim. "
               "Same split as roadmap: the definition is git-owned, the rows are not.",
}


def test_every_definition_is_either_seeded_or_explicitly_excused():
    # EVERY seeder, discovered rather than listed (2026-08-31). It named two
    # files — the face tables and the label-printer fixture — and a third
    # (seed-caddy-tables.yml) made the gate report its own blind spot as an
    # orphan table. A hardcoded pair is a detector that goes stale the moment
    # the thing it detects grows, so it now globs: any `seed-*-tables.yml` in
    # the role is a place a definition may land.
    seeders = sorted((REPO / "roles" / "pazny.keap" / "tasks").glob("seed-*-tables.yml"))
    assert seeders, "no seeder task files found — path drift?"
    src = "\n".join(p.read_text() for p in seeders)
    # The fixture bundles seed via seed-bundle.yml, which walks each
    # state/fixtures/<name>.seed.yml's TOP-LEVEL KEYS (seed-bundle-generalize,
    # 2026-09-09) — there is no literal `slug: "<name>"` line to grep for the
    # print-*/kolben-*/party* tables any more. A table whose slug is a bundle
    # key is seeded, exactly as one named in a wrapper's list.
    bundle_slugs: set[str] = set()
    for sf in sorted((REPO / "state" / "fixtures").glob("*.seed.yml")):
        bundle_slugs |= set((yaml.safe_load(sf.read_text()) or {}).keys())
    orphans = sorted(
        name
        for name, _ in _definitions()
        if f'slug: "face-{name}"' not in src
        and f'slug: "{name}"' not in src
        and name not in bundle_slugs
        and name not in UNSEEDED
    )
    assert not orphans, (
        "table definitions no seeder entry references — they carry concepts, "
        "columns and GDPR intent for a table that never exists:\n  "
        + "\n  ".join(orphans)
        + "\nAdd a seeder entry, or add it to UNSEEDED with the reason."
    )


def test_the_excuse_list_does_not_outlive_its_reason():
    """An allowlist nobody prunes becomes a permanent blind spot."""
    src = (REPO / "roles" / "pazny.keap" / "tasks" / "seed-face-tables.yml").read_text()
    stale = sorted(n for n in UNSEEDED if f'slug: "face-{n}"' in src)
    assert not stale, (
        "these are seeded now — drop them from UNSEEDED so the gate covers them: "
        + ", ".join(stale)
    )


def test_keap_table_seeder_reconciles():
    """The load-bearing one: the seeder must not gate its create on a 404.

    With `when: probe.status == 404` the definition file was write-once. KEAP's
    POST /agent/v1/tables early-returned "already exists" and there was no
    UPDATE of data_tables.schema_json anywhere, so on every converged install a
    changed definition changed nothing — silently, at exit 0. Retro-check: this
    assertion fails against the pre-2026-08-01 task.
    """
    src = (REPO / "roles" / "pazny.keap" / "tasks" / "seed-face-table.yml").read_text()
    tasks = [t for t in (yaml.safe_load(src) or []) if isinstance(t, dict)]
    create = [t for t in tasks if "/agent/v1/tables" in str(t.get("ansible.builtin.uri", {}).get("url", ""))
              and t.get("ansible.builtin.uri", {}).get("method") == "POST"
              and "rows" not in str(t.get("ansible.builtin.uri", {}).get("url", ""))]
    assert create, "no POST /agent/v1/tables task found — task shape changed; update this gate"
    for t in create:
        cond = str(t.get("when", ""))
        assert "404" not in cond, (
            f"task {t.get('name')!r} still runs only when the table is MISSING; a "
            "changed column definition would never reach a converged install"
        )
        codes = t["ansible.builtin.uri"].get("status_code", [])
        assert 409 in codes, (
            f"task {t.get('name')!r} does not accept 409 — KEAP answers 409 when a "
            "definition asks for a destructive change, and an unlisted status "
            "fails with a bare HTTP error instead of the authoring diagnosis"
        )
        name = str(t.get("name") or "")
        if "Retry" in name and "without view" in name:
            body = t["ansible.builtin.uri"].get("body") or {}
            assert "view" not in body, (
                "the facet-pin retry must omit view so COLUMNS still land on "
                "KEAP 2.0.0-rc.1 (rowRef facets 400)"
            )
        else:
            assert 400 in codes, (
                f"task {t.get('name')!r} does not accept 400 — live KEAP refuses "
                "rowRef facets and the consulting-firm seed died on `account`"
            )

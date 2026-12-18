---
in_force: true
ruled: null
row: null
gates:
  - tests/anatomy/test_doctrine_headings_are_unique.py
  - tests/anatomy/test_ssot_cite_provider_agrees.py
  - tests/anatomy/test_ssot_index.py
  - tests/anatomy/test_systems_ssot_cite.py
---
# SSOT

## 1. Address

`nos-sot:<realm>/<file>#<id>`

`<realm>` is a key of [`INDEX.yml`](../INDEX.yml).
A section number without a realm and a file is not an address.
A file with no numbered heading is addressed as the file only.

## 2. Location

A realm's bytes live at `realms.<name>.path`. One path per realm.
Never copy a realm into `ssot/<realm>` — that directory is a second tree.

## 3. Force

`in_force: true` is law. `in_force: false` is not.
A loop promotes a file into `ssot/doctrine/` when it is an article.
`docs/` is the warehouse the loop empties.
A promoted article leaves no stub. Its old `docs/doctrine/` path stays an
address through a redirect in `tools/doctrine-cite.py`, so history resolves.
Harvest SHALL name `ssot/doctrine/<file>.md` or
`nos-sot:doctrine/<file>#<id>`.
INDEX `proposed:` names warehouse files that are still full originals.
They are not law. Today: `agentkit.md`, `backoffice.md`, `n8n-packs.md` —
promote when the operator rules on each. An article not yet ruled may sit in
`ssot/doctrine/` with `in_force: false` (`body-plan.md`, `tissue.md`).
Each article says its own force in front matter: `in_force: true|false`,
`ruled` (date or null), `row` (roadmap slug or null), `gates` (the tests that
cite it). The article's key overrides the realm's. A **PROPOSED** banner
appears exactly when `in_force: false`. No other banner states force.

## 4. Tenant

Same INDEX keys. Prefix is not `nos-sot:`.
Bytes live in the tenant seed, not this tree.
Tenant agents (manager, auditor, accountant, mini-lawyer) read the tenant
prefix for tenant facts. They SHALL cite `nos-sot:` for estate rules they
reuse. They MUST NOT copy nOS articles into the tenant tree.

## 5. Citation

The article address is the numbered heading (`## 3`). Citing code and
warehouse docs write `§3` plus a path. The article does not repeat the glyph.
Number every article on promote unless it has zero sub-rules.
Numbered headings, once published, do not move.
A heading number MAY be assigned on promote only when the source had none
and no inbound `§N` existed.

## 6. Warehouse

Reuse recipes live in the `systems` realm (`docs/systems/`, not in force).
They SHALL cite `nos-sot:doctrine/<file>#<id>`. They MUST NOT restate the
rule. Extending nOS is reuse of a wired system (Metabase for visualisation,
the declared vector store for embeddings) until a fee proves it is not.
KEAP visualises the cite edges; it does not become a second constitution.

## 7. Symbiont
A symbiont nOS hosts (`apps/<name>.yml`, its own repo) keeps its own SSOT in
this shape: its own prefix `<repo>-sot:`, the same INDEX keys, articles with
the same front matter. Bytes live in the symbiont's repo, not this tree.
It SHALL cite `nos-sot:` for estate rules it reuses. It MUST NOT copy nOS
articles. Its shape check runs in its own test suite; nOS does not reach in.
Adopters: `visager-sot`, `genealogy-sot`, `chronos-sot` (ruled 2026-12-11).
A symbiont the operator owns is a microbiome member: config.yml names its
repo and a tag or full commit id, and its manifest is that commit's
`nos/<name>.yml`, never `apps/` (ruled 2026-12-16).

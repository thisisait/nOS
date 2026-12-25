# Manifest app onboarding

The fast path for adding a self-hosted app to nOS. A **manifest app** is the
manifest-driven layer — drop a YAML file at `apps/<name>.yml`, run the
playbook, get a fully-routed Traefik vhost, Authentik gate, GDPR
register entry, Wing systems row, Bone deploy event, Uptime Kuma
probe, and a smoke catalog row. Total operator effort: ~10 minutes
of typing per app.

> **When NOT to use a manifest app:** if the service deserves dedicated RBAC
> tiers, custom OIDC blueprint policies, migration recipes, or any
> kind of cross-stack integration, give it a `pazny.<name>` role
> instead. A manifest app is for the long-tail self-hosted catalog (the 200+
> apps you'd otherwise pick from Coolify / Cloudron / Yacht).

---

## TL;DR

```bash
# 1. Copy the template and edit
cp apps/_template.yml apps/myapp.yml
$EDITOR apps/myapp.yml

# 2. Smoke-parse (catches schema / GDPR errors before the playbook does)
PYTHONPATH=files/anatomy python3 -m module_utils.nos_app_parser apps/myapp.yml

# 3. Run the playbook (apps_runner discovers the new manifest automatically)
ansible-playbook main.yml -K
```

The manifest-app entrypoint is `tasks/stacks/apps-up.yml`, wired into
`main.yml` after the role-service stacks come up. Empty `apps/` (only
`_template.yml`) is a clean no-op.

---

## What goes in a manifest

Three mandatory blocks. Schema enforced by
`state/schema/app.schema.json` + `module_utils/nos_app_parser.py`.

### 1. `meta:` — service identity

```yaml
meta:
  name: "myapp"           # slug ^[a-z][a-z0-9-]*$ — must match filename
  version: "1.2.3"        # upstream image tag pinned for THIS manifest
  summary: "What it does in one line."
  homepage: "https://upstream.example/"
  category: "productivity"
  ports: [8080]           # primary HTTP port (first = primary)
  tags: ["self-hosted", "demo"]
  image_source: local     # optional: every image is built on this host (default: registry)
```

`image_source: local` is for an image no registry holds (`apps/chronos.yml`, `apps/rodina.yml`).
A host without it (a CI runner) skips that app by name with a warning and deploys nothing of it.
A `registry` image that resolves neither locally nor on its registry still refuses the run.

### 2. `gdpr:` — Article 30 register entry (MANDATORY)

```yaml
gdpr:
  purpose: |
    Plain-language explanation of why we process data.
  legal_basis: "legitimate_interests"  # see enum below
  data_categories: ["email", "ip_address"]
  data_subjects: ["end_users"]
  retention_days: 365
  processors: []
  transfers_outside_eu: false
```

**`legal_basis` enum** (Article 6(1)):

| Value                    | Use when                                                         |
| ------------------------ | ---------------------------------------------------------------- |
| `consent`                | Opt-in, withdrawable. **Triggers SSO gate** — auth must be wired. |
| `contract`               | Necessary to deliver the service to the user.                    |
| `legal_obligation`       | Required by law (accounting, KYC, etc.).                         |
| `vital_interests`        | Life-or-death. Rare.                                             |
| `public_task`            | Public-interest task. Rare.                                      |
| `legitimate_interests`   | Balancing test — document the interest in `purpose`.             |

**`data_subjects` drives the TLS gate.** If you list `end_users`,
`patients`, `minors`, or `employees`, the runner enforces TLS
termination (Traefik `tls=true` label is required). Manifests that
list only `operators` or `anonymous` get a softer gate.

**`transfers_outside_eu: false`** drives the EU-residency gate.
Every compose image must come from a registry in
`DEFAULT_EU_REGISTRIES` (`docker.io`, `ghcr.io`, `registry.gitlab.com`,
`lscr.io`, `quay.io`, `registry.k8s.io`). Setting `true` bypasses
this — the operator acknowledges the transfer.

### 3. `compose:` — verbatim docker-compose

```yaml
compose:
  services:
    myapp:
      image: "ghcr.io/example/myapp:1.2.3"
      ports:
        - "127.0.0.1:8080:8080"   # optional; Traefik needs no host port
      environment:
        - "DB_USER=$SERVICE_USER_DB"
        - "DB_PASSWORD=$SERVICE_PASSWORD_DB"
        - "PUBLIC_URL=https://$SERVICE_FQDN_MYAPP/"
      volumes:
        - myapp_data:/data
      mem_limit: 256m
      cpus: 0.5
  volumes:
    myapp_data:
```

The whole compose dict is YAML-parsed, magic-token-resolved, then
emitted unchanged into `{{ stacks_dir }}/apps/overrides/<name>.yml`.

#### Standards the parser refuses

Each refusal is named `standard <rule>:` and says how to fix it
(gate: `tests/apps/test_app_standards.py`):

| rule | refuses |
| --- | --- |
| `host-port-not-loopback` | a published port not bound to `127.0.0.1` (`8080:80`, `0.0.0.0:`, `[::]:`, bare `8080`) |
| `host-port-not-in-meta-ports` | a published host port `meta.ports` does not list |
| `traefik-label` | any `traefik.*` label — the runner derives routing |
| `env-interpolation` | `$VAR` / `${VAR}` anywhere but the magic tokens; `$$` is a literal `$` |
| `platform-secret` | a reference to `KEAP_*`, `WING_*`, `BONE_*`, `*_API_TOKEN` and other platform credentials |
| `bind-mount` / `docker-socket` | a host path mount (named volumes only), `docker.sock` |
| `host-file` | `extends`, `env_file`, `label_file`, `build`: each reads a host file the parser never sees |
| `floating-image-tag` | no tag, `latest`, `alpine`, `3`, `15-alpine`; a `x.y` version, a date tag or `@sha256:` passes |
| `network-not-apps-net` | declared `networks:` without `apps_net` (omit it and the runner attaches apps_net + Traefik's net; `[gated_net]` alone is SEC-02) |
| `open-net-needs-auth-none` / `open-net-not-alone` | `open_net` on an app behind sign-on, or beside any other network in any service |
| `password-not-a-switch` / `password-needs-open-net` | `nginx.password` that is not true/false, or on an app outside `open_net` |
| `open-net-no-host-path` | `ports:` or `extra_hosts:` on an `open_net` app |
| `no-resource-limits` | a service without `mem_limit` and `cpus` (or `deploy.resources.limits`) |
| `privileged` / `cap-add` / `host-namespace` | privileged, `cap_add` beyond Docker's defaults after `cap_drop: [ALL]`, `network_mode`/`pid`/`ipc: host` |

`python3 -m module_utils.nos_app_parser --estate apps/<name>.yml` adds
the estate check through `tools/app-slots.py`: the name, subdomain and
each published host port must be free here (UNKNOWN is refused too).

#### Magic tokens

The runner expands these BEFORE compose-up. Stable across runs (same
suffix → same value):

| Token                              | Expands to                                          |
| ---------------------------------- | --------------------------------------------------- |
| `$SERVICE_FQDN_<APP>`              | `<name>.apps.<instance_tld>` (default `apps.dev.local`) |
| `$SERVICE_USER_<SUFFIX>`           | `<name>_<suffix>` (lowercase)                       |
| `$SERVICE_PASSWORD_<SUFFIX>`       | 32-char random; same SUFFIX = same value            |
| `$SERVICE_BASE64_32_<NAME>`        | 32-byte base64                                      |
| `$SERVICE_BASE64_64_<NAME>`        | 64-byte base64                                      |
| `$SERVICE_EDGE_TOKEN`             | 32-char random; Traefik sends it as `X-Nos-Edge-Token` (`auth: proxy`) |

Generated secrets persist to `credentials.yml` under the
`app_secrets:` key (idempotent — re-running with the same prefix
preserves them so encrypted DBs don't break across runs).

### 4. `nginx:` — routing hints (optional)

```yaml
nginx:
  auth: "proxy"           # none | proxy | oidc  (default: proxy)
  oidc_callback: "/auth/callback"  # only used when auth=oidc
```

`proxy` (default) wires Authentik forward-auth via Traefik middleware
— users hit the app FQDN, get bounced to `auth.<tld>`, return signed
in. `oidc` skips the gate and instead pushes the app's OAuth client
config into Authentik (`authentik_oidc_apps` is extended at run
time).

An app that reads identity from the `X-authentik-*` headers must also
check `X-Nos-Edge-Token`: any container on `apps_net`/`shared_net` can
reach the app directly and forge those headers. Traefik sets the edge
token on every proxied request (overwriting a client-sent one), so pass
it in with `- "EDGE_TOKEN=$SERVICE_EDGE_TOKEN"` and reject a request
whose header does not match (constant-time compare). Authentik cannot
sign a JWT for a proxy provider (it forces `signing_key = None`), so a
signature check is not an alternative.

---

## What the runner does

1. **Discover** — every `apps/*.yml` (skips `_*`-prefixed files,
   `.draft` suffix, `.draft.yml`, `.draft.yaml`).
2. **Parse + validate** — `nos_app_parser.parse_app_file()`.
   Schema-fails are collected and printed at the end, not one-by-one.
3. **Gates** — TLS / SSO / EU-residency. Hard fail unless
   `apps_force=true` (NOT recommended — gates exist for compliance).
4. **Token resolve** — magic tokens, with `app_secrets` as the seed
   (so existing PASSWORD / BASE64 values survive blank runs).
5. **Render** — single merged compose override at
   `{{ stacks_dir }}/apps/overrides/auto.yml`.
6. **Compose-up** — `docker compose -p apps up --wait --wait-timeout 120`
   with the override fragment + per-app overrides.
7. **Post-hooks** — service-registry append → Wing ingest → Authentik
   blueprint reconverge → Bone HMAC `app.deployed` events → Portainer
   apps endpoint reg → Kuma monitor extension → GDPR `upsertProcessing`
   → smoke-catalog runtime extension. See
   `roles/pazny.apps_runner/tasks/post.yml` for the full surface.

---

## Operator workflows

### Add a new app from scratch

```bash
cp apps/_template.yml apps/myapp.yml
# Edit meta + gdpr + compose blocks
PYTHONPATH=files/anatomy python3 -m module_utils.nos_app_parser apps/myapp.yml
ansible-playbook main.yml -K
```

### Onboard from a Coolify template

Saves typing for apps with a known-good upstream compose. See
[`docs/coolify-import.md`](coolify-import.md) for the full guide.

```bash
python3 tools/import-coolify-template.py \
    --url https://raw.githubusercontent.com/coollabsio/coolify/main/templates/compose/<name>.yaml \
    --name myapp
# Edit apps/myapp.yml.draft (fill TODO sentinels in gdpr block)
mv apps/myapp.yml.draft apps/myapp.yml
ansible-playbook main.yml -K
```

### Stage a manifest without deploying it

Suffix the file with `.draft` (or rename to `.draft.yml` / prefix with
`_`). The runner skips it — useful for dry-running the parser, or
for keeping a heavy multi-container app off the next blank run while
you verify lighter pilots. Example: `apps/plane.yml.draft` ships in
the repo as a 13-container stress-test pilot — operator un-drafts
once they're ready.

### Disable manifest apps entirely

```yaml
# config.yml
apps_runner_enabled: false
```

`apps_runner_enabled` is a switch, so its default (`true`) is declared in the remainder of the default layers,
not in a `config.d/` domain layer; `tools/estate-status.py --config apps_runner_enabled` prints what this host resolves.

The render task skips, the apps stack is not deployed, no post-hooks
fire. Existing manifest-app containers stay up (Docker doesn't tear them
down on a skipped task) — `docker compose -p apps down` cleans them
manually.

---

## A page open to anyone: `open_net`

A static app with no sign-on declares `nginx.auth: "none"` and `networks: [open_net]` on every service, with no
`ports:` or `extra_hosts:`. `open_net` is a Docker `internal` network: Traefik reaches the app; the app reaches Traefik,
the root page (apex or landing) and other `open_net` apps, not the internet, and on Docker Desktop not the Mac's own services. On Linux the network's
gateway address is the host itself, so a host service listening on `0.0.0.0` stays reachable (a loopback one does not).
Its address is `<nginx.subdomain, else the name>.<tenant_domain>`, without the `apps` segment: Cloudflare proxies `*.<tenant_domain>`, hides the
host's address and can limit each visitor there. A name a core service already uses is refused at the converge.
Traefik gives each such app 500 requests/s, burst 5000 (on Docker Desktop shared by all its visitors), then answers 429.

```yaml
compose:
  services:
    game:
      image: "game-web:1.0.0"
      expose: ["8080"]            # = meta.ports[0]
      networks: [open_net]
      mem_limit: 128m
      cpus: 0.5
nginx:
  auth: "none"
```

`nginx.password: true` puts one shared password in front of it. Traefik asks for it (the browser's own dialog) on
every path; the name is the address label (`game`). nOS mints the password into `credentials.yml` →
`app_secrets.<app>.PASSWORD_VISITORS`; write your own there (8 or more characters, no diacritics) and run
`nos --tags apps`. It slows strangers down, it identifies nobody: never use it for private data.

## A small site for people who are not estate users: the kin gate

`auth: none` plus a gate inside the app, for a household site whose readers are not estate users (first:
`apps/rodina.yml`, row kin-recognition-gate). It is a declared exception to the SSO rule: say so in `gdpr.purpose`.

The app ships two images. The kin gate (`kin:<ver>`, stdlib Python, today built from the genealogy
project's `nos/kin/` with its tests) and the site's nginx, which sends every path through
`auth_request /_kin/check` and proxies `/_kin/` to the gate. The contract:

| | |
|---|---|
| `KIN_SECRET` | `$SERVICE_BASE64_64_KIN`, minted by nOS |
| `KIN_ALLOW` | the listed emails, `$SERVICE_PASSWORD_ALLOW` seeded in `credentials.yml` → `app_secrets.<app>` |
| `KIN_SMTP_USER` / `KIN_SMTP_PASSWORD` | seeded the same way (default host smtp.gmail.com:465) |
| `KIN_PUBLIC_URL` | `https://$SERVICE_FQDN_<APP>` |
| paths | `/_kin/check` (204/401), `/_kin/login`, `/_kin/send`, `/_kin/open`, `/_kin/logout`, `/_kin/healthz` |

An unseeded value is minted as a random string, so the gate fails closed. A second app copies `apps/rodina.yml`
and its nginx conf; when there are two, the gate image moves into nOS as its own cell.

## Troubleshooting

### "FAIL: App 'myapp' failed validation"

The parser collected one or more issues. Common ones:

- **`meta.name 'myapp' must match [a-z][a-z0-9-]*`** — your slug
  starts with a digit or contains an underscore. Rename the file
  AND the `meta.name` value (they must match).
- **`gdpr.legal_basis 'TODO' not in [...]`** — you imported from
  Coolify and forgot to fill in the GDPR block.
- **`gate_eu_residency: <svc> -> <image> (registry <r>, not in allow-list)`**
  — the upstream image lives in a non-EU registry
  (gcr.io / public.ecr.aws / mcr.microsoft.com). Either set
  `transfers_outside_eu: true` (acknowledge the transfer) or push the
  image to an EU mirror and update the manifest.
- **`gate_sso_required: legal_basis=consent demands Authentik wiring`**
  — your manifest claims consent but `nginx.auth: none`. Set
  `auth: proxy` or change the legal basis if consent isn't actually
  what you mean.

### Apps stack containers come up but the FQDN 404s

- Check Traefik picked up the labels:
  `curl -s http://127.0.0.1:8080/api/http/routers | jq '.[].name'`
  — your app's slug should appear.
- Check the Authentik provider was created if `auth: proxy`:
  the Authentik admin UI lists it under Providers / Applications.
  If missing, `apps_runner_reconverge_blueprints: true` (default) was
  probably skipped — re-run with `--tags apps,authentik`.
- Check Docker DNS — apps in the apps stack reach role services
  (Postgres, Redis) over their compose-project hostnames or via
  `nos-host:host-gateway` (Docker Desktop quirk).

### A secret got regenerated and a Postgres-backed app can't decrypt its DB

Don't blank=true unless you mean it. The runner persists generated
secrets to `credentials.yml`'s `app_secrets:` block — preserve that
file across reinstalls. If the file was lost, drop the volume too
(`docker volume rm apps_<app>_db`) — there's no recovery without the
secret.

### Smoke probe fails for a manifest app

`tools/nos-smoke.py` derives one probe per installed app
(`nos_identity.installed_apps`: `apps_runner_enabled` minus `apps_skip`) at
`<id>[.<host_alias>].<apps_subdomain>.<tenant_domain>`. Each
manifest-app entry expects 200 / 301 / 302 / 308 / 401. 401 covers the
Authentik proxy gate before the user logs in. Anything else (e.g.
404, 502, 503) means the container is up but something is wrong with
its routing or healthcheck — check logs with `docker compose -p apps
logs <service>`.

---

## Reference

- Schema: `state/schema/app.schema.json`
- Parser: `module_utils/nos_app_parser.py`
- Runner role: `roles/pazny.apps_runner/`
- Render module: `library/nos_apps_render.py`
- Orchestrator: `tasks/stacks/apps-up.yml`
- Pilot manifests: `apps/twofauth.yml`, `apps/roundcube.yml`,
  `apps/documenso.yml`, `apps/plane.yml.draft` (rename to enable)

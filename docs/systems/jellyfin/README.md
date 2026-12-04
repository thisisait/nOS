# Jellyfin

> Media server. Manages and streams movies, TV shows, music and photos. Media
> directories are mounted **read-only**; Jellyfin's own state lives in `/config`
> (SQLite), with a separate throwaway `/cache`.

## Quick Reference

| | |
|---|---|
| **URL** | `https://media{host_alias_seg}.{tenant_domain}` (default `https://media.dev.local`) |
| **Port** | `8096` (`jellyfin_port`). `jellyfin_lan_access: false` is the default (operator 2026-12-04: tools/crypto-status.py read it as cleartext on 0.0.0.0), so the port binds loopback; `true` publishes it on **all interfaces** for TVs |
| **Stack** | `iiab` |
| **Node id** | `nos.iiab.jellyfin` |
| **Toggle** | `install_jellyfin: false` (**default OFF**) |
| **Image** | `jellyfin/jellyfin:12.4` (`jellyfin_version`; GHSA-6828 critical fixed only in 12, .NET 10.0.14 in 12.4) |
| **Config** | `{{ nos_data_root }}/tenants/{{ nos_tenant_slug }}/shared/jellyfin/config` → `/config` (default `~/nos/tenants/dev/shared/jellyfin/config`) — SQLite DB, server plugins, `plugins/configurations/SSO-Auth.xml` |
| **Cache** | `{{ nos_data_root }}/platform/services/jellyfin/cache` → `/cache` (default `~/nos/platform/services/jellyfin/cache`) — regenerable transcode/artwork cache, not user data |
| **Media** | `~/media/movies`, `~/media/shows`, `~/media/music` → `/media/*` **read-only** (`jellyfin_movies_dir` / `jellyfin_shows_dir` / `jellyfin_music_dir`) |
| **Compose** | `~/stacks/iiab/docker-compose.yml` + `~/stacks/iiab/overrides/jellyfin.yml` (+ `jellyfin-base.yml` from the plugin) |
| **Container** | `iiab-jellyfin-1` |
| **Memory limit** | `2g` (`docker_mem_limit_critical`) |
| **Networks** | `iiab_net` + the shared stacks network (`shared_net`) |

`jellyfin_domain`, `jellyfin_port`, `jellyfin_version` and every media path pin in
`default.config.yml`; role defaults are fallbacks. External storage moves all data rows to
`{{ external_storage_root }}/jellyfin/{config,cache}` and `{{ external_storage_root }}/media/*`.
`~/stacks/iiab/` still holds the compose files — only the persistent data rows moved to
`nos_data_root`.

## Authentication

- **Admin user:** `admin` (`jellyfin_admin_user`) — created by `roles/pazny.jellyfin/tasks/post.yml` through the one-shot
  `/Startup/User` endpoint on a fresh install. Later runs reconverge the password via
  `AuthenticateUserByName` → `POST /Users/{id}/Password`.
- **Admin password:** `{global_password_prefix}_pw_jellyfin`
- **SSO:** `native_oidc` (plugin `jellyfin-base`, tier 4 = guest). Not env-driven — SSO is wired by
  the **jellyfin-plugin-sso server plugin** (K0lin fork, `jellyfin_sso_plugin_version: 5.1.1`, sha256-pinned), installed by the
  role into `/config/plugins`; post.yml writes its provider through the plugin API and reads it back.
  - Authentik client `nos-jellyfin`, slug `jellyfin`
  - Redirect URI: `https://{jellyfin_domain}/sso/OID/redirect/Authentik`
  - Scopes: `openid`, `profile`, `email`
  - Admin roles: `nos-admins`, `nos-providers`; user roles add `nos-managers`, `nos-users`, `nos-guests`

> The `jellyfin-base` compose-extension header still reads "Q2 forward_auth pivot" — stale narrative.
> The authoritative `authentik.mode` is `native_oidc` (D1.0 correction, 2026-05-05); that
> compose-extension only sets the `_NOS_PLUGIN` marker env.

> 12.x is a one-way database migration: the converge that crosses it first stops Jellyfin and keeps
> a verified cold tar of its config in `one_way_upgrade_backup_dir` (tasks/one-way-upgrade-guard.yml);
> rollback = restore that tar and re-pin 10.11.11 + the 9p4 4.0.0.4 plugin. The `/emby` and
> `/mediabrowser` routes and legacy authorization are gone in 12. A full library scan follows.
>
> A known hole with no fix yet can be cut at the edge without removing the symbiont:
> `tools/nos-sanction.py jellyfin --level stop --reason <id> --confirm` (stop also closes LAN 8096).

## TV and phone apps

A native Jellyfin app cannot do the browser's OIDC dance. It signs in with **Quick Connect**
(enabled by default, `GET /QuickConnect/Enabled` → `true`):

1. On the TV or phone, choose **Quick Connect**; the app shows a 6-character code.
2. In a browser, sign in to `https://media.<tenant>` with **Sign in with Authentik** (the button on the
   login page), open **Profile → Quick Connect**, enter the code.
3. The app is now signed in as that person, with that person's Authentik tier.

Reaching the server from a TV depends on the tenant's TLD:

- **Public TLD with a real certificate:** the app uses `https://media.<tenant>` through Traefik. Jellyfin
  has no forward-auth in front of it, so native apps work; the LAN port is not needed.
- **`.local` tenant:** most TVs resolve no mDNS and trust no mkcert CA, so the only path is the plain LAN
  port, `http://<host-ip>:8096`: set `jellyfin_lan_access: true` in config.yml there, knowing the port
  speaks plain HTTP to the whole LAN. The default is off.

## API Access

- **Base URL:** `https://media{host_alias_seg}.{tenant_domain}`
- **Auth method:** API key in the `X-Emby-Token` header (or a user token from
  `POST /Users/AuthenticateByName`).
- **Bot account:** none. The playbook provisions **no** service account and **no** API key —
  `openclaw-bot` and `~/agents/tokens/jellyfin.token` were `docs/systems/TEMPLATE/` boilerplate that
  nothing in the repo ever creates. Mint a key manually under Dashboard → API Keys if an agent needs one.

## Health Check

- **Endpoint:** `GET /health`
- **Expected:** `200 OK` with the body `Healthy`
- Used by both the container healthcheck (`curl -sf http://localhost:8096/health`, 15s interval) and
  the plugin's `post_compose` wait.

## Dependencies

- No database service — Jellyfin keeps its own SQLite files under `/config`.
- Authentik (native OIDC via the SSO-Auth server plugin; optional).
- The media directories must exist on the host; they are mounted read-only.

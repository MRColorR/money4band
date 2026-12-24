# App Management

> Enable, disable, and extend the apps that earn for you.

---

## App Catalog

See the [app directory](APPS.md) for the complete list and each app’s status.
Supported and candidate categories are enabled by default; archived apps are disabled.

Pawns.app ended consumer bandwidth sharing. The legacy Docker entry appears in
the archive and is excluded when generating a new deployment. Upgrading
retains saved settings and volumes and leaves running containers alone.
A later managed deployment reconciles services with the regenerated files.
The standalone Pawns rewards app is listed alongside EarnApp in the app
directory.
Enable optional catalog sources through **App Catalog & Links**, then choose
your apps in **Setup Apps**. Category and source settings are also available
through the CLI and API. Existing preferences are preserved during upgrades.
Standalone apps use their provider’s installer.

The **Source** column identifies the catalog: `builtin`, `community`, a custom
source name, or `apps.d` for a local app file. Choose **App details**
in the interactive catalog to read setup notes, availability information and
archive reasons. The same details are available through `m4b apps APP_NAME`
and the app-detail API.

During **Setup Apps**, press **Enter** to continue to credential entry.
Type **`/skip`** or press **Ctrl+C** at a credential prompt to cancel changes
for that app and continue with the next one. Previous settings are preserved;
this does not disable an app that was already enabled. Use the disable option
when revisiting an enabled app if you want to turn it off.
When editing credentials, **Enter** keeps an existing value. The email is
shown; passwords and keys are masked. After cancelling an app, the confirmation
stays visible for the configured message delay before setup continues.

Apps with extra onboarding steps get a `claim_instructions_<app>.txt` file
in their stack directory, including each multi-proxy instance. It contains
the device name, registration IDs, dashboard and next steps. These local files are ignored by Git.

Relative bind mounts under `.data/` keep app state with the installation
folder. Preserve that directory when moving the installation. Named Docker
volumes live in Docker storage and must be backed up or transferred separately;
a configuration backup does not include every provider’s data volume.

> The internal category key for *Candidate* apps is `newcomers`; the CLI
> surface accepts `candidate` (user-facing) while the on-disk layout and
> API use `newcomers`.

### Opt-in additions via remote catalog sources

Enable an additional catalog source to see its apps alongside the built-in catalog.

View the catalog:

```bash
m4b apps                         # full catalog grouped by category
m4b apps --category supported    # only supported
m4b apps --category candidate    # only newcomers (candidates)
m4b apps --category deprecated   # archived apps
m4b apps honeygain               # detailed info card for one app
```

Interactively, the **App Catalog** screen also exposes a `m` shortcut to
**manage category status** for candidates and archived apps. Retired entries
stay out of **Setup Apps** even when the archive is enabled.

### Removed apps

Archived integrations are disabled by default. See the [app directory](APPS.md)
for their status and **App details** for the reason.

Repocket ended individual bandwidth sharing and closed signups. Money4Band
retains your saved Repocket settings and excludes the retired integration from
Setup Apps and regenerated stacks. If Repocket is still running, stop its
container in each affected instance. You can request a withdrawal from your
Repocket account if your remaining balance meets the minimum.
[Repocket announcement](https://repocket.com/)

After upgrading an existing deployment, stop the previous stack, choose
**Regenerate files from config**, and start it again. Recreate saved multi-proxy instances
from the updated catalog to refresh their generated Compose files.
If a provider now requires a standalone install, disable its old catalog
entry before regenerating the stack and follow the provider’s installation
and network requirements.

### Provider onboarding

Complete any provider onboarding or device claim, then confirm the device
and traffic in the provider's dashboard.

To migrate a MystNodes container to a new Raspberry Pi or host, stop the old
node and back up `.data/mysterium-node` from that instance's stack directory.
Restore it to the same relative path in the new stack before starting it, then
follow MystNodes' instructions to reclaim the existing node in the dashboard.
Money4Band's user-config backup covers settings and credentials. The node
identity lives in its own data directory.
[MystNodes migration guide](https://help.mystnodes.com/en/articles/8005511-how-to-migrate-your-node)

AntGain needs the API key from Account Settings. The Docker client generates
its device ID in `/data/.antgain`, backed by the project's `antgain-state`
volume. On older installations Docker may have created an anonymous volume
inside the parent bind. Keep the original container until the updated
Money4Band has copied its state during a managed start, stop or portable backup.
[AntGain Docker instructions](https://docs.antgain.app/node/docker)

URnetwork needs a one-time sign-in for each provider container. Money4Band
shows the steps when you enable URnetwork and saves them in the generated
`claim_instructions_urnetwork.txt` for that container.

Sign in to the URnetwork web app. Follow
**Account > Settings > Account Tools > Create auth code** to locate the
button, then leave Settings open. On a new installation, finish setup and
start the stack once to create the provider container and state volume. Run
the command in the generated file. When the provider asks, generate the
one-time code and paste it within five minutes. For a connectivity test,
press Enter to skip the payout address. The provider CLI can configure a
wallet later. After setup exits, restart only URnetwork and check its status.
[URnetwork Account Settings](https://ur.io/app/account/settings)

Each Compose project has its own persistent Docker volume. After regeneration
and recreation of the provider, the first start copies any earlier
`.data/.urnetwork` state into the volume. The original bind directory stays
available for rollback. New or previously unsigned devices still need sign-in.
[URnetwork container instructions](https://hub.docker.com/r/bringyour/community-provider)

URnetwork also documents a SOCKS5 mode in the provider itself. Money4Band
does not configure that mode. Check reward eligibility before using it.
[URnetwork provider proxy configuration](https://urnetwork-docs.vercel.app/getting-started/providing/provider-linux#proxy-configuration-optional)

### Catalog sources

`community` ships preconfigured and disabled. Open source management in
**App Catalog & Links**, enable the source, and refresh it. The CLI equivalents are:

```bash
m4b catalog list                 # configured sources and their state
m4b catalog enable community
m4b catalog refresh community    # pull the latest manifest
```

Any catalog that follows the v2.0 per-file layout works as a source,
including one you or a third party host. Register it by URL:

```bash
m4b catalog add mysource --type remote \
    --url https://example.com/manifest.json

m4b catalog add local-test --type local --path ../my-catalog
```

Entries from an added source are tagged with its `--default-source`
provenance and appear in `m4b apps` once the source is enabled. Flag
reference: [CLI -> Catalog](cli-reference.md#catalog).

> Third-party sources are unreviewed. You are trusting whoever publishes
> the manifest with the container images M4B will run.

## On-Disk Layout (v2.0)

The catalog is **per-file**: one JSON bundle per app. The envelope is
**folded into `m4b-config.json`** under the `catalog` key - no standalone
catalog-envelope file ships.

```
config/
|-- m4b-config.json              <- project config + catalog envelope (under "catalog")
|-- catalog/
|   |-- supported/
|   |   |-- HONEYGAIN.json       <- one CatalogEntry per file
|   |   |-- TRAFFMONETIZER.json
|   |   +-- ...
|   |-- newcomers/
|   |-- deprecated/
|   +-- addons/                  <- sidecars with parent_id
|-- apps.d/
|   +-- <MYAPP>.json             <- hand-written community overlay (merged into newcomers)
+-- user-config.json             <- your settings (encrypted at rest)
```

The envelope is tiny (lives under `m4b-config.json -> catalog`):

```jsonc
// m4b-config.json (excerpt)
"catalog": {
  "app_config_version": 2.0,
  "catalog_sources": [
    {
      "type": "local",
      "name": "builtin",
      "path": "catalog",
      "default_source": "builtin",
      "enabled": true
    }
  ],
  "categories": {
    "supported":  {"active": true},
    "newcomers":  {"active": true},
    "deprecated": {"active": false}
  }
}
```

At load time the loader walks every declared `catalog_sources[]` entry,
reads the per-file bundles, and aggregates them back into the in-memory
shape used by the rest of the codebase. Each app is maintained in its own JSON file.

### Migration

If you open an older checkout, the loader auto-migrates on first run:

* The legacy monolithic catalog file is split into
  `config/catalog/<category>/<NAME>.json` per-file bundles.
* The resulting envelope is folded under `m4b-config.json -> catalog`.
* The legacy catalog file is renamed with a `.v1.bak` suffix.

You can also trigger migration explicitly:

```bash
python scripts/migrate_catalog_v1_to_v2.py        # defaults to config/m4b-config.json
python scripts/migrate_catalog_v1_to_v2.py -v     # verbose
```

The migration is idempotent: running it again on an already-folded
config is a no-op.

## Catalog Sources

Each entry in `catalog_sources[]` is handled by a concrete source class
in [`money4band/apps/sources.py`](../money4band/apps/sources.py). Two
source types ship today:

| Type | Implementation | Status |
|------|----------------|--------|
| `local` | `LocalSource` - reads per-file bundles under `path` (relative to the envelope file's parent). | Active |
| `remote` | `RemoteSource` - HTTPS fetch of an aggregated manifest, cached per-file on disk. | Active |

Sources are processed **in order**. The first source to claim a given
entry name (case-insensitive) wins - local/builtin bundles remain
authoritative over any remote fetch. Source failures are isolated: a
broken source is logged and skipped, never crashes the loader.

### Remote source behaviour

`RemoteSource` fetches a single aggregated `manifest.json` from the
configured `url` and rehydrates it into the local filesystem cache so
the on-disk layout mirrors a built-in catalog exactly:

```
<cache_path>/
|-- .etag           # last server ETag (used for If-None-Match)
|-- .fetched_at     # ISO-8601 UTC timestamp of last successful call
|-- supported/<NAME>.json
|-- newcomers/<NAME>.json
+-- deprecated/<NAME>.json
```

- **Opt-in** - no remote source ships enabled by default. Users add an
  entry to `m4b-config.json -> catalog.catalog_sources`.
- **Timeout** - defaults to `5.0` seconds; override via `timeout`.
- **ETag / 304** - the cached ETag is sent as `If-None-Match`; on 304
  the existing cache is reused untouched.
- **Offline fallback** - on network error, timeout, non-200 status, or
  invalid JSON, the cache is read as-is; no exception reaches the
  loader.
- **Atomic replace** - a successful 200 wipes the `supported/`,
  `newcomers/`, and `deprecated/` subdirs and writes fresh bundles
  (`.etag` and `.fetched_at` are preserved across refreshes).

Accepted manifest shapes (the server may emit any of these):

```jsonc
// 1. Category envelope
{ "supported": { "entries": [ {"name": "FOO", ...} ] }, "newcomers": {"entries": []} }

// 2. Bare category lists
{ "supported": [ {"name": "FOO", ...} ], "deprecated": [] }

// 3. Flat list with per-entry category
{ "entries": [ {"name": "FOO", "category": "supported", ...} ] }
```

Example envelope with a second (disabled by default) remote source:

```jsonc
{
  "app_config_version": 2.0,
  "catalog_sources": [
    { "type": "local",  "path": "catalog", "default_source": "builtin", "enabled": true },
    { "type": "remote",
      "url":  "https://raw.githubusercontent.com/MRColorR/money4band-community-catalog/main/manifest.json",
      "default_source": "community",
      "cache_path": "catalog/community",
      "enabled": false,
      "timeout": 5.0 }
  ],
  "categories": { "supported": {"active": true}, "newcomers": {"active": true}, "deprecated": {"active": false} }
}
```

## App Bundle Schema

Every bundle - whether shipped under `config/catalog/`, dropped into
`config/apps.d/`, or fetched from a remote catalog - follows the same
schema. The required fields are validated by
[`money4band/apps/schema.py::validate_app_entry()`](../money4band/apps/schema.py).

### Required fields

| Field | Type | Notes |
|-------|------|-------|
| `name` | string | `^[A-Z][A-Z0-9_]+$` - uppercase, matches the filename stem |
| `compose_config` | object | Full Docker-Compose service definition (must include `image`) |
| `flags` | object | Credential keys prompted during setup (`email`, `password`, `apikey`, `uuid`, `userid`, `token`, `cid`, ...) |
| `install_limit` | integer | Max instances per-machine / per-proxy (`-1` = unlimited) |
| `profile` | string | One of `residential`, `datacenter`, `universal`, `service`. Becomes the entry of the generated compose service's `profiles:` array. Sidecars (entries with `parent_id`) inherit their parent's profile and may omit this field. |

### Optional fields

| Field | Type | Notes |
|-------|------|-------|
| `dashboard` | string | URL of the app's web dashboard (rendered by `m4b links`) |
| `referrals` | array | `[{url, contributor, code?, added?, verified?, verified_by?[]}]` - referral pool (never a bare `link` string). For providers that require a manual code, set `code` and use the official signup page as `url` when no referral URL is available. |
| `additional_details` | string | Optional Markdown note - explains removal reason, ToS caveats, etc. |
| `app_details` | object | Rich metadata (publisher, IP policy, device limits, earnings, Docker status, `last_verified`). Used by `m4b apps <name>` and the dashboard |
| `user_config_template` | object | Default user-config slice (`{enabled: false, <cred_key>: "", service_enabled?: false}`) merged into `user-config.json -> apps.<name_lower>` on reset / first enable |

> **Bundle completeness:** every bundle that declares credential `flags`
> MUST carry a matching `user_config_template`. The template is a
> non-destructive merge - existing user values are never overwritten.

### Minimal example

```jsonc
{
  "name": "MYAPP",
  "dashboard": "https://dashboard.myapp.example/",
  "compose_config": {
    "container_name": "${DEVICE_NAME}_myapp",
    "hostname": "${DEVICE_NAME}_myapp",
    "image": "myapp/myapp:latest",
    "environment": ["MYAPP_TOKEN=${MYAPP_TOKEN}"],
    "restart": "always"
  },
  "flags": { "token": {} },
  "install_limit": 1,
  "profile": "universal",
  "referrals": [
    { "url": "https://myapp.example/ref/XYZ", "contributor": "MRColorR" }
  ],
  "user_config_template": {
    "enabled": false,
    "token": "yourMYAPPToken"
  }
}
```

## Enabling / Disabling Apps

Use **Setup Apps** to choose which apps to enable and configure their credentials.
You can change those selections later through the setup wizard or the
app settings in the dashboard/API.

For command-line use, run `m4b setup`. After changing settings directly,
regenerate the stack files before restarting. See the [CLI reference](cli-reference.md)
and [Dashboard & API](dashboard-api.md) for the corresponding controls.

## Auto-Claim Sidecars (Addons)

Some apps can be paired with an optional **sidecar container** that
automatically claims daily rewards. Sidecars ship as standalone **addon
bundles** under `config/catalog/addons/<NAME>.json`, each referencing a
parent app via `parent_id`. The loader merges them in when the parent
is enabled AND the user opted in.

> **ToS note:** auto-claim sidecars for Honeygain and PacketShare are
> **not shipped in the core Money4Band catalog** because they bypass the
> daily reward flow the host service expects. They live in the opt-in
> [community catalog](https://github.com/MRColorR/money4band-community-catalog)
> and require enabling that catalog.

### Addon bundle shape

```jsonc
{
  "name": "MYAPP_POT",
  "parent_id": "MYAPP",
  "description": "Auto-claims daily reward",
  "credentials_shared": true,
  "compose_config": {
    "container_name": "${DEVICE_NAME}_myapp-pot",
    "image": "ghcr.io/contrib/myapp-pot:latest",
    "environment": ["EMAIL=${MYAPP_EMAIL}", "PASSWORD=${MYAPP_PASSWORD}"],
    "restart": "always"
  }
}
```

**Enablement is opt-in.** During **Setup Apps**, after you enter credentials
for a parent app that has a matching addon, the wizard asks:

```
MyApp has an auto-claim sidecar: MYAPP_POT
  Auto-claims daily reward  (currently OFF)
Enable MYAPP_POT for MyApp? (y/n)
```

Your choice is stored as `apps.<name_lower>.service_enabled` in
`user-config.json`. Toggle it later through **Setup Apps** or the web dashboard.
Regenerate the stack files after editing the JSON directly.

> **Profile inheritance.** Sidecars do NOT declare their own `profile`
> field. At generation time the sidecar service inherits its parent's
> profile, so `docker compose --profile residential up` brings up
> Honeygain AND its `honeygain-pot` together - no orphan-pot edge cases.

## Community App Plugins

You can add apps that aren't in the shipped catalog via the **App
Wizard**:

```bash
m4b app add
```

The wizard prompts for:

1. **Name** - uppercase identifier (`^[A-Z][A-Z0-9_]+$`)
2. **Docker image** - e.g. `publisher/app:latest`
3. **Authentication type** - email, token, UUID, user ID, API key, or manual
4. **Profile** - `residential` / `datacenter` / `universal` / `service` (becomes the service's Docker Compose `profiles:` entry, drives selective startup)
5. **Install limit** - max instances per machine (`-1` = unlimited)
6. **Sidecar?** - optional auto-claim container
7. **Health check?** - optional `healthcheck` block

The generated bundle is written to `config/apps.d/<NAME>.json`, validated
against the schema, and merged into the `newcomers` category on next
load.

### Validating Plugins

After hand-editing a file under `config/apps.d/`, validate it:

```bash
m4b app validate
```

Invalid files are logged with the exact schema error and skipped at load
time - they never crash the loader.

## Referral Links

App referral links live in each bundle's `referrals[]` pool (single
source of truth). When multiple referral URLs exist for an app, M4B
applies a **sticky per-user pick** (stored under
`user-config.json -> settings.picked_referrals`) so the same URL is
offered across runs. Use `m4b links` to display them.

## Docker Compose Profiles

Apps are tagged with a Docker Compose profile derived from their IP-policy
tier. Each app's bundle `profile` field becomes the single entry of the
generated service's `profiles:` array.

| Profile | Contents |
|---------|----------|
| `residential` | Apps requiring residential IPs |
| `datacenter` | Apps tolerating datacenter IPs |
| `universal` | Apps accepting any IP type |
| `service` | Sidecar services (helper containers) |
| `monitoring` *(reserved)* | Watchtower auto-update agent |
| `proxy` *(reserved)* | tun2socks VPN tunnel container |

`m4b stack start` auto-discovers the active profiles from enabled apps
and assembles the right `--profile` flags. For surgical control, raw
Docker Compose accepts the same flags directly:

```bash
docker compose --profile residential --profile monitoring --env-file .env up -d
```

See [Configuration -> Docker Compose Profiles](configuration.md#docker-compose-profiles)
for the full profile reference and sidecar inheritance rules.

## Device state

Check each image's declared volumes and the files created after registration.
Mount every device identity directory explicitly. Use a project-scoped named
volume for provider-owned files that require Linux permissions, or a relative
bind under `.data` for files managed from the host. Keep proxy instances
separate. Test container replacement and portable restore with the same device
identity before promoting an app.

## Promoting Candidates to Supported

After testing the provider integration, move its JSON bundle from `newcomers/`
to `supported/` and update its status. Keep one entry per app across catalogs.
Rebuild the affected catalog manifest and regenerate the app tables before publishing.

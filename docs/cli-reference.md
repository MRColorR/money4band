# CLI Reference

> Commands for the `m4b` entry point or `python run.py <command>` from a checkout.
>
> Running a release binary? `m4b` is not its filename. Either call
> `./Money4Band-<os>-<arch> <command>` or set up the shorthand as described in
> [Getting Started](getting-started.md#getting-the-m4b-command).

---

## General Usage

```
m4b [--log-level LEVEL] [--dashboard true|false] <command> [options]
```

| Flag | Description |
|------|-------------|
| `--log-level LEVEL` | Set console log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |
| `--dashboard true\|false` | Start / stop the web dashboard alongside any command |
| `--config-dir PATH` | Override the default config directory |
| `--log-dir PATH` | Override the default log directory |
| `--log-file NAME` | Override the log file name |

Each installation directory has one deployment workspace. `--config-dir`
selects configuration while the generated Compose files, environment and
proxy instances stay in the installation directory. For deployments that
run concurrently, use separate installation directories with distinct
Compose project names, device names, network ranges and published ports.
When changing the selected configuration in one installation, stop the
current stack with its original configuration, then run `m4b generate` with
the new configuration before starting it.

When invoked **without** a subcommand, M4B opens the **interactive menu**.

---

## Setup & Configuration

### `setup`
Run the interactive setup wizard to choose a connection mode, select apps,
enter credentials, and generate deployment files.

```bash
m4b setup
```

### `import-setup <source> <file>`

Preview an import from a local configuration file. The preview lists settings
that can be imported and settings that will be skipped, with credential values
redacted.

| Source | File |
|--------|------|
| `m4b-4.11` | Money4Band 4.11 `user-config.json` |
| `cashfactory` | CashFactory `.env` |
| `internetincome` | InternetIncome `properties.conf` |

```bash
m4b import-setup cashfactory /path/to/.env
m4b import-setup cashfactory /path/to/.env --apply
m4b generate --yes
```

`--apply` backs up the current configuration before saving the supported
settings. Values already configured take precedence over imported values.
Keep the source file private. The import leaves running containers alone.
Start the stack when ready, or restart a running stack to apply the new files.

### `config view`
Display the current configuration (credentials are redacted).

```bash
m4b config view
```

### `config edit`
Open the configuration in your default editor.

```bash
m4b config edit
```

### `config migrate-data-dir`
Copy the legacy `~/.m4b/{master.key, session.salt, backups/}` runtime state
into `<install>/.m4b/` so the install dir is fully self-contained (portable
between machines, immune to multi-install collisions). Idempotent -
re-running after a successful copy reports every entry as identical.

```bash
m4b config migrate-data-dir                 # copy only; legacy kept
m4b config migrate-data-dir --remove-source # wipes legacy after byte-verify
m4b config migrate-data-dir --force         # overwrites a divergent target
```

See [Configuration -> Runtime Data Directory](configuration.md#runtime-data-directory)
for the 3-tier resolver (`$M4B_DATA_DIR` -> `<install>/.m4b/` -> `~/.m4b/`).

### `reset`
Reset `user-config.json` to the factory template.

```bash
m4b reset
```

### `profile create <name>`
Save the current configuration as a named profile.

```bash
m4b profile create gaming-rig
```

### `profile switch <name>`
Load a previously saved profile.

```bash
m4b profile switch gaming-rig
```

### `profile delete <name>`
Delete a saved profile.

```bash
m4b profile delete gaming-rig
```

---

## Stack Operations

### `stack start`
Start the Docker Compose stack.

```bash
m4b stack start
```

### `stack stop`
Stop the Docker Compose stack.

```bash
m4b stack stop
```

### `stack restart`
Stop then start the Docker Compose stack.

```bash
m4b stack restart
```

### `stack logs [service]`

Read recent Docker logs from the current Money4Band installation. Omit the
service to see all its containers, including managed proxy instances. This
command works after the temporary credential file has been deleted.

```bash
m4b stack logs honeygain --tail 100
```

### `status`
Show container status and health checks.

```bash
m4b status
```

### `generate`
Regenerate `docker-compose.yaml` and `.env` from current configuration.

```bash
m4b generate
```

### `clean`
Prune orphan resources scoped to this M4B project - stopped containers and
unused networks tagged with `com.docker.compose.project=<this project>`.
Other Docker Compose projects on the same host are never touched.

```bash
m4b clean                  # containers + networks (with confirm)
m4b clean --dry-run        # preview without removing anything
m4b clean --volumes        # ALSO remove project volumes (DESTRUCTIVE)
m4b clean --yes            # skip confirmation prompt
```

`--volumes` wipes per-app persistent state (e.g. mystnode keystore). Use
only after backing up anything you need.

---

## Apps

### `apps`
List all apps grouped by category.

```bash
m4b apps                           # all categories
m4b apps --category supported      # supported (default, always active)
m4b apps --category candidate      # candidate apps
m4b apps --category deprecated     # deprecated (removed for cause)
```

### `apps <name>`
Show the detailed info card (publisher, IP policy, device limits,
earnings estimate, referrals, last-verified date) for a specific app.

```bash
m4b apps honeygain
```

### `app add`
Launch the community app plugin wizard. Writes a new per-file bundle to
`config/apps.d/<NAME>.json` which is merged into the `newcomers`
category on next load.

```bash
m4b app add
```

### `app validate`
Validate every JSON file under `config/apps.d/` against the app schema.
Reports the exact error per file and exits non-zero if any file fails.

```bash
m4b app validate
```

### `links`
Display app dashboard URLs and referral links.

```bash
m4b links
```

## Catalog

Manage catalog sources and category activation. Every subcommand maps 1:1 to the
`/api/catalog/*` REST endpoints and to the `c Catalog sources` shortcut inside
the interactive App Catalog screen, so the three surfaces stay in sync.

### `catalog list`
List every declared catalog source with its type, enabled state, default source
tag, and target (path for local, URL for remote).

### `catalog status`
Print the same list enriched with cache metadata (resolved path, cached-entry
count, last `fetched_at` age for remote sources) plus the active/inactive flag
for each category.

### `catalog add <name> --type {local,remote}`
Register a new source. Required flags per type:

- `--url URL` (remote)
- `--path PATH` (local, relative to `m4b-config.json`)

Optional:

- `--default-source NAME` - tag entries with this provenance (defaults to
  `community` for remote, `builtin` for local)
- `--cache-path PATH`, `--timeout SECONDS` - remote-only
- `--disabled` - register the source disabled

Duplicate names are rejected.

### `catalog remove <name>`
Delete the source declaration. Cache directories are left on disk.

### `catalog enable <name>` / `catalog disable <name>`
Flip the `enabled` flag without touching anything else.

### `catalog refresh [name]`
Force-refresh every enabled remote source (or just `<name>`) by deleting the
stored ETag and re-downloading. Local sources are skipped.

### `catalog category list`
Show `active` status for `supported`, `newcomers`, and `deprecated`.

### `catalog category enable <name>` / `catalog category disable <name>`
Toggle one category on or off - inactive categories are hidden from the app
catalog, stack generation, and all surfaces.

**Examples:**

```bash
m4b catalog list
m4b catalog status
m4b catalog add community --type remote --url https://example.com/manifest.json --disabled
m4b catalog enable community
m4b catalog refresh community
m4b catalog category disable newcomers
m4b catalog remove community
```

---

## Network & Proxy

### `proxy`
Open the multi-proxy management menu.

```bash
m4b proxy
```

### `ip`
Run an IP quality analysis.

```bash
m4b ip
```

### `dns set <mode>`
Configure container DNS. Mode can be `default` (host DNS), `custom` (with `--servers`), or any preset name.

```bash
m4b dns set cloudflare                       # use Cloudflare preset
m4b dns set google                           # use Google preset
m4b dns set default                          # use host DNS
m4b dns set custom --servers 1.1.1.1,8.8.8.8  # inject custom servers (comma-separated)
```

### `dns list`
List all available DNS presets with their server addresses.

```bash
m4b dns list
```

---

## System

### `info`
Display system information (OS, Docker, RAM, CPU, active profile, DNS, apps, proxy status).

```bash
m4b info
```

### `limit [profile]`
View or set the active resource limit profile. Profiles: `minimal`, `conservative`, `standard`, `performance`.

```bash
m4b limit              # show current
m4b limit conservative # switch profile
```

### `validate`
Run Docker image security checks on configured app images.

```bash
m4b validate
```

---

## Backup & Restore

### `backup`
Create an encrypted backup of `user-config.json`.

```bash
m4b backup
```

### `restore`
Restore from a previous backup.

```bash
m4b restore
```

### Move an installation

In the interactive menu, use **b** to create a portable backup. At the first
launch in a fresh installation, press **r** to restore before running setup.
The dashboard also offers these controls under **Portable backups**. Open it
locally on the Money4Band host.


On an existing installation, update Money4Band before removing containers.
The first managed stop or start copies AntGain, EarnFM, PacketStream and
ProxyLite device files from the original containers into named volumes.
If Docker already removed the containers, recover the original state from a
backup before starting replacement nodes.

1. Close the dashboard and stop the source stack with `m4b stack stop`.
   To retain the original containers for rollback, stop the project's
   containers in Docker instead. Portable backup can read stopped containers.
2. From the source installation, run `m4b backup --portable PATH/money4band.zip`.
3. Install the same Money4Band version on the destination.
   Leave its setup unconfigured. From that installation, run
   `m4b restore --portable PATH/money4band.zip`.
4. Run `m4b generate --yes`, then `m4b stack start`.

The archive includes the standard configuration directory, the encryption
key, local backup history, managed bind data in `.data`, proxy instance
state and standard project-owned Docker volumes. It excludes the active
stacks' generated `.env` files, the application and Docker images. Log in to
Docker locally if you need access to private images. Back up external
mounts, nonstandard volumes and custom configuration locations separately.

Restore keeps the original Compose project names and refuses to replace
existing app state or named volumes. Use a separate Docker host for a move
where the source volumes still exist. On each host, use distinct Compose
project names for installations whose volumes you retain, even after
removing their containers. The archive contains credentials and their
encryption key, so keep it private in encrypted storage. The ZIP is not
encrypted as an archive. See [portable backup security](security.md#portable-backup-security).

---

## Dashboard

### `dashboard start`
Start the web dashboard (foreground).

```bash
m4b dashboard start
```

### `dashboard stop`
Stop a running background dashboard.

```bash
m4b dashboard stop
```

### `dashboard status`
Check whether the dashboard is running.

```bash
m4b dashboard status
```

### `dashboard show-key`
Display the current API key.

```bash
m4b dashboard show-key
```

### `dashboard regenerate-key`
Generate a new API key (invalidates the old one).

```bash
m4b dashboard regenerate-key
```

### `dashboard restart`
Restart the background dashboard.

```bash
m4b dashboard restart
m4b dashboard restart --host 0.0.0.0 --port 9000
```

### `dashboard enable` / `dashboard disable`
Toggle dashboard auto-start on M4B launch.

```bash
m4b dashboard enable
m4b dashboard disable
```

---

## Notifications

### `notify test`
Send a test notification through the configured webhook.

```bash
m4b notify test
```

---

## Maintenance

### `update`

Check for a newer stable release and confirm before applying it. Specify
`--version` to install a particular release, including a prerelease.
Restart Money4Band after a successful update. In the interactive menu, open
**System Info**, press **u**, then choose the latest or a specific release.
On the dashboard, enter a version under **Updates** and choose
**Roll back to release**.

```bash
m4b update
m4b update --version X.Y.Z  # replace with the release version
m4b update --force          # skip confirmation
```

See [Upgrade an existing installation](getting-started.md#upgrade-an-existing-installation)
for backup, restart, and manual update instructions.

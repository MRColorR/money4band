# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Dashboard language selection in seven locales and system, light and dark
  theme preferences stored locally.
- Browser journey, accessibility and screenshot checks for the dashboard.

### Changed

- Refresh built-in app catalog policies and payout details, preserving referral
  links and pending verification markers.
- Clarify portable ZIP backup storage requirements and the v4.11 settings
  importer. The unsupported legacy developer migration is read-only.
- Update the five locked dependencies currently proposed by Dependabot.

### Fixed

- Improve responsive layout and checkbox/radio touch targets.
- Localize common actionable API error messages without changing API clients.

## [5.2.1]

### Fixed

- Report when GitHub is unavailable or rate-limits an update check. Retry failed
  checks without treating them as proof that Money4Band is up to date.
- Keep the dashboard's app-list and app-detail APIs available before the first
  setup save.

### Changed

- Move Repocket to the archive after it ended individual bandwidth sharing and
  closed signups. Keep its referral, provider details, and saved settings.
- Enabling the archived category makes its integrations available in Setup Apps,
  including Repocket and legacy Pawns Traffic Sharing. The archive is disabled
  by default.

## [5.2.0]

### Added

- Add a browser dashboard for live Docker status, stack controls, setup,
  provider links, and referral credit. Earnings figures are catalog estimates.
- Default the browser dashboard to dark mode and remember the light or dark
  preference for each browser.
- Import supported settings from Money4Band 4.11, CashFactory, and
  InternetIncome with a redacted preview and a backup before saving.
- Move a stopped installation between hosts with a portable archive containing
  settings, encryption keys, bind-mounted data, and managed Docker volumes.
  Create and restore portable archives from the interactive menu or dashboard,
  or automate them through the API.
- Choose a specific release in System Info or the dashboard for rollback.
- Read recent Docker logs with `m4b stack logs`, including after Money4Band
  removes the temporary credential file.

### Changed

- Ask about proxy routing before app selection. Hide apps with documented
  provider restrictions or show them with warnings. Both choices exclude apps
  without a supported tunnel route.
- Refresh provider information, including payout details and platform support.
- Archive Pawns traffic sharing and list the standalone Pawns rewards app.
  Existing settings are preserved, and regenerated deployments omit the
  retired service.
- Preserve AntGain, EarnFM, PacketStream and ProxyLite device state in named
  volumes per stack. Use the updated Money4Band commands for the first stop,
  restart or portable backup while the original containers still exist.
- Store URnetwork identity in a Docker volume per Compose project. The first
  start migrates existing bind-mounted state. The original directory remains
  available for rollback.

### Fixed

- Preserve existing settings and data during updates. Applying the update
  leaves running stacks in place.
- Report the installed version when using a custom configuration directory.
- Serialize configuration writes and retain backups made in the same second.
- Protect stacks owned by another installation and show the reason in the
  dashboard when an ownership conflict blocks restart.
- Allow Linux root users to start and stop stacks without changing Docker
  group membership.
- Fix enabled-app counts, referral attribution, and missing packaged defaults.
- Keep **Quit** last and stop direct stacks quietly when there are no proxy
  instances.
- Keep lifecycle notifications tied to the selected configuration and make
  them available with Watchtower off. Hide webhook URLs in setup diagnostics.
- Validate browser origins and remove dashboard login through URL query keys.
  Use the login form or an API Bearer token.
- Require an API key on forwarded dashboard requests before setup.
- Open setup and import from a fresh browser dashboard while keeping portable
  restore available until the first configuration is saved.
- Return keyboard focus to the import preview or its result. Improve the contrast
  of input borders.
- Protect local installation data from Docker build contexts and validate the
  release tag against the packaged version.
- Build Linux executables on Debian 12 and verify startup on a clean
  Debian 12 runtime before publishing.
- Fix ARMv7 executable cleanup on filesystems with 64-bit directory offsets.
- Recognize Compose working-directory aliases in dashboard status while
  keeping containers owned by other installations hidden. Group verified
  proxy containers by Compose project and route.
- Decode Docker health output as UTF-8 so non-ASCII diagnostics work in the
  packaged dashboard.
- Allow signed-in dashboard users to manage portable backups, updates, and
  rollback from the network and from the Money4Band host.
- Keep proxy lifecycle and portable backup within the installation directory.
- Allocate a free host port during fresh Mysterium setup and preserve saved
  port mappings on subsequent runs.
- Find the next port for the dashboard's actual listen address.
- Show the dashboard's active bind mode, allow switching between local-only
  and web-exposed from the interactive menu, and launch the Windows background
  dashboard without a second console.

## [5.1.2]

- Fix app setup cancellation, credential reuse, port assignment and startup guidance.
- Refresh provider links and client settings; add ProxyBase to the built-in catalog.
- Preserve local user data during updates and keep catalog preferences out of shipped defaults.
- Show catalog sources in the menu, CLI, dashboard and API. Enable built-in candidates by default.
- Save per-device registration instructions for main and multi-proxy stacks.
- Simplify app information and resource-profile selection.
- Archive the failing Spide Docker integration while retaining its referral and provider links.

## [5.1.1]

- Correct URnetwork and ByteBenefit website links after verifying their current sites.
- Archive Adnade and GaGaNode entries in their external catalogs because their
  cataloged signup services are unavailable. Retain the review evidence without
  claiming that either project has permanently shut down.
- Refresh the shared app tables from the corrected upstream catalogs.
- Include the dependency updates and release-time contributor weights already
  merged since 5.1.0. Packaged upgrades use the running release's embedded weights.

## [5.1.0]

- Promote NetYield to the default supported catalog so it is available
  directly through Setup Apps.
- Verify packaged upgrades from the previous newcomers entry to the
  supported entry while preserving existing configuration.

## [5.0.7]

- Add missing bundled catalog entries when an executable starts beside an
  existing configuration directory, including custom configuration paths.
- Follow catalog category moves while preserving existing entry edits.
- Verify packaged executables against fresh and existing installations
  before uploading release assets.

## [5.0.6]

- Fix Linux ARM release builds by keeping documentation generation out of
  executable packaging.

## [5.0.5]

- Add NetYield as an opt-in candidate. Enable the `newcomers` catalog category
  to configure it through Setup Apps.

## [5.0.4]

- Hide saved app credentials and proxy credentials in setup output.
- Refresh the displayed version after an executable upgrade and preserve
  existing settings.
- Verify the release checksum before replacing a binary and allow the CLI
  updater to select a specific release.
- Use the locked runtime environment when launching from source.
- Simplify the setup and upgrade guides and document MystNodes restore.

## [5.0.3]

- Updated the Docker SDK and Python dependencies used by the application,
  tests, and packaged builds.
- Added a CI check that keeps the pip requirements in sync with `uv.lock`.
- Updated the GitHub Actions artifact download step.

## [5.0.2]

- Use a published uv setup action so GitHub checks and release builds can run.
- Launch each packaged executable before uploading release assets.

## [5.0.1]

- Fixed Compose environment encoding on Windows and added a way to skip
  the current app during credential setup.
- Fixed dashboard links for web-exposed mode and self-update for release
  tags with or without a `v` prefix.
- Fixed proxy rotation to restart both single and multiple stacks with their
  enabled Compose profiles. New and updated proxy instance configs are
  written encrypted. Setup rejects URL schemes the bundled tunnel cannot use.
- Moved BearShare and PacketShare out of default setup after onboarding
  checks failed. Listed EarnApp separately as a native installation.
- Corrected URnetwork authorization and TraffMonetizer's residential profile.

## [5.0.0]

Major rewrite: config-driven CLI + optional web dashboard, replacing the
older shell/menu-only workflow.

### Added

- CLI + guided setup wizard (`m4b` subcommands alongside the interactive menu).
- Encrypted-at-rest credential storage (tokens, passwords, API keys).
- Multi-proxy scaling: multiple IPs/instances under one configuration.
- Web dashboard with a Bearer-token-authenticated API.
- Auto-claim sidecars for daily-reward apps.
- Resource limit profiles (CPU/RAM presets per app).
- IP quality scoring before deployment.
- Encrypted backup & restore.
- Webhook notifications (Discord, Telegram, and anywhere Shoutrrr reaches).
- Self-update (`m4b update`).
- Per-file catalog layout with a pluggable `CatalogSource` interface,
  remote/community sources, and user-owned catalog overrides.

### Removed

- The referral-offers subsystem (`m4b offers`, `config/offers.d/`, the
  `/api/offers` endpoint): every shipped offer was an unconfigured
  placeholder. May return in a later release with real referral links.
  App referral links are unaffected (`m4b links`).

### Fixed (release review wave)

- **Stack start actually starts the earning apps.** Every generated
  service is gated behind a Docker Compose tier profile, but both the
  menu and the dashboard API resolved profiles from the raw (folded)
  m4b-config and activated none of them - `compose up` started only
  watchtower (menu) or nothing at all (dashboard). Profile resolution
  now aggregates the catalog everywhere, `stop` covers the full profile
  universe, and the compose/.env builders reject the raw folded shape.
- **Self-update from binaries works end-to-end.** The updater requested
  asset names the release workflow never published (guaranteed 404).
  Releases are now single-file binaries named `Money4Band-<os>-<arch>`
  with a generated `checksums.sha256`; a contract test keeps the updater
  and the workflow in sync. The update-check cache moved from the
  world-writable temp dir to the per-user data dir and is validated
  before being trusted.
- **Dashboard starts on released binaries.** The background spawn used
  `python -c`, which a frozen executable cannot interpret - the
  dashboard died instantly on every packaged build. Frozen builds now
  relaunch themselves via an internal `dashboard serve` entrypoint.
- **Web login over LAN.** The session cookie was marked `Secure` when
  the server was bound to `0.0.0.0`, but the dashboard is plain HTTP -
  browsers dropped the cookie and login looped forever.
- **Credentials survive `.env` generation.** Values are now escaped for
  Docker Compose interpolation (`$` -> `$$`, quoting for `#`/spaces);
  a password like `Abc$123` was silently mangled before. Non-scalar
  config (the notifications events map) no longer leaks into `.env`.
- **Second start after secure `.env` deletion.** The start flow wipes
  `.env` after `compose up`; the next start now regenerates it (main
  stack and proxy instances) instead of refusing or silently skipping
  instances while reporting success. Dashboard-URL generation gained the
  same `.env.meta` fallback.
- Re-setup can no longer assign the same host port to two apps
  (previously only live-bound ports were excluded, so collisions
  appeared with the stack stopped).
- `arm/v6` vs `arm/v7` image variants are no longer treated as
  interchangeable when pinning platform-compatible tags.
- Regenerating files from the menu produced an app-less compose/.env
  (same folded-catalog bug) and restarted the stack without profile
  flags; both paths now go through the canonical helpers.
- Proxy-mode port mappings no longer leak back into the persisted
  user-config template (shallow-copy bug), and a missing compatible
  image tag disables just that app instead of crashing the whole
  assembly on ARM hosts.
- Catalog-overrides writes are atomic and encryption-preserving (a crash
  mid-write could truncate the credentials file).
- `m4b info` now refreshes the detected OS/architecture instead of
  showing the template placeholder (Linux/amd64) on fresh installs.
- Performance: bulk `docker inspect` for health polling, shared HTTP
  client with connection pooling, remote-catalog fetches honor a 1h
  min-refresh window, config decrypt/reload only after menu actions,
  registry tag fetches memoized, dropped a flat 4s sleep per GHCR image.

### Fixed (release-prep pass)

- Replaced `datetime.UTC` with `datetime.timezone.utc` in
  `money4band/apps/remote_cache.py` - `datetime.UTC` requires Python 3.11+
  while the project targets 3.10, which is also in the CI test matrix.
- Removed a duplicated `_security_headers` middleware registration in
  `money4band/api/server.py` (merge artifact - both copies were running
  on every request).
- Guarded `importlib.util.spec_from_file_location()` returning `None` in
  `money4band/core/loader.py` instead of failing with an unguarded
  `AttributeError` deeper in the call.
- Tightened self-update binary permissions from `0o755` to `0o700`
  (bandit B103 - only the current user ever runs it).
- Satisfied the mypy CI gate (`mypy --ignore-missing-imports money4band/
  main.py`), which was red with 64 errors, via explicit annotations at
  the boundary where `json.loads()` / `response.json()` / `dict.get()`
  returns crossed into typed function signatures.
- Normalized all shipped source, docs, and config text to pure ASCII.

## [Unreleased]

Nothing yet.

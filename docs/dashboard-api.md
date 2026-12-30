# Web Dashboard & REST API

> Monitor and control your M4B stack from a browser.

---

## Overview

Money4Band includes a **FastAPI-powered web dashboard** with a REST API. It runs locally on your machine and provides:

- Real-time container status and health
- Start / stop / restart individual containers
- Live CPU & memory stats
- Configuration viewing
- SSE (Server-Sent Events) for live updates

## Starting the Dashboard

Open **M4B Dashboard and APIs** to choose how to start the dashboard. The
following CLI commands provide the same start and restart options.

### From CLI

```bash
# Foreground (logs to terminal)
m4b dashboard start

# Background (detached process)
m4b dashboard start --background

# Restart the dashboard
m4b dashboard restart

# Web-exposed (accessible from other devices)
m4b dashboard restart --host 0.0.0.0

# Enable dashboard auto-start and open the interactive menu
m4b --dashboard true
```

### From Interactive Menu

Choose **M4B Dashboard and APIs**, then select **Start Dashboard + API
(local-only)** or **Start Dashboard + API (web-exposed)**. Both run in the
background. Selecting a different mode restarts the dashboard with the new
binding. The Docker stacks keep running.

### Auto-Start

Enable auto-start so the dashboard launches when you open the interactive menu:

```bash
m4b dashboard enable
```

Disable with `m4b dashboard disable`.

## Accessing the Dashboard

Once started, the dashboard is available at:

```
http://localhost:8088
```

The overview reports the access mode from the API. Use
`m4b dashboard status` to see the running mode and selected port from the CLI. With web-exposed mode, open the printed localhost
URL on the host itself. On another device, substitute the host's reachable IP
address and keep the port.

The configured port lives at `m4b_dashboard.port` in `config/user-config.json`.

## API Authentication

- **Localhost requests**: No authentication required (when binding to `127.0.0.1`)
- **Web-exposed mode** (`0.0.0.0`): All API requests require authentication

### Browser (cookie-based)

When you open the dashboard in a browser while running web-exposed, you are
prompted for the API key on first visit. After validation, Money4Band sets an
`HttpOnly` session cookie (`m4b_token`) for subsequent requests.

Paste the key into the sign-in form. If you have an older bookmark with a key in
its query string, remove the query string before opening the bookmark.

For remote access, use an HTTPS reverse proxy that preserves the browser's
Host header. Configure Uvicorn to trust forwarding headers only from that proxy.
Keep the plain HTTP listener on a private interface.
Generate an API key on the host before connecting through the proxy.

### CLI / cURL (Bearer token)

For programmatic access use the `Authorization` header:

```bash
curl -H "Authorization: Bearer YOUR_KEY" http://localhost:8088/api/status
```

### Key management

```bash
# Show your API key
m4b dashboard show-key

# Regenerate the API key
m4b dashboard regenerate-key
```

After rotating the key through the CLI or menu, restart any running dashboard.
The previous key stays valid until restart. Use the same host and port when
restarting a background server.

### Auth endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/auth/login` | Validate key and set session cookie |
| `POST` | `/api/auth/logout` | Clear session cookie |

## API Endpoints

### Container Management

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/status` | Scoped container status, Docker availability, dashboard access mode and ownership warnings |
| `GET` | `/api/health` | Health check results for all containers |
| `GET` | `/api/stats` | CPU & memory usage per container |
| `POST` | `/api/action/{container}/{action}` | Start / stop / restart a container |
| `GET` | `/api/events` | SSE stream - live container status (5s poll) |

### Stack Operations

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/stack/start` | Start the full Docker Compose stack |
| `POST` | `/api/stack/stop` | Stop the running stack |
| `POST` | `/api/stack/restart` | Restart the stack |

### Configuration

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/config/dashboard` | Dashboard auto-start status, port, and running state |
| `PUT` | `/api/config/dashboard` | Update dashboard auto-start (`enabled`) and/or `port` |

### Portable backups and rollback

In **Portable backups**, create and download an archive from a stopped
installation. To restore, start the
dashboard in a fresh installation before setup, select the ZIP, and confirm.
Before setup, an exposed dashboard uses a temporary API key. Run
`m4b dashboard show-key` on the host if you need to retrieve it.
Restart the dashboard afterwards to load the restored settings and API key.
Review the setup and regenerate files before starting the stack. The archive
includes credentials, their key, and managed Docker volume data. The ZIP is not
encrypted as an archive; keep it private in encrypted storage. See
[portable backup security](security.md#portable-backup-security).
The ordinary config backup endpoints are unchanged.

An exposed dashboard requires its API key or a signed-in browser session for
backup and release actions. A local-only dashboard also accepts direct
loopback requests. The dashboard reads `capabilities.portable_backups` from
`GET /api/status` before loading the archive list. A conflict with
running containers, existing saved state, or an already present Docker volume
returns HTTP 409. Restore uses the ZIP as the request body.

| Method | Endpoint | Operation |
|--------|----------|-----------|
| `GET` | `/api/backups/portable` | List local portable archives |
| `POST` | `/api/backups/portable` | Create an archive and return its name and size |
| `GET` | `/api/backups/portable/{name}` | Download the archive as a ZIP |
| `POST` | `/api/backups/portable/restore` | Restore a ZIP sent as `application/zip` |

For rollback, choose **Roll back to release** in the dashboard or send
`{"version":"5.1.2"}` to `POST /api/update/apply` with the same dashboard access.
Check that the saved configuration works with the selected release and restart Money4Band
after the update applies.

### Everything else

The remaining routers cover apps, catalog, config, system, monitor, backups,
profiles, earnings, IP, notifications, update and security. They are generated
from the code, so read them at the OpenAPI page rather than from a table that
can drift:

```
http://localhost:8088/api/docs
```

## Architecture

```mermaid
flowchart LR
    Browser --> FastAPI["FastAPI Server\n(uvicorn)"]
    FastAPI --> CoreRoutes["5 Core Endpoints\n(status, health, stats,\naction, events)"]
    FastAPI --> Routers["13 API Routers\n(stack, config, apps,\nsystem, monitor, ...)"]
    CoreRoutes -->|"_run_docker()"| Docker["Docker Engine"]
    Routers -->|"_deps + domain modules"| Domain["Subpackages\n(docker, apps, core,\nnetwork, system)"]
    Domain --> Docker
    Domain --> Config["Config Files"]
    FastAPI --> Static["Static Assets\n(www/ + resources/)"]
```

The core endpoints (`/api/status`, `/api/health`, `/api/stats`, `/api/action`, `/api/events`) talk to Docker directly via subprocess calls. The 13 modular routers delegate to the same domain subpackages used by the CLI and interactive menu, ensuring consistent behavior across all interfaces.

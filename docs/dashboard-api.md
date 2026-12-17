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

# Auto-start with any command
m4b --dashboard true stack start
```

### From Interactive Menu

Choose **M4B Dashboard and APIs**, then select **Start Dashboard + API**
in foreground, background, or web-exposed mode. Use **Restart Dashboard + API**
to restart it.

### Auto-Start

Enable auto-start so the dashboard launches whenever you run any M4B command:

```bash
m4b dashboard enable
```

Disable with `m4b dashboard disable`.

## Accessing the Dashboard

Once started, the dashboard is available at:

```
http://localhost:8088
```

Use `m4b dashboard status` to see whether the background server is running
and which port it selected. With web-exposed mode, open the printed localhost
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
| `GET` | `/api/status` | Container status + Docker availability |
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

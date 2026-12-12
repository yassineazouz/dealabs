<div align="center">

# dealabs-mcp

**Local MCP server for hunting real prices on [Dealabs](https://www.dealabs.com) — zero account, zero API key.**

Decodes **true checkout prices** (`pay_now` vs rebates/store credits), indexes every seen deal in a **local SQLite memory**, tracks **price drops**, and fires **desktop or mobile alerts** via `ntfy.sh` & Discord.

[![Tests](https://github.com/yassineazouz/dealabs/actions/workflows/tests.yml/badge.svg)](https://github.com/yassineazouz/dealabs/actions/workflows/tests.yml)
[![Docker](https://github.com/yassineazouz/dealabs/actions/workflows/docker.yml/badge.svg)](https://github.com/yassineazouz/dealabs/actions/workflows/docker.yml)
[![Docker Hub](https://img.shields.io/docker/v/mihou9/dealabs-mcp?label=Docker%20Hub&logo=docker&sort=semver)](https://hub.docker.com/r/mihou9/dealabs-mcp)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-stdio%20%7C%20Streamable%20HTTP-000000)

</div>

---

## Why dealabs-mcp?

Dealabs lists only ~60 deals at a time and displays prices *after* deferred rebates or store credits. **dealabs-mcp** turns it into a searchable, price-aware assistant:

- **Real Checkout Price (`pay_now`)** — Automatically decodes rebates, loyalty credits, vouchers, and trade-ins from deal titles (`350€ via 50€ sur la carte` → `pay_now: 400€`, `later_credits: 50€`). `max_price` filters strictly on `pay_now`.
- **Local SQLite Memory & Price Intelligence** — Remembers every deal seen (1-year retention, no descriptions or usernames) to power `search_history`, `price_check` (min / median / max), and `get_price_drops`.
- **Alerts Anywhere** — Up to 10 editable/pausable alerts with deduplication. Delivers native desktop notifications (Linux `notify-send`, macOS `osascript`, Windows toast) or pushes to your phone/server via **ntfy.sh** & **Discord** (`DEALABS_MCP_NOTIFY_URL`).
- **Resilient & Polite by Design** — Strict `robots.txt`-compliant allowlist, 1 req / 2s pacing, 5–15 min cache, 10 min backoff on 403/429, automatic RSS & memory fallbacks, untrusted-text notice, and hidden voucher codes left untouched.

---

## Architecture

```mermaid
flowchart LR
    Client["MCP Client (Claude / IDE)"] -->|"stdio / Streamable HTTP"| Server["server.py (12 Tools & CLI)"]
    Server --> Service["service.py (Filters, Alerts, Fallbacks)"]
    Service --> Net["client.py + parsers.py (Page JSON / RSS)"]
    Service --> Price["pricing.py (pay_now & later_credits)"]
    Service --> Store["store.py (SQLite Memory & Alerts)"]
    Service --> Notify["notify.py (Desktop / ntfy / Discord)"]
    Net --> Dealabs["dealabs.com (Public Allowlist)"]
```

---

## Quick Start

### 1. Docker Hub *(zero install)*

```bash
# Run as Streamable HTTP server on http://localhost:8000/mcp (this machine only)
docker run -d --name dealabs-mcp -p 127.0.0.1:8000:8000 -v dealabs-data:/data \
  mihou9/dealabs-mcp:latest --transport streamable-http --host 0.0.0.0

# Or run over stdio directly
docker run -i --rm -v dealabs-data:/data mihou9/dealabs-mcp:latest

# Background collector + mobile alerts (ntfy.sh or Discord webhook)
docker run -d --name dealabs-collector --restart unless-stopped \
  -e DEALABS_MCP_NOTIFY_URL=https://ntfy.sh/your-topic \
  -v dealabs-data:/data mihou9/dealabs-mcp:latest collect --every 15m playstation high-tech
```

### 2. Local CLI with [uv](https://docs.astral.sh/uv/)

```bash
uv run dealabs-mcp                                    # stdio MCP server (default)
uv run dealabs-mcp --transport streamable-http        # Streamable HTTP on http://127.0.0.1:8000/mcp
uv run dealabs-mcp collect --every 15m playstation    # Feed local memory & check alerts
```

> [!WARNING]
> The HTTP server has no authentication: anyone who can reach the port can read your alerts and
> change them. Keep it on `127.0.0.1`. It only accepts requests addressed to `localhost`; to reach it
> under another name, e.g. through an authenticating reverse proxy, add `--allow-host NAME`.

**Connect with Claude Code CLI:**
```bash
claude mcp add --transport http dealabs http://localhost:8000/mcp
```

<details>
<summary><strong>MCP client config (Claude Desktop / Cursor / <code>.mcp.json</code>)</strong></summary>

```json
{
  "mcpServers": {
    "dealabs": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "-v", "dealabs-data:/data", "mihou9/dealabs-mcp:latest"]
    }
  }
}
```

</details>

---

## MCP Tools

| Tool | Key Parameters | Description |
|---|---|---|
| **`get_latest_deals`** / **`get_trending_deals`** / **`get_group_deals`** | `group`, `limit` | Browse live deals & vouchers (automatic RSS fallback). |
| **`get_deal`** | `url` *(URL, path, or ID)* | Full deal details + description (falls back to local memory if Dealabs fails). |
| **`find_deals`** | `query`, `group`, `max_price`, `merchant`, `min_temperature`, `kind`, `exclude` | Filter live deals + recent memory, hottest first (expired excluded). |
| **`search_history`** | `query`, `group`, `max_price`, `merchant`, `kind`, `days` | Search past deals & recorded price changes in local memory. |
| **`price_check`** | `query`, `price`, `group`, `merchant`, `exclude`, `days` | Compare a checkout price against past `pay_now` min / median / max. |
| **`get_price_drops`** | `query`, `group`, `merchant`, `days`, `limit` | Active deals in memory whose price dropped since first seen. |
| **`create_alert`** / **`update_alert`** | `name`, `query`, `group`, `max_price`, `merchant`, `kind`, `paused`, `clear` | Create, edit, pause, or resume alerts (up to 10; each deal notified once). |
| **`list_alerts`** / **`delete_alert`** | `alert_id` | Inspect alerts with their latest matches, or delete an alert. |

---

## Configuration

| Environment Variable | Default | Description |
|---|---|---|
| `DEALABS_MCP_DB` | `~/.local/share/dealabs-mcp/deals.db` (`/data/deals.db` in Docker) | Path to the SQLite memory & alerts database |
| `DEALABS_MCP_NOTIFY_URL` | *(unset → local desktop)* | [ntfy.sh](https://ntfy.sh) topic URL or Discord webhook URL |
| `DEALABS_MCP_TRANSPORT` | `stdio` | Transport: `stdio` or `streamable-http` |
| `DEALABS_MCP_HOST` / `DEALABS_MCP_PORT` | `127.0.0.1` / `8000` | Bind host and port for `streamable-http` |
| `DEALABS_MCP_ALLOWED_HOSTS` | *(none)* | Comma-separated host names accepted besides `localhost` (`--allow-host`) |

---

## Project Structure & Development

```text
src/dealabs_mcp/
├── server.py     # MCP tools (stdio) & `collect --every` CLI
├── service.py    # Filtering, alerts, price checks & RSS/memory fallbacks
├── client.py     # Allowlisted HTTP client, cache, pacing & backoff
├── parsers.py    # Embedded page JSON & RSS parsers
├── pricing.py    # Real checkout price (pay_now) & later_credits estimator
├── store.py      # SQLite memory, price history & alerts
└── notify.py     # Desktop (Linux/macOS/Windows) & webhook (ntfy/Discord)
tests/            # 285 unit & integration tests (pytest)
```

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

---

*Unofficial project for personal use. Dealabs' terms forbid redistributing its content without permission.*

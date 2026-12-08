# dealabs-mcp

**Hunt real prices on [Dealabs](https://www.dealabs.com) straight from your AI assistant.**  
Local [MCP](https://modelcontextprotocol.io) server with checkout price decoding, SQLite price memory, and live alerts. Zero API key. Zero account.

## Quickstart

**With Docker** (ready to run):
```bash
# MCP server (stdio)
docker run -i --rm -v dealabs-data:/data mihou9/dealabs-mcp:latest

# Background collector + mobile alerts (ntfy.sh or Discord webhook)
docker run -d --name dealabs-collector --restart unless-stopped \
  -e DEALABS_MCP_NOTIFY_URL=https://ntfy.sh/your-topic \
  -v dealabs-data:/data mihou9/dealabs-mcp:latest collect --every 15m playstation high-tech
```

**Locally with [uv](https://docs.astral.sh/uv/):**
```bash
uv run dealabs-mcp                                    # MCP server (or approve .mcp.json in Claude)
uv run dealabs-mcp collect --every 15m playstation    # Feed memory & trigger alerts
```

## Tools

| Tool | Purpose |
|---|---|
| `get_latest_deals` / `get_trending_deals` / `get_group_deals` | Browse live deals & vouchers (with RSS fallback) |
| `get_deal` | Full deal details from URL, path, or ID (falls back to memory if unreachable) |
| `find_deals` | Filter live + recent memory by query, group, `max_price`, merchant, temperature, `kind`, `exclude` |
| `search_history` | Search past deals & recorded price changes in local memory |
| `price_check` | Judge a price against past `pay_now` min / median / max |
| `get_price_drops` | Active deals in memory whose price just dropped |
| `create_alert` / `update_alert` / `list_alerts` / `delete_alert` | Manage up to 10 alerts (edit, pause, resume, notify once) |

## Why it hits different

- **Real checkout price (`pay_now`):** Dealabs displays prices *after* rebates and store credits. `350€ (via 50€ sur la carte)` is decoded as `pay_now: 400€` + `later_credits: 50€`. `max_price` filters strictly on `pay_now`.
- **Local memory:** Every deal seen is indexed in SQLite (`~/.local/share/dealabs-mcp/deals.db`, 1-year retention). No descriptions or usernames stored.
- **Alerts anywhere:** Desktop notifications by default (Linux `notify-send`, macOS `osascript`, Windows toast), or phone/Discord via `DEALABS_MCP_NOTIFY_URL`.
- **Polite & safe by design:** Strict public-page allowlist (`robots.txt`-compliant), 1 req / 2s rate limit, 5–15 min cache, 10 min backoff on 403/429, user text flagged untrusted, hidden voucher codes never leaked.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `DEALABS_MCP_DB` | `~/.local/share/dealabs-mcp/deals.db` (`/data/deals.db` in Docker) | SQLite database path |
| `DEALABS_MCP_NOTIFY_URL` | *(unset → desktop)* | [ntfy.sh](https://ntfy.sh) topic URL or Discord webhook |

## Develop

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

*Unofficial tool for personal use. Do not redistribute Dealabs content without permission.*

# dealabs

A local [MCP](https://modelcontextprotocol.io) server for browsing deals on
[Dealabs](https://www.dealabs.com). It needs no account or API key. Unofficial, for personal use.

## Use it

Install [uv](https://docs.astral.sh/uv/), then start `claude` in this folder and approve the
`dealabs` server; [.mcp.json](.mcp.json) starts it.

| Tool | What it does |
|---|---|
| `get_latest_deals` | Newest deals and vouchers |
| `get_trending_deals` | Deals trending now |
| `get_group_deals` | Deals in a group, such as `high-tech` or `playstation` |
| `get_deal` | One deal's full details |
| `find_deals` | Filter by words, price, merchant or temperature |
| `search_history` | Past deals and their prices, from local memory |
| `price_check` | Compare a price against past deals (min, median, max) |
| `get_price_drops` | Active deals in memory whose price dropped |
| `create_alert`, `list_alerts`, `delete_alert` | Desktop notifications for new deals |
| `update_alert` | Change, pause or resume an alert |

`find_deals` covers the latest and trending deals (about 60), or the first page of a group, plus
deals seen in the last 7 days. It is not a full Dealabs search.

## Real price

Dealabs shows prices after refunds and store credit that come later. A console at 350€ "via 50€ sur
la carte" costs 400€ at checkout. Each deal therefore has `pay_now`, the amount due now, and
`later_credits`, what comes back. Both are estimated from the title; `pay_now` is empty when the
title gives no amount. `max_price` filters on `pay_now` and leaves out deals where it is empty.

## Memory

Every deal the server sees is saved in a SQLite file on this machine,
`~/.local/share/dealabs-mcp/deals.db` (set `DEALABS_MCP_DB` to move it). It holds titles, prices,
merchants and links, not descriptions or usernames, and forgets deals not seen for a year. Delete
the file to start over.

The memory only grows when Dealabs is read. To feed it, run this now and then, with any groups you
follow:

```bash
uv run dealabs-mcp collect playstation smartwatch
```

## Alerts

Ask Claude for an alert, such as "tell me when a 27-inch OLED monitor drops below €280". Each
`collect` run then looks for new matching deals and sends a notification:

- **Desktop** by default: `notify-send` on Linux, `osascript` on macOS, toast on Windows.
- **Phone / webhook**: set `DEALABS_MCP_NOTIFY_URL` to an [ntfy.sh](https://ntfy.sh) topic
  (`https://ntfy.sh/your-topic`) or a Discord webhook URL. This also works inside Docker.

Each deal is announced once per alert. Leave `collect` running on a timer for this to be useful:

```bash
uv run dealabs-mcp collect --every 15m playstation smartwatch
```

An alert watches the latest and trending deals, or one group if you name it. There can be 10.

Ask Claude to change an alert, or to pause it while you are away. A changed or resumed alert does
not announce the deals that match it already, nor those that appeared while it was paused.

## How it works

`server.py` (tools) → `service.py` (filters, RSS fallback) → `client.py` (network), `parsers.py`
(data), `pricing.py` (real price), `store.py` (memory and alerts) and `notify.py` (notifications).

- Deals come from the JSON in Dealabs' public pages, which is undocumented and may change. If a
  list can't be read, the server uses the RSS feed, which has fewer fields.
- `client.py` only opens an allowlist of public pages that robots.txt does not block for general
  user agents. It sends at most one request every 2 seconds, caches lists for 5 minutes and deals
  for 15, and stops for at least 10 minutes after a 403 or 429.
- Deal text is written by Dealabs users, so it is marked as untrusted. Usernames and voucher codes
  that Dealabs hides are left out.

Dealabs' terms forbid redistributing its content without permission: ask before publishing this.

## Docker

Build the image:

```bash
docker build -t dealabs-mcp .
```

Run the MCP server over stdio (with a named volume for local memory):

```bash
docker run -i --rm -v dealabs-data:/data dealabs-mcp
```

Or run the collector on a timer in the background:

```bash
docker run -d --name dealabs-collector --restart unless-stopped \
  -e DEALABS_MCP_NOTIFY_URL=https://ntfy.sh/your-topic \
  -v dealabs-data:/data mihou9/dealabs-mcp:latest collect --every 15m playstation smartwatch
```

## Develop

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

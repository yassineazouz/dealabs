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

`find_deals` covers the latest and trending deals (about 60), or the first page of a group. It is
not a full Dealabs search.

## How it works

`server.py` (tools) → `service.py` (filters, RSS fallback) → `client.py` (network) and
`parsers.py` (data).

- Deals come from the JSON in Dealabs' public pages, which is undocumented and may change. If a
  list can't be read, the server uses the RSS feed, which has fewer fields.
- `client.py` only opens an allowlist of public pages that robots.txt does not block for general
  user agents. It sends at most one request every 2 seconds, caches lists for 5 minutes and deals
  for 15, and stops for at least 10 minutes after a 403 or 429.
- Deal text is written by Dealabs users, so it is marked as untrusted. Usernames and voucher codes
  that Dealabs hides are left out.

Dealabs' terms forbid redistributing its content without permission: ask before publishing this.

## Develop

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

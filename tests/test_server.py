import argparse

import httpx
import pytest
from mcp import Client
from samples import deal_page, listing, thread

from dealabs_mcp.models import Criteria
from dealabs_mcp.server import (
    build_parser,
    collect,
    create_server,
    parse_interval,
    transport_security,
)

pytestmark = pytest.mark.anyio

URL = "https://www.dealabs.com/bons-plans/slug-1"


async def test_tools_say_what_they_change(dealabs):
    async with Client(create_server(dealabs.client)) as client:
        tools = (await client.list_tools()).tools
    assert {tool.name for tool in tools} == {
        "get_latest_deals",
        "get_trending_deals",
        "get_group_deals",
        "get_deal",
        "find_deals",
        "search_history",
        "price_check",
        "get_price_drops",
        "create_alert",
        "update_alert",
        "list_alerts",
        "delete_alert",
    }
    assert all(tool.description for tool in tools)
    assert {tool.name for tool in tools if not tool.annotations.read_only_hint} == {
        "create_alert",
        "update_alert",
        "delete_alert",
    }
    assert [tool.name for tool in tools if tool.annotations.destructive_hint] == ["delete_alert"]


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_latest_deals", {}),
        ("get_trending_deals", {"limit": 5}),
        ("get_group_deals", {"group": "high-tech"}),
        ("find_deals", {"query": "clavier", "max_price": 80}),
    ],
)
async def test_list_tools_return_deals(dealabs, tool, arguments):
    for path in ("/tous", "/tendance", "/groupe/high-tech"):
        dealabs.pages[path] = listing(thread(1, "Clavier"))
    async with Client(create_server(dealabs.client)) as client:
        result = await client.call_tool(tool, arguments)
    assert not result.is_error
    assert [deal["url"] for deal in result.structured_content["deals"]] == [URL]
    assert result.structured_content["deals"][0]["pay_now"] == 75


async def test_get_deal(dealabs):
    dealabs.pages["/bons-plans/slug-1"] = deal_page(thread(1, "Clavier"))
    async with Client(create_server(dealabs.client)) as client:
        result = await client.call_tool("get_deal", {"url": URL})
    assert result.structured_content["title"] == "Clavier"


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        ("get_latest_deals", {}, "refused the request (HTTP 403)"),
        ("get_group_deals", {"group": "nope"}, "no group 'nope'"),
        ("get_deal", {"url": "https://evil.example/"}, "Expected a Dealabs deal URL"),
        ("get_latest_deals", {"limit": 1000}, "30"),
    ],
)
async def test_errors_are_readable(dealabs, tool, arguments, message):
    dealabs.pages["/tous"] = httpx.Response(403)
    async with Client(create_server(dealabs.client)) as client:
        result = await client.call_tool(tool, arguments)
    assert result.is_error
    assert message in result.content[0].text


async def test_search_history(dealabs, store):
    dealabs.pages["/tous"] = listing(thread(1, "Clavier"))
    async with Client(create_server(dealabs.client, store)) as client:
        await client.call_tool("get_latest_deals", {})
        result = await client.call_tool("search_history", {"query": "clavier"})
    [deal] = result.structured_content["deals"]
    assert deal["url"] == URL
    assert [point["price"] for point in deal["price_history"]] == [75]


async def test_price_check_tool(dealabs, store):
    dealabs.pages["/tous"] = listing(
        thread(1, "Clavier mécanique", price=60),
        thread(2, "Clavier mécanique Pro", price=90),
    )
    async with Client(create_server(dealabs.client, store)) as client:
        await client.call_tool("get_latest_deals", {})
        result = await client.call_tool("price_check", {"query": "clavier", "price": 55})
    assert not result.is_error
    data = result.structured_content
    assert (data["sample_size"], data["min_price"], data["median_price"], data["max_price"]) == (
        2,
        60,
        75,
        90,
    )
    assert data["cheaper_count"] == 0
    assert data["lowest"]["id"] == "1"
    assert "beats the lowest" in data["note"]


async def test_get_price_drops_tool(dealabs, store):
    dealabs.pages["/tous"] = listing(thread(1, "Clavier", price=100))
    async with Client(create_server(dealabs.client, store)) as client:
        await client.call_tool("get_latest_deals", {})
        dealabs.now += 3600
        dealabs.pages["/tous"] = listing(thread(1, "Clavier", price=75))
        await client.call_tool("get_latest_deals", {})
        result = await client.call_tool("get_price_drops", {})
    assert not result.is_error
    [drop] = result.structured_content["drops"]
    assert (
        drop["previous_price"],
        drop["current_price"],
        drop["drop_euros"],
        drop["drop_percent"],
    ) == (
        100,
        75,
        25,
        25.0,
    )


async def test_recalled_deals_fit_the_output_of_find_deals(dealabs, store):
    dealabs.pages["/tous"] = dealabs.pages["/tendance"] = listing(thread(1, "Clavier"))
    async with Client(create_server(dealabs.client, store)) as client:
        await client.call_tool("get_latest_deals", {})
        dealabs.now += 3600
        dealabs.pages["/tous"] = dealabs.pages["/tendance"] = listing(thread(2, "Souris"))
        result = await client.call_tool("find_deals", {"query": "clavier"})
    [deal] = result.structured_content["deals"]
    assert deal["last_seen"]
    assert "price_history" not in deal


async def test_collect_command(dealabs, store, capsys):
    dealabs.pages["/tous"] = dealabs.pages["/tendance"] = listing(thread(1, "Clavier"))
    assert await collect([], dealabs.client, store) == 0
    assert "holds 1 deals" in capsys.readouterr().out


async def test_collect_command_fails_loudly(dealabs, store, capsys):
    assert await collect(["nope"], dealabs.client, store) == 1
    assert "no group 'nope'" in capsys.readouterr().err


async def test_collect_command_fails_when_memory_is_broken(dealabs, store, capsys):
    dealabs.pages["/tous"] = dealabs.pages["/tendance"] = listing(thread(1, "Clavier"))
    store.path.parent.mkdir()
    store.path.write_text("this is not a database" * 100)
    assert await collect([], dealabs.client, store) == 1
    assert "unavailable" in capsys.readouterr().err


async def test_alert_tools(dealabs, store):
    dealabs.pages["/tous"] = dealabs.pages["/tendance"] = listing(thread(1, "Clavier"))
    async with Client(create_server(dealabs.client, store)) as client:
        created = await client.call_tool("create_alert", {"name": "Claviers", "query": "clavier"})
        assert not created.is_error
        assert [deal["id"] for deal in created.structured_content["deals"]] == ["1"]
        assert "untrusted" in created.structured_content["content_notice"]
        alert_id = created.structured_content["alert"]["id"]

        listed = (await client.call_tool("list_alerts", {})).structured_content
        assert [alert["name"] for alert in listed["alerts"]] == ["Claviers"]
        assert [deal["id"] for deal in listed["alerts"][0]["deals"]] == ["1"]

        paused = await client.call_tool(
            "update_alert", {"alert_id": alert_id, "paused": True, "clear": ["exclude"]}
        )
        assert paused.structured_content["alert"]["paused"] is True
        wrong = await client.call_tool("update_alert", {"alert_id": alert_id, "clear": ["x"]})
        assert wrong.is_error

        deleted = await client.call_tool("delete_alert", {"alert_id": alert_id})
        assert deleted.structured_content["alerts"] == []
        again = await client.call_tool("delete_alert", {"alert_id": alert_id})
        assert again.is_error and "no alert" in again.content[0].text

        useless = await client.call_tool("create_alert", {"name": "Tout", "max_price": 5})
        assert useless.is_error and "needs a query" in useless.content[0].text


async def test_collect_command_notifies(dealabs, store):
    dealabs.pages["/tous"] = dealabs.pages["/tendance"] = listing(thread(1, "Souris"))
    store.add_alert("Souris", Criteria(query="souris"), dealabs.date)
    shown = []
    assert await collect([], dealabs.client, store, lambda *message: shown.append(message)) == 0
    assert [title for title, _ in shown] == ["Dealabs : Souris"]


@pytest.mark.parametrize(
    ("text", "seconds"), [("5m", 300), ("15m", 900), ("1h", 3600), ("2H", 7200)]
)
def test_parse_interval(text, seconds):
    assert parse_interval(text) == seconds


@pytest.mark.parametrize("text", ["", "4m", "0h", "15", "10s", "1h30m"])
def test_bad_interval(text):
    with pytest.raises(argparse.ArgumentTypeError):
        parse_interval(text)


async def test_collect_every_repeats_until_stopped(dealabs, store, capsys):
    dealabs.pages["/tous"] = dealabs.pages["/tendance"] = listing(thread(1, "Souris"))
    store.add_alert("Claviers", Criteria(query="clavier"), dealabs.date)
    shown = []
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 1:
            dealabs.now += seconds
            dealabs.pages["/tous"] = listing(thread(1, "Souris"), thread(2, "Clavier"))
            return
        raise KeyboardInterrupt

    code = await collect(
        [], dealabs.client, store, lambda *msg: shown.append(msg), every=900, sleep=sleep
    )
    assert code == 0
    assert waits == [900, 900]
    assert [title for title, _ in shown] == ["Dealabs : Claviers"]
    assert capsys.readouterr().out.count("holds") == 2


async def test_collect_every_keeps_going_after_errors(dealabs, store, capsys):
    dealabs.pages["/tous"] = httpx.Response(500)
    dealabs.pages["/tendance"] = listing(thread(1, "Souris"))
    runs = 0

    async def sleep(seconds):
        nonlocal runs
        runs += 1
        if runs == 1:
            dealabs.now += seconds
            dealabs.pages["/tous"] = listing(thread(1, "Souris"))
            return
        raise KeyboardInterrupt

    assert await collect([], dealabs.client, store, every=900, sleep=sleep) == 0
    captured = capsys.readouterr()
    assert "HTTP 500" in captured.err
    assert "holds 1 deals" in captured.out


def test_cli_transport_options(monkeypatch):
    monkeypatch.delenv("DEALABS_MCP_TRANSPORT", raising=False)
    monkeypatch.delenv("DEALABS_MCP_HOST", raising=False)
    monkeypatch.delenv("DEALABS_MCP_PORT", raising=False)
    args = build_parser().parse_args([])
    assert (args.transport, args.host, args.port, args.path) == ("stdio", "127.0.0.1", 8000, "/mcp")

    args = build_parser().parse_args(
        ["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9000", "--path", "/api"]
    )
    assert (args.transport, args.host, args.port, args.path) == (
        "streamable-http",
        "0.0.0.0",
        9000,
        "/api",
    )

    monkeypatch.setenv("DEALABS_MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("DEALABS_MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("DEALABS_MCP_PORT", "8080")
    monkeypatch.setenv("DEALABS_MCP_ALLOWED_HOSTS", "nas.local,proxy.example")
    args = build_parser().parse_args(["--allow-host", "other.example"])
    assert (args.transport, args.host, args.port) == ("streamable-http", "0.0.0.0", 8080)
    assert args.allow_host == ["nas.local", "proxy.example", "other.example"]


def test_streamable_http_serves_mcp(dealabs, store):
    from starlette.testclient import TestClient

    app = create_server(dealabs.client, store).streamable_http_app(
        streamable_http_path="/mcp", host="0.0.0.0", transport_security=transport_security([])
    )
    with TestClient(app, base_url="http://localhost:8000") as client:
        response = client.post(
            "/mcp",
            headers={"Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0.1"},
                },
            },
        )
    assert response.status_code == 200
    assert "dealabs" in response.text


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0.1"},
    },
}


@pytest.mark.parametrize(
    ("host", "origin", "status"),
    [
        ("localhost:8000", None, 200),
        ("127.0.0.1:8000", "http://localhost:3000", 200),
        ("[::1]", None, 200),
        ("nas.local:8000", None, 200),
        ("evil.example", None, 421),  # DNS rebinding: a web page reaching the server by name
        ("evil.example:8000", None, 421),
        ("localhost:8000", "https://evil.example", 403),
    ],
)
def test_streamable_http_only_answers_its_own_names(dealabs, store, host, origin, status):
    """Even bound to 0.0.0.0, as in Docker."""
    from starlette.testclient import TestClient

    app = create_server(dealabs.client, store).streamable_http_app(
        streamable_http_path="/mcp",
        host="0.0.0.0",
        transport_security=transport_security(["nas.local", " "]),
    )
    headers = {"Accept": "application/json, text/event-stream", "Host": host}
    if origin:
        headers["Origin"] = origin
    with TestClient(app) as client:
        response = client.post("/mcp", headers=headers, json=INITIALIZE)
    assert response.status_code == status

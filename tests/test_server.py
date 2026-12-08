import httpx
import pytest
from mcp import Client
from samples import deal_page, listing, thread

from dealabs_mcp.models import Criteria
from dealabs_mcp.server import collect, create_server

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

import httpx
import pytest
from mcp import Client
from samples import deal_page, listing, thread

from dealabs_mcp.server import create_server

pytestmark = pytest.mark.anyio

URL = "https://www.dealabs.com/bons-plans/slug-1"


async def test_tools_are_listed_as_read_only(dealabs):
    async with Client(create_server(dealabs.client)) as client:
        tools = (await client.list_tools()).tools
    assert {tool.name for tool in tools} == {
        "get_latest_deals",
        "get_trending_deals",
        "get_group_deals",
        "get_deal",
        "find_deals",
    }
    assert all(tool.annotations.read_only_hint and tool.description for tool in tools)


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

import httpx
import pytest
from samples import deal_page, listing, rss, rss_item, thread

from dealabs_mcp.errors import Blocked, InvalidInput, NotFound, ParseError
from dealabs_mcp.service import DealabsService, group_slug

pytestmark = pytest.mark.anyio


@pytest.fixture
def service(dealabs):
    dealabs.pages["/tous"] = listing(
        thread(1, "Téléviseur OLED", price=900, temperature=50),
        thread(2, "Casque audio", price=40, temperature=300, merchant={"merchantName": "Fnac"}),
        thread(3, "Casque expiré", price=10, isExpired=True),
        thread(4, "Casque sans prix", price=None, temperature=-5),
    )
    dealabs.pages["/tendance"] = listing(
        thread(2, "Casque audio", price=40, temperature=300, merchant={"merchantName": "Fnac"}),
        thread(5, "Ford miniature", price=5, temperature=120),
    )
    return DealabsService(dealabs.client)


def ids(result):
    return [deal.id for deal in result.deals]


async def test_lists_keep_dealabs_order_and_limit(service):
    result = await service.latest(2)
    assert ids(result) == ["1", "2"]
    assert (result.source, result.note) == ("page", None)
    assert ids(await service.trending(30)) == ["2", "5"]


async def test_rss_fallback(service, dealabs):
    dealabs.pages.update({"/tous": "", "/rss/tous": rss(rss_item("TV"))})
    result = await service.latest(10)
    assert (ids(result), result.source) == (["1"], "rss")
    assert "RSS" in result.note


async def test_no_rss_request_after_a_refusal(service, dealabs):
    dealabs.pages["/tous"] = httpx.Response(403)
    with pytest.raises(Blocked):
        await service.latest(10)
    assert dealabs.paths == ["/tous"]


async def test_group(service, dealabs):
    dealabs.pages["/groupe/high-tech"] = listing(thread(9, "x"))
    assert ids(await service.group("High Tech", 10)) == ["9"]
    with pytest.raises(NotFound, match="no group 'nope'"):
        await service.group("nope", 10)


async def test_unreadable_group_without_feed_is_not_reported_as_missing(service, dealabs):
    dealabs.pages["/groupe/ps5"] = "<html></html>"
    with pytest.raises(ParseError):
        await service.group("ps5", 10)


async def test_deal(service, dealabs):
    dealabs.pages["/bons-plans/slug-1"] = deal_page(thread(1, "x"))
    assert (await service.deal("https://www.dealabs.com/bons-plans/slug-1?a=b")).id == "1"
    with pytest.raises(InvalidInput):
        await service.deal("https://evil.example/bons-plans/slug-1")


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, ["2", "5", "1", "4"]),
        ({"query": "casque"}, ["2", "4"]),
        ({"query": "TELE oled"}, ["1"]),
        ({"query": "or"}, []),
        ({"query": "c++ ("}, []),
        ({"max_price": 40}, ["2", "5"]),
        ({"merchant": "fnac"}, ["2"]),
        ({"min_temperature": 120}, ["2", "5"]),
        ({"query": "casque", "max_price": 39}, []),
        ({"limit": 1}, ["2"]),
    ],
)
async def test_find(service, filters, expected):
    result = await service.find(**filters)
    assert ids(result) == expected
    assert "Searched 5 deals" in result.note


async def test_find_in_group_only_fetches_the_group(service, dealabs):
    dealabs.pages["/groupe/playstation"] = listing(thread(9, "Manette"))
    assert ids(await service.find(query="manette", group="playstation")) == ["9"]
    assert dealabs.paths == ["/groupe/playstation"]


async def test_find_with_mixed_sources(service, dealabs):
    dealabs.pages.update({"/tous": "", "/rss/tous": rss(rss_item("TV"))})
    result = await service.find()
    assert result.source == "mixed"
    assert "RSS" in result.note
    assert ids(result) == ["2", "5", "1"]  # no temperature sorts last


@pytest.mark.parametrize(
    ("group", "slug"),
    [
        ("High-Tech", "high-tech"),
        ("Épicerie & Courses", "epicerie-courses"),
        ("https://www.dealabs.com/groupe/tv-4k/", "tv-4k"),
        ("../graphql", "graphql"),
    ],
)
async def test_group_slug(group, slug):
    assert group_slug(group) == slug


@pytest.mark.parametrize("group", ["", " / ", "a" * 100])
async def test_bad_group(group):
    with pytest.raises(InvalidInput):
        group_slug(group)

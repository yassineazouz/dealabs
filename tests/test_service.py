import httpx
import pytest
from samples import deal_page, listing, rss, rss_item, thread

from dealabs_mcp.errors import Blocked, InvalidInput, NotFound, ParseError, StoreError
from dealabs_mcp.service import DealabsService, group_slug

pytestmark = pytest.mark.anyio


@pytest.fixture
def service(dealabs, store):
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
    return DealabsService(dealabs.client, store)


def no_alert(title, body):
    raise AssertionError("unexpected notification")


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
        ({"query": "belle"}, []),  # only in the summary, which memory does not keep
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
    assert "Searched 5 live deals" in result.note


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
        ("https://www.dealabs.com/groupe/playstation?sortBy=new", "playstation"),
        ("https://www.dealabs.com/groupe/jeux-video/#top", "jeux-video"),
        ("../graphql", "graphql"),
    ],
)
async def test_group_slug(group, slug):
    assert group_slug(group) == slug


@pytest.mark.parametrize("group", ["", " / ", "a" * 100])
async def test_bad_group(group):
    with pytest.raises(InvalidInput):
        group_slug(group)


async def test_max_price_is_what_must_be_paid_now(service, dealabs):
    dealabs.pages["/groupe/jeux"] = listing(
        thread(1, "Jeu A (via 30€ sur la carte)", price=20),
        thread(2, "Jeu B", price=30, shipping={"isFree": False, "price": 5}),
        thread(3, "Jeu C (via avantage carte)", price=40),
        thread(4, "Jeu D", price=40),
    )
    result = await service.find(group="jeux", max_price=40)
    assert set(ids(result)) == {"2", "4"}  # C costs more than 40€, by an unknown amount


# --- memory ---

DAY = 24 * 3600


async def test_everything_listed_is_remembered(service, dealabs, store):
    dealabs.pages["/groupe/playstation"] = listing(thread(9, "Manette"))
    dealabs.pages["/bons-plans/slug-8"] = deal_page(thread(8, "Page"))
    await service.latest(1)
    await service.trending(1)
    await service.group("playstation", 1)
    await service.deal("https://www.dealabs.com/bons-plans/slug-8")
    remembered = store.search(dealabs.date.replace(year=2000))
    assert {deal.id for deal in remembered} == {"1", "2", "3", "4", "5", "8", "9"}


async def test_find_recalls_deals_that_left_the_lists(service, dealabs):
    await service.latest(1)
    dealabs.now += DAY
    dealabs.pages["/tous"] = dealabs.pages["/tendance"] = listing(thread(6, "Casque neuf"))
    result = await service.find(query="casque")
    assert ids(result) == ["2", "6", "4"]  # 3 had expired
    assert [deal.last_seen is not None for deal in result.deals] == [True, False, True]
    assert "remembered from the last 7 days" in result.note
    assert "get_deal" in result.note

    result = await service.find(query="casque", memory_days=0)
    assert ids(result) == ["6"]
    assert "remember" not in result.note


async def test_find_forgets_old_and_ended_deals(service, dealabs):
    end = int(dealabs.date.timestamp()) + DAY
    dealabs.pages["/tous"] = listing(
        thread(10, "Lampe", endDate={"timestamp": end}), thread(11, "Lampe", endDate=None)
    )
    await service.latest(1)
    dealabs.pages["/tous"] = listing(thread(1, "x"))
    dealabs.now += 2 * DAY
    assert ids(await service.find(query="lampe")) == ["11"]
    dealabs.now += 6 * DAY
    assert ids(await service.find(query="lampe")) == []


async def test_live_deal_replaces_the_remembered_one(service, dealabs):
    await service.latest(1)
    dealabs.now += DAY
    dealabs.pages["/tous"] = listing(thread(2, "Casque audio", isExpired=True))
    dealabs.pages["/tendance"] = listing(thread(5, "x"))
    assert ids(await service.find(query="audio")) == []


async def test_find_in_group_only_recalls_that_group(service, dealabs):
    await service.latest(1)
    dealabs.pages["/groupe/audio"] = listing(thread(20, "Casque A"))
    await service.group("audio", 1)
    dealabs.now += DAY
    dealabs.pages["/groupe/audio"] = listing(thread(21, "Casque B"))
    assert set(ids(await service.find(query="casque", group="Audio"))) == {"20", "21"}


async def test_deleted_deal_is_not_recalled(service, dealabs):
    await service.latest(1)
    with pytest.raises(NotFound):
        await service.deal("https://www.dealabs.com/bons-plans/slug-2")
    dealabs.now += DAY
    dealabs.pages["/tous"] = dealabs.pages["/tendance"] = listing(thread(6, "x"))
    assert ids(await service.find(query="casque")) == ["4"]


@pytest.mark.parametrize("failure", [httpx.Response(403), httpx.Response(500), "<html></html>"])
async def test_deal_falls_back_to_memory_when_dealabs_fails(service, dealabs, failure):
    await service.latest(1)
    dealabs.pages["/bons-plans/a-2"] = failure
    recalled = await service.deal("2")
    assert (recalled.id, recalled.title, recalled.price) == ("2", "Casque audio", 40)
    assert recalled.last_seen is not None
    assert recalled.description is None
    assert "local memory" in recalled.note


async def test_deal_by_id_follows_the_redirect(service, dealabs):
    await service.latest(1)
    dealabs.pages["/bons-plans/a-2"] = httpx.Response(
        301, headers={"location": "https://www.dealabs.com/bons-plans/casque-audio-2"}
    )
    dealabs.pages["/bons-plans/casque-audio-2"] = deal_page(thread(2, "Casque audio"))
    dealabs.pages["/bons-plans/2"] = httpx.Response(410)  # what Dealabs answers
    assert (await service.deal("2")).id == "2"
    assert "2" in ids(await service.find(query="casque"))  # not marked expired


async def test_deal_still_fails_when_not_in_memory(service, dealabs):
    dealabs.pages["/bons-plans/a-999"] = httpx.Response(500)
    with pytest.raises(Exception, match="HTTP 500"):
        await service.deal("999")


async def test_history_has_expired_deals_and_price_changes(service, dealabs):
    await service.latest(1)
    dealabs.now += DAY
    dealabs.pages["/tous"] = listing(thread(2, "Casque audio", price=30))
    await service.latest(1)
    result = await service.history(query="casque")
    assert set(ids(result)) == {"2", "3", "4"}
    [deal] = [deal for deal in result.deals if deal.id == "2"]
    assert [point.price for point in deal.price_history] == [40, 30]
    assert deal.price == 30
    assert "3 matches" in result.note
    assert "since 2026-12-07" in result.note
    assert dealabs.paths == ["/tous", "/tous"]
    assert ids(await service.history(query="casque", max_price=10)) == ["3"]


async def test_history_sorts_rss_dates_without_time_zone(service, dealabs):
    item = rss_item("TV", "https://www.dealabs.com/bons-plans/slug-7").replace("+0100", "-0000")
    dealabs.pages.update({"/tous": "", "/rss/tous": rss(item)})
    await service.latest(1)
    await service.trending(1)
    assert set(ids(await service.history())) == {"2", "5", "7"}


async def test_empty_history(service):
    result = await service.history()
    assert result.deals == []
    assert "empty" in result.note


async def test_price_check_uses_pay_now_and_excludes_accessories(service, dealabs):
    dealabs.pages["/tous"] = listing(
        thread(1, "Console PS5 (via 50€ sur la carte)", price=350),  # pay_now = 400
        thread(2, "Console PS5 Slim", price=450),  # pay_now = 450
        thread(3, "Console PS5 Standard", price=500),  # pay_now = 500
        thread(4, "Coque PS5", price=15),  # excluded
        thread(5, "Console PS5 (via ODR)", price=300),  # unknown pay_now -> ignored
        thread(6, "Code promo PS5", type="Voucher", price=10),  # voucher -> ignored
    )
    await service.latest(1)

    summary = await service.price_check("ps5", exclude="coque")
    assert (summary.sample_size, summary.min_price, summary.median_price, summary.max_price) == (
        3,
        400,
        450,
        500,
    )
    assert summary.cheaper_count is None
    assert summary.lowest.id == "1"
    assert "400.0€–500.0€" in summary.note

    below = await service.price_check("ps5", price=420, exclude="coque")
    assert below.cheaper_count == 1
    assert "below the median" in below.note

    above = await service.price_check("ps5", price=480, exclude="coque")
    assert above.cheaper_count == 2
    assert "above the median" in above.note

    matched = await service.price_check("ps5", price=400, exclude="coque")
    assert matched.cheaper_count == 0
    assert "matches the lowest" in matched.note


async def test_find_and_history_can_filter_by_kind(service, dealabs):
    dealabs.pages["/tous"] = listing(
        thread(1, "Fnac TV", merchant={"merchantName": "Fnac"}),
        thread(2, "10€ dès 50€ Fnac", type="Voucher", merchant={"merchantName": "Fnac"}),
    )
    dealabs.pages["/tendance"] = listing(thread(99, "Autre"))
    assert ids(await service.find(merchant="fnac", kind="voucher")) == ["2"]
    assert ids(await service.find(merchant="fnac", kind="deal")) == ["1"]
    assert ids(await service.history(merchant="fnac", kind="voucher")) == ["2"]


async def test_price_drops_ignores_increases_and_expired(service, dealabs):
    dealabs.pages["/tous"] = listing(
        thread(1, "TV OLED", price=1000),
        thread(2, "Casque", price=50),
        thread(3, "Souris expirée", price=40),
    )
    await service.latest(1)
    dealabs.now += DAY
    dealabs.pages["/tous"] = listing(
        thread(1, "TV OLED", price=800),  # dropped 20%
        thread(2, "Casque", price=60),  # went up
        thread(3, "Souris expirée", price=20, isExpired=True),  # expired
    )
    await service.latest(1)
    result = await service.price_drops()
    assert [d.deal.id for d in result.drops] == ["1"]
    [drop] = result.drops
    assert (drop.previous_price, drop.current_price, drop.drop_euros, drop.drop_percent) == (
        1000,
        800,
        200,
        20.0,
    )
    assert "1 active price drops" in result.note


async def test_price_check_empty_and_bad_query(service):
    empty = await service.price_check("inexistant", price=50)
    assert (empty.sample_size, empty.min_price, empty.lowest) == (0, None, None)
    assert "No past deals" in empty.note
    with pytest.raises(InvalidInput):
        await service.price_check(" , ")


async def test_live_tools_survive_a_broken_memory(service, dealabs, store):
    store.path.parent.mkdir()
    store.path.write_text("this is not a database, and it is long enough to be rejected" * 20)
    dealabs.pages["/bons-plans/slug-1"] = deal_page(thread(1, "x"))
    assert ids(await service.latest(1)) == ["1"]
    assert (await service.deal("https://www.dealabs.com/bons-plans/slug-1")).id == "1"
    with pytest.raises(NotFound):
        await service.deal("https://www.dealabs.com/bons-plans/slug-99")
    result = await service.find(query="casque")
    assert ids(result) == ["2", "4"]
    assert "memory, which is unavailable" in result.note
    with pytest.raises(StoreError):
        await service.history()


async def test_collect(service, dealabs, store):
    dealabs.pages["/groupe/audio"] = listing(thread(20, "Casque"))
    assert await service.collect(["audio"], no_alert) == []
    assert dealabs.paths == ["/tous", "/tendance", "/groupe/audio"]
    assert store.stats().deals == 6


async def test_collect_reports_problems_and_stops_when_refused(service, dealabs):
    dealabs.pages["/tendance"] = httpx.Response(429)
    problems = await service.collect(["audio"], no_alert)
    assert len(problems) == 2
    assert dealabs.paths == ["/tous", "/tendance"]

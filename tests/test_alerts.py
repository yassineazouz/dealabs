import httpx
import pytest
from samples import listing, rss, rss_item, thread

from dealabs_mcp.errors import InvalidInput, NotFound, NotifyError
from dealabs_mcp.service import DealabsService
from dealabs_mcp.store import MAX_ALERTS

pytestmark = pytest.mark.anyio

HALF_HOUR = 1800


class Desktop:
    def __init__(self):
        self.shown = []
        self.broken = False

    def __call__(self, title, body):
        if self.broken:
            raise NotifyError("no desktop")
        self.shown.append((title, body))

    def take(self):
        shown, self.shown = self.shown, []
        return shown


@pytest.fixture
def desktop():
    return Desktop()


@pytest.fixture
def service(dealabs, store):
    publish(dealabs)
    return DealabsService(dealabs.client, store)


@pytest.fixture
def collect(service, dealabs, desktop):
    async def collect(groups=()):
        dealabs.now += HALF_HOUR
        return await service.collect(list(groups), desktop)

    return collect


def publish(dealabs, *threads, path="/tous"):
    other = thread(99, "Autre chose")
    dealabs.pages.update({"/tous": listing(other), "/tendance": listing(other)})
    dealabs.pages[path] = listing(other, *threads)


def ids(deals):
    return [deal.id for deal in deals]


async def test_a_new_deal_is_notified_once(service, dealabs, desktop, collect):
    await service.create_alert("Écran OLED", query="ecran oled", max_price=280)
    assert await collect() == []
    assert desktop.take() == []

    publish(dealabs, thread(1, 'Écran 27" OLED', price=279.9))
    assert await collect() == []
    [(title, body)] = desktop.take()
    assert title == "Dealabs : Écran OLED"
    assert body.splitlines() == [
        '279,90 € · Écran 27" OLED',
        "https://www.dealabs.com/bons-plans/slug-1",
    ]

    assert await collect() == []
    assert desktop.take() == []
    [alert] = (await service.alerts()).alerts
    assert ids(alert.deals) == ["1"]


async def test_current_matches_are_returned_and_not_notified(service, dealabs, desktop, collect):
    publish(dealabs, *(thread(n, f"Écran {n}") for n in range(1, 8)))
    created = await service.create_alert("Écrans", query="écran")
    assert len(created.deals) == 5
    assert created.note.startswith("7 current matches.")
    assert await collect() == []
    assert desktop.take() == []


async def test_a_price_drop_is_notified(service, dealabs, desktop, collect):
    publish(dealabs, thread(1, "Écran OLED", price=300))
    await service.create_alert("OLED", query="oled", max_price=280)
    assert await collect() == []
    assert desktop.take() == []
    publish(dealabs, thread(1, "Écran OLED", price=270))
    assert await collect() == []
    assert len(desktop.take()) == 1


@pytest.mark.parametrize(
    "deal",
    [
        thread(1, "Écran LCD"),
        thread(1, "Écran OLED", price=281),
        thread(1, "Écran OLED", price=None),
        thread(1, "Écran OLED", price=250, shipping={"isFree": False, "price": 40}),
        thread(1, "Coques pour écran OLED"),
        thread(1, "Écran OLED", isExpired=True),
        thread(1, "Écran OLED", endDate={"timestamp": 1700000000}),
        thread(1, "Écran OLED", merchant={"merchantName": "Fnac"}),
        thread(1, "Écran OLED", temperature=20),
    ],
)
async def test_other_deals_are_not_notified(service, dealabs, desktop, collect, deal):
    await service.create_alert(
        "OLED",
        query="oled",
        max_price=280,
        merchant="boutique",
        min_temperature=50,
        exclude="housse, coque",
    )
    publish(dealabs, deal)
    assert await collect() == []
    assert desktop.take() == []
    publish(dealabs, thread(1, "Écran OLED"))
    assert await collect() == []
    assert len(desktop.take()) == 1


async def test_find_can_exclude_words(service, dealabs):
    publish(dealabs, thread(1, "Écran OLED"), thread(2, "Coque OLED"))
    assert ids((await service.find(query="oled", exclude="coque")).deals) == ["1"]


async def test_one_notification_per_alert(service, dealabs, desktop, collect):
    await service.create_alert("Écrans", query="écran")
    await service.create_alert("OLED", query="oled")
    publish(dealabs, *(thread(n, f"Écran OLED {n}", price=0) for n in range(1, 6)))
    assert await collect() == []
    shown = desktop.take()
    assert [title for title, _ in shown] == ["Dealabs : Écrans", "Dealabs : OLED"]
    lines = shown[0][1].splitlines()
    assert len(lines) == 7
    assert lines[0].startswith("Gratuit · Écran OLED")
    assert lines[-1] == "+ 2 de plus"


async def test_a_failed_notification_is_tried_again(service, dealabs, desktop, collect):
    await service.create_alert("Écrans", query="écran")
    publish(dealabs, thread(1, "Écran"))
    desktop.broken = True
    assert await collect() == ["Alert 'Écrans': no desktop"]
    [alert] = (await service.alerts()).alerts
    assert (alert.deals, alert.last_checked) == ([], None)

    publish(dealabs)  # the deal has left the lists meanwhile
    desktop.broken = False
    assert await collect() == []
    assert len(desktop.take()) == 1


async def test_last_checked_is_the_last_complete_check(service, dealabs, desktop, collect):
    await service.create_alert("Écrans", query="écran")
    assert await collect() == []
    [before] = (await service.alerts()).alerts
    assert before.last_checked > before.created_at

    publish(dealabs, thread(1, "Écran"))
    dealabs.pages["/tendance"] = httpx.Response(500)
    assert len(await collect()) == 1
    assert len(desktop.take()) == 1  # what could be read is still checked
    [after] = (await service.alerts()).alerts
    assert after.last_checked == before.last_checked


async def test_an_unrelated_group_does_not_hold_back_alerts(service, collect):
    await service.create_alert("Écrans", query="écran")
    assert len(await collect(["nope"])) == 1
    assert (await service.alerts()).alerts[0].last_checked


# --- groups ---


async def test_a_group_alert_reads_the_newest_deals(service, dealabs, desktop, collect):
    dealabs.pages["/groupe/audio"] = listing(thread(1, "Casque A"))
    dealabs.pages["/rss/groupe/audio"] = rss(rss_item("Casque A"))
    created = await service.create_alert("Casques", query="casque", group="Audio")
    assert ids(created.deals) == ["1"]
    assert created.alert.criteria.group == "audio"

    dealabs.pages["/rss/groupe/audio"] = rss(
        rss_item("Casque B", link="https://www.dealabs.com/bons-plans/slug-2"),
        rss_item("Casque A"),
    )
    publish(dealabs, thread(3, "Casque hors du groupe"))
    assert await collect() == []
    [(_, body)] = desktop.take()
    assert "Casque B" in body
    assert len(body.splitlines()) == 2


async def test_creating_a_group_alert_covers_the_feed_too(service, dealabs, desktop, collect):
    dealabs.pages["/groupe/audio"] = listing(thread(1, "Casque A"))
    dealabs.pages["/rss/groupe/audio"] = rss(
        rss_item("Casque B", link="https://www.dealabs.com/bons-plans/slug-2")
    )
    created = await service.create_alert("Audio", group="audio")
    assert sorted(ids(created.deals)) == ["1", "2"]
    assert await collect() == []
    assert desktop.take() == []


@pytest.mark.parametrize("feed", [httpx.Response(404), "not a feed"])
async def test_a_group_without_a_feed(service, dealabs, desktop, collect, feed):
    dealabs.pages["/rss/groupe/audio"] = feed
    dealabs.pages["/groupe/audio"] = listing(thread(1, "Casque A"))
    await service.create_alert("Audio", group="audio")
    dealabs.pages["/groupe/audio"] = listing(thread(1, "Casque A"), thread(2, "Casque B"))
    assert await collect() == []
    assert len(desktop.take()) == 1


async def test_a_temperature_needs_the_group_page(service, dealabs, desktop, collect):
    dealabs.pages["/groupe/audio"] = listing(thread(1, "Casque A", temperature=10))
    dealabs.pages["/rss/groupe/audio"] = rss(rss_item("Casque A"))
    await service.create_alert("Audio", group="audio", min_temperature=100)
    dealabs.pages["/groupe/audio"] = listing(thread(1, "Casque A", temperature=150))
    assert await collect() == []
    assert len(desktop.take()) == 1
    assert "/rss/groupe/audio" not in dealabs.paths


async def test_alerts_share_a_group_request(service, dealabs, collect):
    dealabs.pages["/groupe/audio"] = listing(thread(1, "Casque A"))
    dealabs.pages["/rss/groupe/audio"] = rss(rss_item("Casque A"))
    for name in ("A", "B"):
        await service.create_alert(name, group="audio")
    dealabs.requests.clear()
    assert await collect() == []
    assert dealabs.paths == ["/tous", "/tendance", "/rss/groupe/audio"]


async def test_a_broken_group_only_holds_back_its_alerts(service, dealabs, collect):
    dealabs.pages["/groupe/audio"] = listing(thread(1, "Casque A"))
    await service.create_alert("Audio", group="audio")
    await service.create_alert("Casques", query="casque")
    dealabs.pages["/groupe/audio"] = httpx.Response(500)
    [problem] = await collect()
    assert problem.startswith("audio: ")
    audio, casques = (await service.alerts()).alerts
    assert audio.last_checked is None
    assert casques.last_checked


# --- managing alerts ---


async def test_an_unknown_group_is_refused(service):
    with pytest.raises(NotFound, match="no group 'nope'"):
        await service.create_alert("Audio", group="nope")
    assert (await service.alerts()).alerts == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"name": "Tout"},
        {"name": "Tout", "max_price": 10, "min_temperature": 5, "exclude": "coque"},
        {"name": "Tout", "query": " , ", "group": " ", "merchant": " "},
        {"name": " ", "query": "oled"},
    ],
)
async def test_useless_alerts_are_refused(service, dealabs, arguments):
    with pytest.raises(InvalidInput):
        await service.create_alert(**arguments)
    assert dealabs.paths == []


async def test_too_many_alerts_are_refused(service):
    for number in range(MAX_ALERTS):
        await service.create_alert(str(number), query="oled")
    with pytest.raises(InvalidInput, match="delete one"):
        await service.create_alert("trop", query="oled")


async def test_a_deleted_alert_stops(service, dealabs, desktop, collect):
    alert = (await service.create_alert("Écrans", query="écran")).alert
    assert (await service.delete_alert(alert.id)).alerts == []
    publish(dealabs, thread(1, "Écran"))
    assert await collect() == []
    assert desktop.take() == []
    with pytest.raises(NotFound):
        await service.delete_alert(alert.id)


# --- changing alerts ---


async def test_a_changed_alert_matches_the_new_criteria(service, dealabs, desktop, collect):
    alert = (await service.create_alert("Écrans", query="écran oled", max_price=280)).alert
    publish(dealabs, thread(1, "Écran LCD", price=100))
    dealabs.now += HALF_HOUR  # past the cache
    changed = await service.update_alert(alert.id, query="écran", name="Tous les écrans")
    assert ids(changed.deals) == ["1"]  # what matches now is not notified
    assert changed.alert.name == "Tous les écrans"
    assert changed.alert.criteria.max_price == 280  # what was not given stays
    assert await collect() == []
    assert desktop.take() == []

    publish(dealabs, thread(2, "Écran IPS", price=200))
    assert await collect() == []
    [(title, _)] = desktop.take()
    assert title == "Dealabs : Tous les écrans"


async def test_criteria_can_be_cleared(service, dealabs):
    alert = (await service.create_alert("OLED", query="oled", max_price=10)).alert
    publish(dealabs, thread(1, "Écran OLED", price=500))
    dealabs.now += HALF_HOUR
    changed = await service.update_alert(alert.id, clear=["max_price"])
    assert changed.alert.criteria.max_price is None
    assert ids(changed.deals) == ["1"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"clear": ["query"]},  # nothing would be left to watch
        {"clear": ["query"], "query": "oled"},
        {"clear": ["nope"]},
        {"name": " "},
    ],
)
async def test_bad_changes_are_refused(service, arguments):
    alert = (await service.create_alert("OLED", query="oled")).alert
    with pytest.raises(InvalidInput):
        await service.update_alert(alert.id, **arguments)
    [unchanged] = (await service.alerts()).alerts
    assert (unchanged.name, unchanged.criteria) == (alert.name, alert.criteria)


async def test_changing_an_unknown_alert(service):
    with pytest.raises(NotFound):
        await service.update_alert(42, paused=True)


async def test_a_paused_alert_is_not_checked(service, dealabs, desktop, collect):
    alert = (await service.create_alert("Écrans", query="écran")).alert
    paused = await service.update_alert(alert.id, paused=True)
    assert paused.alert.paused
    assert "Paused" in paused.note
    dealabs.requests.clear()
    publish(dealabs, thread(1, "Écran"))
    assert await collect() == []
    assert desktop.take() == []
    [listed] = (await service.alerts()).alerts
    assert (listed.paused, listed.last_checked) == (True, None)


async def test_resuming_does_not_announce_what_appeared_meanwhile(
    service, dealabs, desktop, collect
):
    alert = (await service.create_alert("Écrans", query="écran")).alert
    await service.update_alert(alert.id, paused=True)
    publish(dealabs, thread(1, "Écran A"))
    assert await collect() == []
    resumed = await service.update_alert(alert.id, paused=False)
    assert ids(resumed.deals) == ["1"]
    assert not resumed.alert.paused
    assert await collect() == []
    assert desktop.take() == []

    publish(dealabs, thread(1, "Écran A"), thread(2, "Écran B"))
    assert await collect() == []
    [(_, body)] = desktop.take()
    assert "Écran B" in body and "Écran A" not in body


async def test_pausing_sends_no_request(service, dealabs):
    alert = (await service.create_alert("Écrans", query="écran")).alert
    dealabs.requests.clear()
    await service.update_alert(alert.id, paused=True, query="écran oled")
    assert dealabs.paths == []


async def test_alert_can_filter_by_kind(service, dealabs, desktop, collect):
    alert = (await service.create_alert("Codes Fnac", merchant="fnac", kind="voucher")).alert
    publish(
        dealabs,
        thread(1, "TV Fnac", merchant={"merchantName": "Fnac"}),
        thread(2, "10€ dès 50€", type="Voucher", merchant={"merchantName": "Fnac"}),
    )
    assert await collect() == []
    [(_, body)] = desktop.take()
    assert "10€ dès 50€" in body and "TV Fnac" not in body
    changed = await service.update_alert(alert.id, clear=["kind"])
    assert changed.alert.criteria.kind is None

import pytest
from samples import deal_page, listing, rss, rss_item, thread

from dealabs_mcp.errors import ParseError
from dealabs_mcp.parsers import (
    MAX_DESCRIPTION,
    clean_text,
    html_to_text,
    parse_deal_page,
    parse_listing,
    parse_price,
    parse_rss,
)


def test_listing_deal():
    [deal] = parse_listing(listing(thread(1, "Clavier d'été & <souris>")))
    assert deal.id == "1"
    assert deal.kind == "deal"
    assert deal.title == "Clavier d'été & <souris>"
    assert deal.url == "https://www.dealabs.com/bons-plans/slug-1"
    assert (deal.price, deal.original_price, deal.discount_percent) == (75, 100, 25)
    assert deal.shipping_price == 0
    assert deal.merchant == "Boutique"
    assert deal.group == "High-Tech"
    assert deal.published_at.isoformat() == "2026-12-07T12:49:35+00:00"
    assert "secret_username" not in deal.model_dump_json()


def test_listing_voucher_has_no_product_price_and_keeps_hidden_code_hidden():
    [deal] = parse_listing(
        listing(
            thread(
                2,
                "10€ dès 50€",
                type="Voucher",
                price=40,
                nextBestPrice=0,
                voucherCode="HIDDEN10",
                isVoucherCodeHidden=True,
            )
        )
    )
    assert deal.kind == "voucher"
    assert deal.url == "https://www.dealabs.com/codes-promo/slug-2"
    assert deal.price is None
    assert deal.voucher_code is None
    assert deal.voucher_code_hidden
    assert "HIDDEN10" not in deal.model_dump_json()


def test_listing_keeps_public_code_and_free_price():
    [deal] = parse_listing(listing(thread(1, "x", price=0, nextBestPrice=None, voucherCode="OPEN")))
    assert deal.price == 0
    assert deal.discount_percent is None
    assert deal.voucher_code == "OPEN"


def test_listing_skips_duplicates_discussions_and_malformed_deals():
    threads = [
        thread(1, "a"),
        thread(1, "a"),
        thread(2, "b", type="Discussion"),
        thread(3, "c", merchant="not a dict"),
        {"type": "Deal"},
        thread(4, "d", merchant=None, shipping=None, endDate=None, price=None, mainGroup=None),
    ]
    assert [d.id for d in parse_listing(listing(*threads))] == ["1", "4"]


@pytest.mark.parametrize("page", ["", "<html></html>", listing()])
def test_listing_without_deals_is_an_error(page):
    with pytest.raises(ParseError):
        parse_listing(page)


def test_deal_page():
    detail = thread(
        1,
        "Télé",
        groups=[{"threadGroupName": "High-Tech"}, {"threadGroupName": "TV 4K"}],
        threadDetails={
            "preparedHtmlDescription": "<p>Un <b>écran</b></p><ul><li><p>a</p></li></ul>"
        },
    )
    deal = parse_deal_page(deal_page(detail))
    assert deal.groups == ["High-Tech", "TV 4K"]
    assert deal.description == "Un écran\n- a"
    assert "untrusted" in deal.content_notice
    assert "secret_username" not in deal.model_dump_json()


def test_long_description_is_cut():
    detail = thread(1, "x", threadDetails={"preparedHtmlDescription": "a" * 9000})
    description = parse_deal_page(deal_page(detail)).description
    assert len(description) == MAX_DESCRIPTION
    assert description.endswith("…")


@pytest.mark.parametrize(
    "page",
    [
        "",
        "window.__INITIAL_STATE__ = {broken",
        "window.__INITIAL_STATE__ = {}",
        deal_page(None),
        deal_page({"type": "Deal"}),
        deal_page(thread(1, "x", type="Discussion")),
    ],
)
def test_bad_deal_page_is_an_error(page):
    with pytest.raises(ParseError):
        parse_deal_page(page)


def test_rss():
    voucher = "https://www.dealabs.com/codes-promo/code-2"
    hot, code = parse_rss(
        rss(rss_item("103° - TV"), rss_item("Code", voucher, '<pepper:merchant price="40€"/>'))
    )
    assert (hot.id, hot.title, hot.temperature) == ("1", "TV", 103)
    assert (hot.merchant, hot.price, hot.summary) == ("Boutique", 1299.5, "Une belle offre")
    assert hot.published_at.isoformat() == "2026-12-07T16:07:04+01:00"
    assert hot.expired is None
    assert (code.id, code.kind, code.price, code.merchant) == ("2", "voucher", None, None)


def test_rss_date_without_time_zone_is_utc():
    item = rss_item("TV").replace("+0100", "-0000")
    [deal] = parse_rss(rss(item))
    assert deal.published_at.isoformat() == "2026-12-07T16:07:04+00:00"


def test_rss_skips_links_that_are_not_dealabs_deals():
    items = [
        rss_item("a", "https://evil.example/bons-plans/a-1"),
        rss_item("b", "https://www.dealabs.com/groupe/high-tech"),
        rss_item("c", merchant=""),
    ]
    assert [d.title for d in parse_rss(rss(*items))] == ["c"]


def test_empty_rss_is_valid():
    assert parse_rss(rss()) == []


@pytest.mark.parametrize(
    "xml",
    [
        "",
        "<html></html>",
        "not xml",
        '<!DOCTYPE r [<!ENTITY a "b">]><rss><channel>&a;</channel></rss>',
    ],
)
def test_bad_rss_is_an_error(xml):
    with pytest.raises(ParseError):
        parse_rss(xml)


@pytest.mark.parametrize(
    ("text", "price"),
    [
        ("74,99€", 74.99),
        ("499€", 499),
        ("1 299€", 1299),
        ("1 299,50\xa0€", 1299.5),
        ("1.299€", 1299),
        ("9.5€", 9.5),
        ("GRATUIT", 0),
        ("15%", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_price(text, price):
    assert parse_price(text) == price


def test_text_cleanup_removes_scripts_and_invisible_characters():
    assert html_to_text("a<script>alert(1)</script><br>b") == "a\nb"
    assert clean_text("a​‮\U000e0041b\x00  c") == "ab c"

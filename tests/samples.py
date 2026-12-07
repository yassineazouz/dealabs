"""Made-up pages and feeds with the structure Dealabs uses."""

import html
import json
from typing import Any
from xml.sax.saxutils import escape


def thread(id: int, title: str, **overrides: Any) -> dict[str, Any]:
    return {
        "threadId": str(id),
        "titleSlug": "slug",
        "title": title,
        "type": "Deal",
        "commentCount": 3,
        "isExpired": False,
        "temperature": 100.5,
        "publishedAt": 1796647775,
        "endDate": {"timestamp": 1797807540},
        "voucherCode": "",
        "isVoucherCodeHidden": False,
        "merchant": {"merchantName": "Boutique"},
        "mainGroup": {"threadGroupName": "High-Tech", "threadGroupUrlName": "high-tech"},
        "price": 75,
        "nextBestPrice": 100,
        "percentage": 0,
        "discountType": None,
        "shipping": {"isFree": True, "price": 0},
        "user": {"username": "secret_username"},
        "listCardDescription": "Une belle offre",
        **overrides,
    }


def listing(*threads: dict[str, Any]) -> str:
    components = [{"name": "BannerAd", "props": {}}]
    components += [{"name": "ThreadItem", "props": {"thread": t}} for t in threads]
    divs = "".join(f'<div data-vue3="{html.escape(json.dumps(c))}"></div>' for c in components)
    return f'<html><body><div data-vue3="not json"></div>{divs}</body></html>'


def deal_page(detail: dict[str, Any]) -> str:
    state = json.dumps({"widgets": [], "threadDetail": detail})
    return f"<html><script>window.__INITIAL_STATE__ = {state};window.other = {{}};</script></html>"


def rss(*items: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss xmlns:pepper="http://www.pepper.com/rss" version="2.0"><channel>'
        + "".join(items)
        + "</channel></rss>"
    )


def rss_item(
    title: str,
    link: str = "https://www.dealabs.com/bons-plans/slug-1",
    merchant: str = '<pepper:merchant name="Boutique" price="1 299,50€"/>',
) -> str:
    return (
        f"<item><category>High-Tech</category>{merchant}<title>{escape(title)}</title>"
        f"<description>{escape('<p>Une <b>belle</b> offre</p>')}</description>"
        f"<link>{link}</link><pubDate>Mon, 07 Dec 2026 16:07:04 +0100</pubDate></item>"
    )

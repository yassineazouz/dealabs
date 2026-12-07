"""Turn Dealabs pages and RSS feeds into Deal objects.

The JSON embedded in the pages is undocumented. Anything unexpected raises ParseError so the
service can fall back to RSS.
"""

import json
import re
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import defusedxml.ElementTree as ElementTree
from defusedxml import DefusedXmlException
from selectolax.lexbor import LexborHTMLParser

from .errors import ParseError
from .models import Deal, DealDetail

BASE_URL = "https://www.dealabs.com"
MAX_DESCRIPTION = 4000
MAX_SUMMARY = 300

_KINDS = {"Deal": ("deal", "bons-plans"), "Voucher": ("voucher", "codes-promo")}
_STATE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*")
_DEAL_PATH = re.compile(r"/(bons-plans|codes-promo)/[a-z0-9-]*?-?(\d+)")
_RSS_TEMPERATURE = re.compile(r"^(-?\d+)°\s+-\s+")
_PEPPER = "{http://www.pepper.com/rss}"


# --- text helpers ---------------------------------------------------------------------------


def clean_text(value: Any) -> str:
    """Drop control and invisible characters, which can hide text, and tidy whitespace."""
    text = "".join(
        c for c in str(value or "") if c in "\n\t‍" or unicodedata.category(c) not in ("Cc", "Cf")
    )
    text = re.sub(r"[^\S\n]+", " ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()


def html_to_text(markup: Any) -> str:
    markup = str(markup or "")
    markup = re.sub(r"(?i)<li\b[^>]*>", "\n- ", markup)
    markup = re.sub(r"(?i)<(?:br|hr)\b[^>]*>|</(?:p|li|ul|ol|div|h[1-6]|tr)>", "\n", markup)
    body = LexborHTMLParser(markup)
    body.strip_tags(["script", "style"])
    text = clean_text(body.text())
    return re.sub(r"^-\s*\n", "- ", text, flags=re.M)


def shorten(text: str, limit: int) -> str | None:
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text or None


def parse_price(text: str | None) -> float | None:
    """Parse French prices such as '74,99€' or '1 299€'."""
    text = re.sub(r"[\s€]", "", text or "")
    if text.lower() == "gratuit":
        return 0.0
    if "," in text or re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
        text = text.replace(".", "").replace(",", ".")
    return float(text) if re.fullmatch(r"\d+(\.\d+)?", text) else None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and value is not True else None


def _timestamp(value: Any) -> datetime | None:
    if isinstance(value, dict):
        value = value.get("timestamp")
    if not isinstance(value, int | float) or value <= 0:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc)


# --- embedded page JSON ---------------------------------------------------------------------


def _deal_fields(thread: dict[str, Any]) -> dict[str, Any] | None:
    """Fields shared by listing and deal pages. None for discussions and unknown types."""
    if thread.get("type") not in _KINDS:
        return None
    kind, section = _KINDS[thread["type"]]
    deal_id, title = str(thread["threadId"]), clean_text(thread["title"])
    slug = thread.get("titleSlug") or ""
    price = original = None
    if kind == "deal":  # on vouchers the price fields do not hold a product price
        price = _number(thread.get("price"))
        original = _number(thread.get("nextBestPrice")) or None
    discount = _number(thread.get("percentage")) or None
    if discount is None and price is not None and original and price < original:
        discount = float(round((1 - price / original) * 100))
    shipping = thread.get("shipping") or {}
    hidden = bool(thread.get("isVoucherCodeHidden"))
    code = clean_text(thread.get("voucherCode"))
    return {
        "id": deal_id,
        "kind": kind,
        "title": title,
        "url": f"{BASE_URL}/{section}/{slug}-{deal_id}"
        if slug
        else f"{BASE_URL}/{section}/{deal_id}",
        "merchant": clean_text((thread.get("merchant") or {}).get("merchantName")) or None,
        "price": price,
        "original_price": original,
        "discount_percent": discount,
        "shipping_price": 0.0 if shipping.get("isFree") else _number(shipping.get("price")),
        "temperature": _number(thread.get("temperature")),
        "comment_count": thread.get("commentCount"),
        "published_at": _timestamp(thread.get("publishedAt")),
        "expires_at": _timestamp(thread.get("endDate")),
        "expired": thread.get("isExpired"),
        "voucher_code": None if hidden else code or None,
        "voucher_code_hidden": hidden and bool(code),
    }


def parse_listing(html: str) -> list[Deal]:
    deals: dict[str, Deal] = {}
    for node in LexborHTMLParser(html).css("[data-vue3]"):
        try:
            component = json.loads(node.attributes.get("data-vue3") or "")
            thread = component["props"]["thread"]
        except (ValueError, KeyError, TypeError):
            continue  # another kind of component
        try:
            fields = _deal_fields(thread)
            if fields is None or fields["id"] in deals:
                continue
            group = clean_text((thread.get("mainGroup") or {}).get("threadGroupName")) or None
            summary = shorten(html_to_text(thread.get("listCardDescription")), MAX_SUMMARY)
            deals[fields["id"]] = Deal(**fields, group=group, summary=summary)
        except (KeyError, TypeError, AttributeError, ValueError):
            continue  # one malformed deal must not hide the others
    if not deals:
        raise ParseError("No deals found in the Dealabs page; its format may have changed.")
    return list(deals.values())


def parse_deal_page(html: str) -> DealDetail:
    try:
        start = _STATE.search(html).end()  # type: ignore[union-attr]
        thread = json.JSONDecoder().raw_decode(html, start)[0]["threadDetail"]
        fields = _deal_fields(thread)
        if fields is None:
            raise ParseError("This Dealabs page is not a deal or a voucher.")
        groups = [clean_text(g["threadGroupName"]) for g in thread.get("groups") or []]
        details = thread.get("threadDetails") or {}
        description = html_to_text(details.get("preparedHtmlDescription"))
        return DealDetail(
            **fields,
            group=groups[0] if groups else None,
            groups=groups,
            summary=shorten(clean_text(thread.get("metaDescription")), MAX_SUMMARY),
            description=shorten(description, MAX_DESCRIPTION),
        )
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ParseError(
            "Could not read this Dealabs page; its format may have changed."
        ) from error


# --- RSS ------------------------------------------------------------------------------------


def parse_rss(xml: str) -> list[Deal]:
    try:
        root = ElementTree.fromstring(xml.encode())
    except (ElementTree.ParseError, DefusedXmlException) as error:
        raise ParseError("Could not read the Dealabs RSS feed.") from error
    if root.tag != "rss":
        raise ParseError("Dealabs did not return an RSS feed.")

    deals = []
    for item in root.iterfind("./channel/item"):
        link = urlsplit(item.findtext("link") or "")
        match = _DEAL_PATH.fullmatch(link.path)
        if not match or link.netloc != "www.dealabs.com":
            continue
        title = clean_text(item.findtext("title"))
        heat = _RSS_TEMPERATURE.match(title)
        merchant = item.find(f"{_PEPPER}merchant")
        attributes = merchant.attrib if merchant is not None else {}
        kind = "voucher" if match[1] == "codes-promo" else "deal"
        try:
            published = parsedate_to_datetime(item.findtext("pubDate") or "")
        except ValueError:
            published = None
        deals.append(
            Deal(
                id=match[2],
                kind=kind,
                title=title[heat.end() :] if heat else title,
                url=f"{BASE_URL}{link.path}",
                merchant=clean_text(attributes.get("name")) or None,
                group=clean_text(item.findtext("category")) or None,
                price=parse_price(attributes.get("price")) if kind == "deal" else None,
                temperature=float(heat[1]) if heat else None,
                published_at=published,
                summary=shorten(html_to_text(item.findtext("description")), MAX_SUMMARY),
            )
        )
    return deals

"""What the tools do, independent of MCP."""

import re
import unicodedata

from .client import DealabsClient, deal_path
from .errors import InvalidInput, NotFound, ParseError
from .models import Deal, DealDetail, DealList
from .parsers import parse_deal_page, parse_listing, parse_rss

RSS_NOTE = (
    "The Dealabs page could not be read, so this comes from RSS: "
    "original prices, shipping, expiry and most temperatures are missing."
)


def fold(text: str) -> str:
    """Lowercase without accents, for comparisons."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def group_slug(group: str) -> str:
    """Turn 'High-Tech' or a /groupe/ URL into the slug Dealabs uses."""
    name = fold(group.strip()).rstrip("/").rsplit("/groupe/", 1)[-1]
    slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
    if not slug or len(slug) > 80:
        raise InvalidInput("Expected a Dealabs group such as 'high-tech' or 'playstation'.")
    return slug


class DealabsService:
    def __init__(self, client: DealabsClient) -> None:
        self._client = client

    async def _list(self, path: str) -> DealList:
        try:
            return DealList(deals=parse_listing(await self._client.get(path)), source="page")
        except ParseError as error:
            try:
                deals = parse_rss(await self._client.get("/rss" + path))
            except NotFound:  # the page exists, so "no such group" would be misleading
                raise error from None
            return DealList(deals=deals, source="rss", note=RSS_NOTE)

    async def _group(self, group: str) -> DealList:
        slug = group_slug(group)
        try:
            return await self._list(f"/groupe/{slug}")
        except NotFound:
            raise NotFound(
                f"Dealabs has no group {slug!r}. Use the name in a dealabs.com/groupe/<name> URL."
            ) from None

    async def latest(self, limit: int) -> DealList:
        return _limited(await self._list("/tous"), limit)

    async def trending(self, limit: int) -> DealList:
        return _limited(await self._list("/tendance"), limit)

    async def group(self, group: str, limit: int) -> DealList:
        return _limited(await self._group(group), limit)

    async def deal(self, url: str) -> DealDetail:
        return parse_deal_page(await self._client.get(deal_path(url)))

    async def find(
        self,
        query: str | None = None,
        group: str | None = None,
        max_price: float | None = None,
        merchant: str | None = None,
        min_temperature: float | None = None,
        limit: int = 10,
    ) -> DealList:
        if group:
            lists = [await self._group(group)]
            scope = f"the first page of the {group_slug(group)!r} group"
        else:
            lists = [await self._list("/tous"), await self._list("/tendance")]
            scope = "the latest and trending deals"

        # Later lists win: a trending RSS item has a temperature that a latest one lacks.
        unique = {deal.id: deal for result in lists for deal in result.deals}
        matches = [
            deal
            for deal in unique.values()
            if not deal.expired and _matches(deal, query, max_price, merchant, min_temperature)
        ]
        matches.sort(key=lambda d: d.temperature if d.temperature is not None else float("-inf"))
        matches.reverse()

        note = f"Searched {len(unique)} deals ({scope}), not all of Dealabs."
        if any(result.source == "rss" for result in lists):
            note += f" {RSS_NOTE}"
        sources = {result.source for result in lists}
        source = sources.pop() if len(sources) == 1 else "mixed"
        return DealList(deals=matches[:limit], source=source, note=note)


def _limited(result: DealList, limit: int) -> DealList:
    return result.model_copy(update={"deals": result.deals[:limit]})


def _matches(
    deal: Deal,
    query: str | None,
    max_price: float | None,
    merchant: str | None,
    min_temperature: float | None,
) -> bool:
    if max_price is not None and (deal.price is None or deal.price > max_price):
        return False
    if min_temperature is not None and (
        deal.temperature is None or deal.temperature < min_temperature
    ):
        return False
    if merchant and fold(merchant.strip()) not in fold(deal.merchant or ""):
        return False
    haystack = fold(" ".join(filter(None, [deal.title, deal.merchant, deal.group, deal.summary])))
    # Every word must start a word in the deal: "tele" finds "téléviseur", "or" skips "Ford".
    return all(
        re.search(rf"(?<!\w){re.escape(word)}", haystack) for word in fold(query or "").split()
    )

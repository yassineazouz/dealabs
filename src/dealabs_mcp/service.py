"""What the tools do, independent of MCP."""

import asyncio
import logging
import re
from datetime import timedelta

from .client import DealabsClient, Page, deal_path
from .errors import DealabsError, InvalidInput, NotFound, ParseError, StoreError
from .models import Deal, DealDetail, DealList, History, PastDeal
from .parsers import parse_deal_page, parse_listing, parse_rss
from .store import DealStore
from .text import fold

RSS_NOTE = (
    "The Dealabs page could not be read, so this comes from RSS: "
    "original prices, shipping, expiry and most temperatures are missing."
)
LISTS = ("/tous", "/tendance")

logger = logging.getLogger(__name__)


def group_slug(group: str) -> str:
    """Turn 'High-Tech' or a /groupe/ URL into the slug Dealabs uses."""
    name = fold(group.strip()).rstrip("/").rsplit("/groupe/", 1)[-1]
    slug = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
    if not slug or len(slug) > 80:
        raise InvalidInput("Expected a Dealabs group such as 'high-tech' or 'playstation'.")
    return slug


class DealabsService:
    def __init__(self, client: DealabsClient, store: DealStore) -> None:
        self._client = client
        self._store = store

    # --- reading Dealabs ---

    async def _list(self, path: str, group: str | None = None) -> DealList:
        page = await self._client.get(path)
        try:
            result = DealList(deals=parse_listing(page.text), source="page")
        except ParseError as error:
            try:
                page = await self._client.get("/rss" + path)
            except NotFound:  # the page exists, so "no such group" would be misleading
                raise error from None
            result = DealList(deals=parse_rss(page.text), source="rss", note=RSS_NOTE)
        await self._remember(result.deals, page, group, partial=result.source == "rss")
        return result

    async def _group(self, group: str) -> DealList:
        slug = group_slug(group)
        try:
            return await self._list(f"/groupe/{slug}", slug)
        except NotFound:
            raise NotFound(
                f"Dealabs has no group {slug!r}. Use the name in a dealabs.com/groupe/<name> URL."
            ) from None

    async def _remember(
        self, deals: list[Deal], page: Page, group: str | None = None, partial: bool = False
    ) -> None:
        """Save deals to memory. Live results must not fail because of it."""
        try:
            await asyncio.to_thread(self._store.record, deals, page.fetched_at, group, partial)
        except StoreError as error:
            logger.warning("%s", error)

    async def latest(self, limit: int) -> DealList:
        return _limited(await self._list("/tous"), limit)

    async def trending(self, limit: int) -> DealList:
        return _limited(await self._list("/tendance"), limit)

    async def group(self, group: str, limit: int) -> DealList:
        return _limited(await self._group(group), limit)

    async def deal(self, url: str) -> DealDetail:
        path = deal_path(url)
        try:
            page = await self._client.get(path)
        except NotFound:
            deal_id = re.split(r"[-/]", path)[-1]
            try:
                await asyncio.to_thread(self._store.mark_expired, deal_id)
            except StoreError as error:
                logger.warning("%s", error)
            raise
        deal = parse_deal_page(page.text)
        await self._remember([deal], page)
        return deal

    # --- searching ---

    async def find(
        self,
        query: str | None = None,
        group: str | None = None,
        max_price: float | None = None,
        merchant: str | None = None,
        min_temperature: float | None = None,
        memory_days: int = 7,
        limit: int = 10,
    ) -> DealList:
        if group:
            lists = [await self._group(group)]
            scope = f"the first page of the {group_slug(group)!r} group"
        else:
            lists = [await self._list(path) for path in LISTS]
            scope = "the latest and trending deals"

        # Later lists win: a trending RSS item has a temperature that a latest one lacks.
        live = {deal.id: deal for result in lists for deal in result.deals}
        note = f"Searched {len(live)} live deals ({scope})"
        recalled: list[PastDeal] = []
        if memory_days:
            try:
                recalled = [
                    deal
                    for deal in await self._recall(query, group, memory_days)
                    if deal.id not in live and self._may_be_active(deal)
                ]
                note += f" and deals remembered from the last {memory_days} days"
            except StoreError as error:
                logger.warning("%s", error)
                note += " but not the local memory, which is unavailable"
        note += ", not all of Dealabs."

        matches = [
            deal
            for deal in [*live.values(), *recalled]
            if not deal.expired and _matches(deal, query, max_price, merchant, min_temperature)
        ]
        matches.sort(key=lambda d: d.temperature if d.temperature is not None else float("-inf"))
        matches.reverse()
        deals = matches[:limit]

        if any(deal.last_seen for deal in deals):
            note += " Deals with a last_seen come from memory: check them with get_deal."
        if any(result.source == "rss" for result in lists):
            note += f" {RSS_NOTE}"
        sources = {result.source for result in lists}
        source = sources.pop() if len(sources) == 1 else "mixed"
        return DealList(deals=deals, source=source, note=note)

    async def history(
        self,
        query: str | None = None,
        group: str | None = None,
        max_price: float | None = None,
        merchant: str | None = None,
        days: int = 90,
        limit: int = 10,
    ) -> History:
        found = [
            deal
            for deal in await self._recall(query, group, days)
            if _matches(deal, query, max_price, merchant, None)
        ]
        found.sort(key=lambda d: d.published_at or d.first_seen, reverse=True)
        deals = found[:limit]
        for deal in deals:
            deal.price_history = await asyncio.to_thread(self._store.prices, deal.id)
        return History(deals=deals, note=f"{len(found)} matches. {await self.memory_status()}")

    async def _recall(self, query: str | None, group: str | None, days: int) -> list[PastDeal]:
        since = self._client.now() - timedelta(days=days)
        slug = group_slug(group) if group else None
        return await asyncio.to_thread(self._store.search, since, query or "", slug)

    def _may_be_active(self, deal: Deal) -> bool:
        return deal.expires_at is None or deal.expires_at > self._client.now()

    # --- memory ---

    async def memory_status(self) -> str:
        stats = await asyncio.to_thread(self._store.stats)
        if stats.since is None:
            return "The local memory is empty: it fills up as deals are listed."
        return f"The local memory holds {stats.deals} deals seen since {stats.since:%Y-%m-%d}."

    async def collect(self, groups: list[str]) -> list[str]:
        """Read the main lists and some groups into memory. Returns what went wrong."""
        problems = []
        for path in LISTS:
            try:
                await self._list(path)
            except DealabsError as error:
                problems.append(f"{path}: {error}")
        for group in groups:
            try:
                await self._group(group)
            except DealabsError as error:
                problems.append(f"{group}: {error}")
        return problems


def _limited(result: DealList, limit: int) -> DealList:
    return result.model_copy(update={"deals": result.deals[:limit]})


def _matches(
    deal: Deal,
    query: str | None,
    max_price: float | None,
    merchant: str | None,
    min_temperature: float | None,
) -> bool:
    if max_price is not None:
        cost = deal.pay_now if deal.pay_now is not None else deal.price
        if cost is None or cost > max_price:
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

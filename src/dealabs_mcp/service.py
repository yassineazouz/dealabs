"""What the tools do, independent of MCP."""

import asyncio
import logging
import re
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from statistics import median
from typing import Literal

from .client import DealabsClient, Page, deal_path
from .errors import (
    Blocked,
    DealabsError,
    FetchError,
    InvalidInput,
    NotFound,
    ParseError,
    StoreError,
)
from .models import (
    Alert,
    AlertList,
    AlertStatus,
    Criteria,
    Deal,
    DealDetail,
    DealList,
    History,
    NewAlert,
    PastDeal,
    PriceCheck,
    PriceDrop,
    PriceDropList,
)
from .notify import alert_message
from .parsers import parse_deal_page, parse_listing, parse_rss
from .store import DealStore
from .text import fold, words

RSS_NOTE = (
    "The Dealabs page could not be read, so this comes from RSS: "
    "original prices, shipping, expiry and most temperatures are missing."
)
LISTS = ("/tous", "/tendance")
ALERT_NOTE = (
    "Alerts are checked, and notifications shown, each time `dealabs-mcp collect` runs on this "
    "machine."
)
ALERT_DEALS = 5  # shown per alert

logger = logging.getLogger(__name__)


def group_slug(group: str) -> str:
    """Turn 'High-Tech' or a /groupe/ URL into the slug Dealabs uses."""
    name = re.split(r"[?#]", fold(group.strip()), maxsplit=1)[0]
    name = name.rstrip("/").rsplit("/groupe/", 1)[-1]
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
        deal_id = re.split(r"[-/]", path)[-1]
        try:
            page = await self._client.get(path)
            deal = parse_deal_page(page.text)
        except NotFound:
            try:
                await asyncio.to_thread(self._store.mark_expired, deal_id)
            except StoreError as error:
                logger.warning("%s", error)
            raise
        except (Blocked, FetchError, ParseError) as error:
            if recalled := await self._recall_one(deal_id):
                return DealDetail(
                    **recalled.model_dump(include=set(Deal.model_fields)),
                    groups=[recalled.group] if recalled.group else [],
                    note=f"Could not read Dealabs ({error}); showing what is in local memory "
                    "(no description, may be outdated).",
                )
            raise
        await self._remember([deal], page)
        return deal

    async def _recall_one(self, deal_id: str) -> PastDeal | None:
        try:
            return await asyncio.to_thread(self._store.get, deal_id)
        except StoreError as error:
            logger.warning("%s", error)
            return None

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
        exclude: str | None = None,
        kind: Literal["deal", "voucher"] | None = None,
    ) -> DealList:
        criteria = Criteria(
            query=query,
            max_price=max_price,
            merchant=merchant,
            min_temperature=min_temperature,
            exclude=exclude,
            kind=kind,
        )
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
            if not deal.expired and _matches(deal, criteria)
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
        kind: Literal["deal", "voucher"] | None = None,
    ) -> History:
        criteria = Criteria(query=query, max_price=max_price, merchant=merchant, kind=kind)
        found = [
            deal for deal in await self._recall(query, group, days) if _matches(deal, criteria)
        ]
        found.sort(key=lambda d: d.published_at or d.first_seen, reverse=True)
        deals = found[:limit]
        for deal in deals:
            deal.price_history = await asyncio.to_thread(self._store.prices, deal.id)
        return History(deals=deals, note=f"{len(found)} matches. {await self.memory_status()}")

    async def price_check(
        self,
        query: str,
        price: float | None = None,
        group: str | None = None,
        merchant: str | None = None,
        exclude: str | None = None,
        days: int = 180,
    ) -> PriceCheck:
        clean_query = " ".join(words(query))
        if not clean_query:
            raise InvalidInput("Expected at least one word to compare prices for.")
        criteria = Criteria(query=clean_query, merchant=merchant, exclude=exclude)
        found = [
            deal
            for deal in await self._recall(clean_query, group, days)
            if deal.kind == "deal" and deal.pay_now is not None and _matches(deal, criteria)
        ]
        status = await self.memory_status()
        if not found:
            return PriceCheck(
                query=clean_query,
                price=price,
                sample_size=0,
                note=f"No past deals with a known checkout price in the last {days} days. {status}",
            )
        costs = [deal.pay_now for deal in found if deal.pay_now is not None]
        low, med, high = round(min(costs), 2), round(median(costs), 2), round(max(costs), 2)
        lowest = min(
            found, key=lambda d: (d.pay_now, -(d.published_at or d.first_seen).timestamp())
        )
        recent = sorted(found, key=lambda d: d.published_at or d.first_seen, reverse=True)[:5]
        cheaper = sum(1 for cost in costs if cost < price) if price is not None else None
        if price is None:
            summary = (
                f"{len(found)} past deals in the last {days} days: {low}€–{high}€ (median {med}€)."
            )
        elif price < low:
            summary = (
                f"{price}€ beats the lowest remembered price "
                f"({low}€, median {med}€ across {len(found)} deals)."
            )
        elif price == low:
            summary = (
                f"{price}€ matches the lowest remembered price "
                f"({low}€, median {med}€ across {len(found)} deals)."
            )
        elif price <= med:
            summary = (
                f"{price}€ is below the median ({med}€; "
                f"{cheaper} of {len(found)} deals were cheaper, lowest {low}€)."
            )
        else:
            summary = (
                f"{price}€ is above the median ({med}€; "
                f"{cheaper} of {len(found)} deals were cheaper, lowest {low}€)."
            )
        return PriceCheck(
            query=clean_query,
            price=price,
            sample_size=len(found),
            min_price=low,
            median_price=med,
            max_price=high,
            cheaper_count=cheaper,
            lowest=lowest,
            recent=recent,
            note=f"{summary} {status}",
        )

    async def price_drops(
        self,
        query: str | None = None,
        group: str | None = None,
        merchant: str | None = None,
        days: int = 14,
        limit: int = 10,
    ) -> PriceDropList:
        since = self._client.now() - timedelta(days=days)
        slug = group_slug(group) if group else None
        criteria = Criteria(query=query, merchant=merchant)
        changed = await asyncio.to_thread(self._store.price_changed, since, query or "", slug)
        drops: list[PriceDrop] = []
        for deal in changed:
            if deal.expired or not self._may_be_active(deal) or not _matches(deal, criteria):
                continue
            if len(deal.price_history) < 2:
                continue
            initial, latest = deal.price_history[0], deal.price_history[-1]
            if latest.price >= initial.price:
                continue
            drop_euros = round(initial.price - latest.price, 2)
            drop_percent = (
                round((drop_euros / initial.price) * 100, 1) if initial.price > 0 else None
            )
            drops.append(
                PriceDrop(
                    deal=deal,
                    previous_price=initial.price,
                    current_price=latest.price,
                    drop_euros=drop_euros,
                    drop_percent=drop_percent,
                    dropped_at=latest.seen_at,
                )
            )
        drops.sort(key=lambda d: d.dropped_at, reverse=True)
        status = await self.memory_status()
        return PriceDropList(
            drops=drops[:limit],
            note=f"{len(drops)} active price drops in the last {days} days. {status}",
        )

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

    async def collect(self, groups: list[str], notify: Callable[[str, str], None]) -> list[str]:
        """Read the main lists and some groups into memory, then check the alerts.

        Deals found for an alert are passed to notify as a title and a body. Returns what went
        wrong.
        """
        started = self._client.now()
        alerts = [
            alert for alert in await asyncio.to_thread(self._store.alerts) if not alert.paused
        ]
        problems = []
        lists_read = True
        for path in LISTS:
            try:
                await self._list(path)
            except DealabsError as error:
                problems.append(f"{path}: {error}")
                lists_read = False
        for group in groups:
            try:
                await self._group(group)
            except DealabsError as error:
                problems.append(f"{group}: {error}")

        group_read: dict[tuple[str, bool], bool] = {}
        for alert in alerts:
            complete = lists_read
            if slug := alert.criteria.group:
                source = (slug, alert.criteria.min_temperature is not None)
                if source not in group_read:
                    try:
                        await self._alert_group(*source)
                        group_read[source] = True
                    except DealabsError as error:
                        problems.append(f"{slug}: {error}")
                        group_read[source] = False
                complete = group_read[source]
            try:
                await self._check_alert(alert, started, complete, notify)
            except DealabsError as error:
                problems.append(f"Alert {alert.name!r}: {error}")
        return problems

    # --- alerts ---

    async def create_alert(
        self,
        name: str,
        query: str | None = None,
        group: str | None = None,
        max_price: float | None = None,
        merchant: str | None = None,
        min_temperature: float | None = None,
        exclude: str | None = None,
        kind: Literal["deal", "voucher"] | None = None,
    ) -> NewAlert:
        name = name.strip()
        if not name:
            raise InvalidInput("The alert needs a name.")
        criteria = _alert_criteria(
            query, group, max_price, merchant, min_temperature, exclude, kind
        )
        found = await self._current_matches(criteria)
        alert = await asyncio.to_thread(
            self._store.add_alert,
            name,
            criteria,
            self._client.now(),
            [deal.id for deal in found],
        )
        note = f"{len(found)} current matches. {ALERT_NOTE}"
        return NewAlert(alert=alert, deals=found[:ALERT_DEALS], note=note)

    async def update_alert(
        self,
        alert_id: int,
        name: str | None = None,
        query: str | None = None,
        group: str | None = None,
        max_price: float | None = None,
        merchant: str | None = None,
        min_temperature: float | None = None,
        exclude: str | None = None,
        paused: bool | None = None,
        clear: Iterable[str] = (),
        kind: Literal["deal", "voucher"] | None = None,
    ) -> NewAlert:
        """Change what is given, remove the criteria named in clear, keep the rest."""
        current = await asyncio.to_thread(self._store.alert, alert_id)
        changes = {
            key: value
            for key, value in {
                "query": query,
                "group": group,
                "max_price": max_price,
                "merchant": merchant,
                "min_temperature": min_temperature,
                "exclude": exclude,
                "kind": kind,
            }.items()
            if value is not None
        }
        clear = set(clear)
        if unknown := clear - set(Criteria.model_fields):
            raise InvalidInput(f"Alerts have no criterion {sorted(unknown)[0]!r}.")
        if both := clear & changes.keys():
            raise InvalidInput(f"{sorted(both)[0]!r} cannot be both changed and cleared.")
        fields = {**current.criteria.model_dump(), **dict.fromkeys(clear), **changes}
        criteria = _alert_criteria(**fields)
        name = current.name if name is None else name.strip()
        if not name:
            raise InvalidInput("The alert needs a name.")
        paused = current.paused if paused is None else paused

        # Like a new alert, a changed or resumed one does not announce what is already there.
        resumed = current.paused and not paused
        found: list[Deal] = []
        if not paused and (resumed or criteria != current.criteria):
            found = await self._current_matches(criteria)
        alert = await asyncio.to_thread(
            self._store.update_alert,
            alert_id,
            name,
            criteria,
            paused,
            self._client.now(),
            [deal.id for deal in found],
            resumed,
        )
        if paused:
            note = "Paused: `dealabs-mcp collect` skips this alert until it is resumed."
        else:
            note = f"{len(found)} current matches. {ALERT_NOTE}"
        return NewAlert(alert=alert, deals=found[:ALERT_DEALS], note=note)

    async def _current_matches(self, criteria: Criteria) -> list[Deal]:
        if criteria.group:  # so that the first check does not announce what is already there
            await self._alert_group(criteria.group, criteria.min_temperature is not None)
        return (await self.find(**criteria.model_dump(), limit=10_000)).deals

    async def alerts(self) -> AlertList:
        alerts = [
            AlertStatus(
                **dict(alert),
                deals=await asyncio.to_thread(self._store.alert_deals, alert.id, ALERT_DEALS),
            )
            for alert in await asyncio.to_thread(self._store.alerts)
        ]
        return AlertList(alerts=alerts, note=ALERT_NOTE)

    async def delete_alert(self, alert_id: int) -> AlertList:
        await asyncio.to_thread(self._store.delete_alert, alert_id)
        return await self.alerts()

    async def _alert_group(self, slug: str, hottest: bool) -> None:
        """Read a group's newest deals, or its hottest, into memory."""
        if not hottest:
            # Group pages start with the hottest deals, so a new one shows up in RSS first. RSS
            # has no temperatures.
            try:
                page = await self._client.get(f"/rss/groupe/{slug}")
                await self._remember(parse_rss(page.text), page, slug, partial=True)
                return
            except (NotFound, ParseError):
                pass  # many groups have no RSS feed
        await self._group(slug)

    async def _check_alert(
        self,
        alert: Alert,
        started: datetime,
        complete: bool,
        notify: Callable[[str, str], None],
    ) -> None:
        since = alert.last_checked or alert.created_at
        criteria = alert.criteria
        seen = await asyncio.to_thread(
            self._store.search, since, criteria.query or "", criteria.group
        )
        known = await asyncio.to_thread(self._store.alert_hits, alert.id)
        new = [
            deal
            for deal in seen
            if deal.id not in known
            and not deal.expired
            and self._may_be_active(deal)
            and _matches(deal, criteria)
        ]
        if new:
            new.sort(key=lambda d: d.published_at or d.first_seen, reverse=True)
            # Remembered only once shown: if this fails, the next check tries again.
            await asyncio.to_thread(notify, *alert_message(alert, new))
            await asyncio.to_thread(
                self._store.add_alert_hits, alert.id, [deal.id for deal in new], started
            )
        if complete:
            await asyncio.to_thread(self._store.mark_checked, alert.id, started)


def _limited(result: DealList, limit: int) -> DealList:
    return result.model_copy(update={"deals": result.deals[:limit]})


def _alert_criteria(
    query: str | None = None,
    group: str | None = None,
    max_price: float | None = None,
    merchant: str | None = None,
    min_temperature: float | None = None,
    exclude: str | None = None,
    kind: Literal["deal", "voucher"] | None = None,
) -> Criteria:
    criteria = Criteria(
        query=" ".join(words(query)) or None,
        group=group_slug(group) if group and group.strip() else None,
        max_price=max_price,
        merchant=(merchant or "").strip() or None,
        min_temperature=min_temperature,
        exclude=" ".join(words(exclude)) or None,
        kind=kind,
    )
    if not (criteria.query or criteria.group or criteria.merchant):
        raise InvalidInput("An alert needs a query, a group or a merchant.")
    return criteria


def _matches(deal: Deal, criteria: Criteria) -> bool:
    """Whether a deal satisfies the criteria, apart from its group."""
    if criteria.kind and deal.kind != criteria.kind:
        return False
    if criteria.max_price is not None:
        # Without pay_now, the price leaves out credits of unknown amount: it would be too low.
        if deal.pay_now is None or deal.pay_now > criteria.max_price:
            return False
    if criteria.min_temperature is not None and (
        deal.temperature is None or deal.temperature < criteria.min_temperature
    ):
        return False
    if criteria.merchant and fold(criteria.merchant.strip()) not in fold(deal.merchant or ""):
        return False
    # Not the summary: memory does not keep it, and alerts must match as find_deals did.
    haystack = fold(" ".join(filter(None, [deal.title, deal.merchant, deal.group])))

    def has(word: str) -> bool:
        # It must start a word in the deal: "tele" finds "téléviseur", "or" skips "Ford".
        return re.search(rf"(?<!\w){re.escape(word)}", haystack) is not None

    return all(map(has, words(criteria.query))) and not any(map(has, words(criteria.exclude)))

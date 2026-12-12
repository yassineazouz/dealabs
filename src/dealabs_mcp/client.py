"""The only module that talks to the network.

It opens an allowlist of public Dealabs pages, one request at a time, at a slow pace, and backs
off when Dealabs refuses a request.
"""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import httpx

from .errors import Blocked, FetchError, InvalidInput, NotFound
from .parsers import BASE_URL

LIST_TTL = 5 * 60
DEAL_TTL = 15 * 60
MIN_INTERVAL = 2.0
BLOCK_SECONDS = 10 * 60
MAX_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
MAX_CACHE_ENTRIES = 64
USER_AGENT = "dealabs-mcp/0.1 (personal use)"

_HOSTS = {"www.dealabs.com", "dealabs.com"}
_LIST_PATH = re.compile(r"(?:/rss)?/(?:tous|tendance|groupe/[a-z0-9-]+)")
_DEAL_PATH = re.compile(r"/(?:bons-plans|codes-promo)/(?:[a-z0-9-]+-)?\d+")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Page:
    text: str
    fetched_at: datetime


def is_allowed(path: str) -> bool:
    return bool(_LIST_PATH.fullmatch(path) or _DEAL_PATH.fullmatch(path))


def deal_path(url: str) -> str:
    """Return the path of a Dealabs deal URL, path or numeric ID, dropping query and fragment."""
    raw = url.strip()
    if re.fullmatch(r"\d+", raw):
        raw = f"/bons-plans/{raw}"
    if raw.startswith(("www.dealabs.com/", "dealabs.com/")):
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        if parts.scheme:
            valid = parts.scheme in ("http", "https") and parts.netloc in _HOSTS
        else:
            valid = not parts.netloc and raw.startswith("/") and not raw.startswith("//")
    except ValueError:
        valid = False
    if not valid or not _DEAL_PATH.fullmatch(parts.path):
        raise InvalidInput(
            "Expected a Dealabs deal URL such as https://www.dealabs.com/bons-plans/some-deal-123."
        )
    # Dealabs answers 410 to a path without a slug, but redirects any slug to the deal's page,
    # whether it is a deal or a voucher.
    return re.sub(r"/(\d+)$", r"/a-\1", parts.path)


class DealabsClient:
    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._http = httpx.AsyncClient(
            transport=transport, timeout=15, headers={"User-Agent": USER_AGENT}
        )
        self.now = now
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._cache: dict[str, tuple[float, Page]] = {}
        self._next_request = 0.0
        self._blocked_until = 0.0

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get(self, path: str) -> Page:
        if not is_allowed(path):
            raise InvalidInput(f"This server does not open {path!r}.")
        async with self._lock:
            cached = self._cache.get(path)
            if cached and cached[0] > self._clock():
                return cached[1]
            page = Page(await self._fetch(path), self.now())
            if page.text.strip():  # Dealabs sometimes answers 200 with an empty body
                self._remember(path, page)
            return page

    def _remember(self, path: str, page: Page) -> None:
        self._cache.pop(path, None)
        while len(self._cache) >= MAX_CACHE_ENTRIES:
            del self._cache[next(iter(self._cache))]
        ttl = LIST_TTL if _LIST_PATH.fullmatch(path) else DEAL_TTL
        self._cache[path] = (self._clock() + ttl, page)

    async def _fetch(self, path: str) -> str:
        for _ in range(MAX_REDIRECTS + 1):
            status, headers, text = await self._request(path)
            if status in (301, 302, 303, 307, 308):
                path = self._redirect_path(path, headers.get("location", ""))
                continue
            if status in (404, 410):
                raise NotFound(f"Dealabs has no page at {path}.")
            if status != 200:
                raise FetchError(f"Dealabs answered with HTTP {status}. Try again later.")
            return text
        raise FetchError("Dealabs redirected too many times.")

    @staticmethod
    def _redirect_path(path: str, location: str) -> str:
        target = urlsplit(urljoin(BASE_URL + path, location))
        if target.scheme != "https" or target.netloc not in _HOSTS or not is_allowed(target.path):
            raise FetchError("Dealabs redirected to a page this server does not open.")
        return target.path

    async def _request(self, path: str) -> tuple[int, httpx.Headers, str]:
        wait = self._blocked_until - self._clock()
        if wait > 0:
            raise Blocked(f"Dealabs refused a recent request. Try again in {wait / 60:.0f} min.")
        delay = self._next_request - self._clock()
        if delay > 0:
            await self._sleep(delay)
        try:
            async with self._http.stream("GET", BASE_URL + path) as response:
                if response.status_code in (403, 429):
                    seconds = self._retry_after(response.headers)
                    self._blocked_until = self._clock() + seconds
                    raise Blocked(
                        f"Dealabs refused the request (HTTP {response.status_code}). "
                        f"No further requests will be sent for {seconds / 60:.0f} min."
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise FetchError("The Dealabs page is too large.")
                text = body.decode("utf-8", errors="replace")
                return response.status_code, response.headers, text
        except httpx.HTTPError as error:
            raise FetchError(f"Could not reach Dealabs ({type(error).__name__}).") from error
        finally:
            self._next_request = self._clock() + MIN_INTERVAL

    @staticmethod
    def _retry_after(headers: httpx.Headers) -> float:
        value = headers.get("retry-after", "")
        return max(BLOCK_SECONDS, int(value)) if value.isdecimal() else BLOCK_SECONDS

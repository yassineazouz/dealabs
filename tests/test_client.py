import httpx
import pytest

from dealabs_mcp.client import (
    BLOCK_SECONDS,
    DEAL_TTL,
    LIST_TTL,
    MAX_BYTES,
    MIN_INTERVAL,
    deal_path,
    is_allowed,
)
from dealabs_mcp.errors import Blocked, FetchError, InvalidInput, NotFound

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "path",
    ["/tous", "/tendance", "/groupe/high-tech", "/rss/tous", "/bons-plans/a-1", "/codes-promo/b-2"],
)
async def test_allowed_paths(path):
    assert is_allowed(path)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/graphql",
        "/search",
        "/rest-api/x",
        "/visit/1",
        "/tous?page=2",
        "/groupe/../graphql",
        "/groupe/a/b",
        "/codes-promo/api/1",
        "/codes-promo/clickout/1",
        "/bons-plans/a-1/../../graphql",
        "/tous\n",
        "//evil.example/tous",
    ],
)
async def test_other_paths_are_never_requested(dealabs, path):
    with pytest.raises(InvalidInput):
        await dealabs.client.get(path)
    assert dealabs.requests == []


async def test_deal_path_drops_query():
    assert deal_path(" https://www.dealabs.com/bons-plans/a-1?utm=x#c ") == "/bons-plans/a-1"
    assert deal_path("https://dealabs.com/codes-promo/b-2") == "/codes-promo/b-2"
    assert deal_path("http://www.dealabs.com/bons-plans/a-1") == "/bons-plans/a-1"
    assert deal_path("www.dealabs.com/bons-plans/a-1?x=1") == "/bons-plans/a-1"
    assert deal_path("dealabs.com/codes-promo/b-2#top") == "/codes-promo/b-2"
    assert deal_path("/bons-plans/a-1?utm=x") == "/bons-plans/a-1"
    # Without a slug, Dealabs answers 410; with any slug, it redirects to the deal.
    assert deal_path("12345") == "/bons-plans/a-12345"
    assert deal_path("/codes-promo/12345") == "/codes-promo/a-12345"
    assert deal_path("https://www.dealabs.com/bons-plans/tv-55-pouces-4k-12345") == (
        "/bons-plans/tv-55-pouces-4k-12345"
    )


@pytest.mark.parametrize(
    "url",
    [
        "",
        "a-1",
        "//www.dealabs.com/bons-plans/a-1",
        "https://evil.example/bons-plans/a-1",
        "https://www.dealabs.com.evil.example/bons-plans/a-1",
        "https://www.dealabs.com@evil.example/bons-plans/a-1",
        "https://www.dealabs.com:8443/bons-plans/a-1",
        "https://www.dealabs.com/graphql",
        "https://[broken/bons-plans/a-1",
    ],
)
async def test_bad_deal_urls(url):
    with pytest.raises(InvalidInput):
        deal_path(url)


@pytest.mark.parametrize(("path", "ttl"), [("/tous", LIST_TTL), ("/bons-plans/a-1", DEAL_TTL)])
async def test_cache(dealabs, path, ttl):
    dealabs.pages[path] = "one"
    assert (await dealabs.client.get(path)).text == "one"
    dealabs.pages[path] = "two"
    dealabs.now += ttl - 1
    assert (await dealabs.client.get(path)).text == "one"
    dealabs.now += 2
    assert (await dealabs.client.get(path)).text == "two"


async def test_empty_answer_is_not_cached(dealabs):
    dealabs.pages["/tous"] = ""
    assert (await dealabs.client.get("/tous")).text == ""
    dealabs.pages["/tous"] = "ok"
    assert (await dealabs.client.get("/tous")).text == "ok"


async def test_requests_are_spaced_out(dealabs):
    dealabs.pages.update({"/tous": "a", "/tendance": "b"})
    await dealabs.client.get("/tous")
    await dealabs.client.get("/tendance")
    first, second = dealabs.request_times
    assert second - first >= MIN_INTERVAL


async def test_requests_identify_themselves(dealabs):
    dealabs.pages["/tous"] = "a"
    await dealabs.client.get("/tous")
    assert dealabs.requests[0].headers["user-agent"].startswith("dealabs-mcp/")


@pytest.mark.parametrize("status", [403, 429])
async def test_refusal_stops_requests_but_not_the_cache(dealabs, status):
    dealabs.pages.update({"/tous": "cached", "/tendance": httpx.Response(status)})
    await dealabs.client.get("/tous")
    for _ in range(3):
        with pytest.raises(Blocked):
            await dealabs.client.get("/tendance")
    assert dealabs.paths == ["/tous", "/tendance"]
    assert (await dealabs.client.get("/tous")).text == "cached"

    dealabs.now += BLOCK_SECONDS + 1
    dealabs.pages["/tendance"] = "ok"
    assert (await dealabs.client.get("/tendance")).text == "ok"


async def test_retry_after_is_respected(dealabs):
    dealabs.pages["/tous"] = httpx.Response(429, headers={"retry-after": "3600"})
    with pytest.raises(Blocked):
        await dealabs.client.get("/tous")
    dealabs.now += 3500
    with pytest.raises(Blocked):
        await dealabs.client.get("/tous")
    assert len(dealabs.requests) == 1


async def test_redirect_to_allowed_page_is_followed(dealabs):
    dealabs.pages["/groupe/ps5"] = httpx.Response(301, headers={"location": "/groupe/playstation"})
    dealabs.pages["/groupe/playstation"] = "ok"
    assert (await dealabs.client.get("/groupe/ps5")).text == "ok"


@pytest.mark.parametrize(
    "location", ["https://evil.example/tous", "/graphql", "http://www.dealabs.com/tous", ""]
)
async def test_other_redirects_are_refused(dealabs, location):
    dealabs.pages["/groupe/a"] = httpx.Response(302, headers={"location": location})
    with pytest.raises(FetchError):
        await dealabs.client.get("/groupe/a")
    assert all(request.url.host == "www.dealabs.com" for request in dealabs.requests)
    assert "/graphql" not in dealabs.paths


@pytest.mark.parametrize(
    ("page", "error"),
    [
        (httpx.Response(404), NotFound),
        (httpx.Response(410), NotFound),
        (httpx.Response(500), FetchError),
        (httpx.ConnectTimeout("slow"), FetchError),
        ("x" * (MAX_BYTES + 1), FetchError),
    ],
)
async def test_failures(dealabs, page, error):
    dealabs.pages["/tous"] = page
    with pytest.raises(error):
        await dealabs.client.get("/tous")

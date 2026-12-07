import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))

from dealabs_mcp.client import DealabsClient  # noqa: E402
from dealabs_mcp.store import DealStore  # noqa: E402

START = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def own_memory(tmp_path, monkeypatch):
    """Keep tests away from the real memory."""
    monkeypatch.setenv("DEALABS_MCP_DB", str(tmp_path / "default.db"))


@pytest.fixture
def store(tmp_path):
    return DealStore(tmp_path / "memory" / "deals.db")


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FakeDealabs:
    """Serves canned responses by path and records requests; time only moves when told to."""

    def __init__(self):
        self.pages: dict[str, httpx.Response | str | Exception] = {}
        self.requests: list[httpx.Request] = []
        self.request_times: list[float] = []
        self.now = 1000.0
        self.client = DealabsClient(
            transport=httpx.MockTransport(self._respond),
            clock=lambda: self.now,
            sleep=self._sleep,
            now=lambda: self.date,
        )

    @property
    def date(self):
        return START + timedelta(seconds=self.now)

    @property
    def paths(self):
        return [request.url.path for request in self.requests]

    async def _sleep(self, seconds):
        self.now += seconds

    def _respond(self, request):
        self.requests.append(request)
        self.request_times.append(self.now)
        page = self.pages.get(request.url.path, httpx.Response(404))
        if isinstance(page, Exception):
            raise page
        if isinstance(page, str):
            return httpx.Response(200, text=page)
        return httpx.Response(page.status_code, headers=page.headers, content=page.content)


@pytest.fixture
def dealabs():
    return FakeDealabs()

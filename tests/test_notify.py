import json
import subprocess

import httpx
import pytest
from conftest import START

from dealabs_mcp import notify
from dealabs_mcp.errors import NotifyError
from dealabs_mcp.models import Alert, Criteria, Deal

ALERT = Alert(id=1, name="Mon\nalerte", criteria=Criteria(query="x"), created_at=START)


def deal(title="Écran", **fields):
    return Deal(id="1", kind="deal", title=title, url="https://example.test/1", **fields)


@pytest.fixture(autouse=True)
def no_webhook(monkeypatch):
    monkeypatch.delenv(notify.NOTIFY_URL_ENV, raising=False)


@pytest.fixture
def commands(monkeypatch):
    commands = []
    monkeypatch.setattr(
        subprocess, "run", lambda command, **kwargs: commands.append((command, kwargs))
    )
    return commands


@pytest.mark.parametrize(
    ("fields", "line"),
    [
        ({"price": 279.9}, "279,90 € · Écran"),
        ({"price": 1299}, "1 299 € · Écran"),
        ({"price": 0}, "Gratuit · Écran"),
        ({"price": 10, "shipping_price": 5}, "15 € · Écran"),
        ({}, "Écran"),
    ],
)
def test_price(fields, line):
    assert notify.alert_message(ALERT, [deal(**fields)])[1].splitlines()[0] == line


def test_control_characters_are_removed():
    title, body = notify.alert_message(ALERT, [deal("Écran\x00\x1b[31m\nOLED\ud800")])
    assert title == "Dealabs : Mon alerte"
    assert body.splitlines()[0] == "Écran [31m OLED"


def test_text_is_shown_as_is(commands):
    notify.send_desktop("--help", r"<b>A & B</b> l'écran \n", platform="linux")
    [(command, _)] = commands
    assert command[-3:] == ["--", "--help", r"&lt;b&gt;A &amp; B&lt;/b&gt; l'écran \\n"]


def test_macos_notification(commands):
    notify.send_desktop("Dealabs : OLED", 'Écran 27"', platform="darwin")
    [(command, _)] = commands
    assert command[0] == "osascript"
    assert command[-3:] == ["--", "Dealabs : OLED", 'Écran 27"']


def test_windows_notification(commands):
    notify.send_desktop("Dealabs : <OLED>", "A & B", platform="win32")
    [(command, kwargs)] = commands
    assert command[0] == "powershell"
    assert kwargs["env"]["DEALABS_TITLE"] == "Dealabs : &lt;OLED&gt;"
    assert kwargs["env"]["DEALABS_BODY"] == "A &amp; B"


def test_ntfy_webhook():
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200)

    notify.send_webhook(
        "https://ntfy.sh/mon-sujet", "Dealabs : Écran", "250 € · OLED", httpx.MockTransport(handler)
    )
    [req] = sent
    assert str(req.url) == "https://ntfy.sh/mon-sujet"
    assert req.content.decode("utf-8") == "250 € · OLED"
    assert "=?utf-8?" in req.headers["title"]


def test_discord_webhook():
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(204)

    notify.send_webhook(
        "https://discord.com/api/webhooks/123/secret",
        "Dealabs : OLED",
        "@everyone 250 €",
        httpx.MockTransport(handler),
    )
    [req] = sent
    assert json.loads(req.content) == {
        "content": "**Dealabs : OLED**\n@everyone 250 €",
        "allowed_mentions": {"parse": []},  # deal titles must not ping anyone
    }


def test_send_uses_env_webhook(monkeypatch):
    called = []
    monkeypatch.setenv(notify.NOTIFY_URL_ENV, "https://ntfy.sh/test")
    monkeypatch.setattr(notify, "send_webhook", lambda *args: called.append(args))
    notify.send("Title", "Body")
    assert called == [("https://ntfy.sh/test", "Title", "Body")]


def test_webhook_errors():
    with pytest.raises(NotifyError, match="Invalid"):
        notify.send_webhook("file:///etc/passwd", "a", "b")
    with pytest.raises(NotifyError) as error:
        notify.send_webhook(
            "https://discord.com/api/webhooks/123/secret-token",
            "a",
            "b",
            httpx.MockTransport(lambda _: httpx.Response(500)),
        )
    assert str(error.value) == (
        "The notification could not be sent: discord.com answered with HTTP 500."
    )
    assert error.value.__suppress_context__  # tracebacks do not show the URL either

    def unreachable(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with pytest.raises(NotifyError) as error:
        notify.send_webhook(
            "https://ntfy.sh/secret-topic", "a", "b", httpx.MockTransport(unreachable)
        )
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("notify-send"), subprocess.CalledProcessError(1, "notify-send"),
     subprocess.TimeoutExpired("notify-send", 10)],
)  # fmt: skip
def test_failures(monkeypatch, error):
    def run(*_, **__):
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(NotifyError):
        notify.send("a", "b")

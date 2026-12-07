import subprocess

import pytest
from conftest import START

from dealabs_mcp import notify
from dealabs_mcp.errors import NotifyError
from dealabs_mcp.models import Alert, Criteria, Deal

ALERT = Alert(id=1, name="Mon\nalerte", criteria=Criteria(query="x"), created_at=START)


def deal(title="Écran", **fields):
    return Deal(id="1", kind="deal", title=title, url="https://example.test/1", **fields)


@pytest.fixture
def commands(monkeypatch):
    commands = []
    monkeypatch.setattr(subprocess, "run", lambda command, **_: commands.append(command))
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
    notify.send("--help", r"<b>A & B</b> l'écran \n")
    [command] = commands
    assert command[-3:] == ["--", "--help", r"&lt;b&gt;A &amp; B&lt;/b&gt; l'écran \\n"]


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

"""Alert notifications: webhook (ntfy.sh, Discord) or desktop (Linux, macOS, Windows)."""

import html
import os
import subprocess
import sys
from collections.abc import Sequence
from email.header import Header
from urllib.parse import urlsplit

import httpx

from .errors import NotifyError
from .models import Alert, Deal

SHOWN = 3
NOTIFY_URL_ENV = "DEALABS_MCP_NOTIFY_URL"

_MACOS_SCRIPT = (
    "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
)
_WINDOWS_SCRIPT = (
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
    "ContentType = WindowsRuntime] > $null; "
    "$xml = [Windows.Data.Xml.Dom.XmlDocument]::new(); "
    "$xml.LoadXml(\"<toast><visual><binding template='ToastGeneric'>"
    "<text>$env:DEALABS_TITLE</text><text>$env:DEALABS_BODY</text>"
    '</binding></visual></toast>"); '
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Dealabs')"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($xml))"
)


def alert_message(alert: Alert, deals: Sequence[Deal]) -> tuple[str, str]:
    """The title and body announcing deals found for an alert. In French, like the deals."""
    lines = []
    for deal in deals[:SHOWN]:
        price = _price(deal.pay_now if deal.pay_now is not None else deal.price)
        lines += [" · ".join(filter(None, [price, _one_line(deal.title)])), deal.url]
    if len(deals) > SHOWN:
        lines.append(f"+ {len(deals) - SHOWN} de plus")
    return f"Dealabs : {_one_line(alert.name)}", "\n".join(lines)


def send(title: str, body: str) -> None:
    """Send a notification via DEALABS_MCP_NOTIFY_URL if set, otherwise on the local desktop."""
    if url := os.environ.get(NOTIFY_URL_ENV, "").strip():
        send_webhook(url, title, body)
        return
    send_desktop(title, body)


def send_webhook(
    url: str, title: str, body: str, transport: httpx.BaseTransport | None = None
) -> None:
    """POST a notification to an ntfy topic or a Discord webhook."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise NotifyError(f"Invalid {NOTIFY_URL_ENV}: expected an http(s) URL.")
    is_discord = parts.hostname in ("discord.com", "discordapp.com") and parts.path.startswith(
        "/api/webhooks/"
    )
    try:
        with httpx.Client(transport=transport, timeout=10) as client:
            if is_discord:
                content = f"**{title}**\n{body}"[:2000]
                # Deal titles must not ping anyone, e.g. with @everyone.
                payload = {"content": content, "allowed_mentions": {"parse": []}}
                response = client.post(url, json=payload)
            else:
                header_title = title if title.isascii() else Header(title, "utf-8").encode()
                response = client.post(
                    url, content=body.encode("utf-8"), headers={"Title": header_title}
                )
            response.raise_for_status()
    except httpx.HTTPStatusError as error:
        # Not the URL: webhook URLs hold a secret.
        raise NotifyError(
            f"The notification could not be sent: {parts.hostname} answered with HTTP "
            f"{error.response.status_code}."
        ) from None
    except httpx.HTTPError as error:
        raise NotifyError(
            f"The notification could not be sent to {parts.hostname}: {type(error).__name__}."
        ) from None


def send_desktop(title: str, body: str, platform: str | None = None) -> None:
    """Show a desktop notification. The text is displayed as is: no markup, options or escapes."""
    target = platform or sys.platform
    env = None
    if target == "darwin":
        command = ["osascript", "-e", _MACOS_SCRIPT, "--", title, body]
    elif target == "win32":
        command = ["powershell", "-NoProfile", "-Command", _WINDOWS_SCRIPT]
        env = {
            **os.environ,
            "DEALABS_TITLE": html.escape(title),
            "DEALABS_BODY": html.escape(body),
        }
    else:
        # notify-send expands backslashes in the body, and desktops read it as markup.
        escaped = html.escape(body, quote=False).replace("\\", "\\\\")
        command = ["notify-send", "--app-name=Dealabs", "--", title, escaped]
    try:
        subprocess.run(command, check=True, timeout=10, capture_output=True, env=env)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise NotifyError(f"The notification could not be shown: {error}") from error


def _one_line(text: str) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def _price(euros: float | None) -> str | None:
    if euros is None:
        return None
    if euros == 0:
        return "Gratuit"
    amount = f"{euros:,.2f}".removesuffix(".00")
    return amount.replace(",", " ").replace(".", ",") + " €"

"""Desktop notifications, through the notify-send command found on Linux desktops."""

import html
import subprocess
from collections.abc import Sequence

from .errors import NotifyError
from .models import Alert, Deal

SHOWN = 3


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
    """Show a notification. The text is displayed as is: no markup, options or escapes."""
    # notify-send expands backslashes in the body, and desktops read it as markup.
    body = html.escape(body, quote=False).replace("\\", "\\\\")
    try:
        subprocess.run(
            ["notify-send", "--app-name=Dealabs", "--", title, body],
            check=True,
            timeout=10,
            capture_output=True,
        )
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

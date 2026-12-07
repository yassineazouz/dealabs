"""What a deal really costs at checkout.

Dealabs shows the price after everything the buyer gets back, even weeks later. A title such as
"Console (via 50€ sur la carte)" at 350€ means paying 400€ now. These credits are only described in
the title, so this is an estimate.
"""

import re
from typing import Literal

from pydantic import BaseModel, Field

from .text import fold

Kind = Literal["rebate", "loyalty", "voucher", "trade_in"]

# What marks a part of a title as describing how the price is reached.
_CONDITIONS = re.compile(r"\b(?:via|odr|apres|cagnott\w*)\b")
_SEPARATOR = re.compile(r",(?!\d)|&|\+|\bet\b|\s-\s")
_AMOUNT = re.compile(r"(\d{1,3}(?: \d{3})+|\d+)(?:[.,](\d{1,2}))?\s*(?:€|euros?\b)")
_KINDS: list[tuple[Kind, re.Pattern[str]]] = [
    ("trade_in", re.compile(r"\breprise\b")),
    ("rebate", re.compile(r"\bodr\b|rembours|cashback")),
    ("voucher", re.compile(r"\bbons? d.?achats?\b|\b(?:cheques?|cartes?) cadeaux?\b")),
    ("loyalty", re.compile(r"cagnott|fidelite|avantage carte")),
]
_CARD = re.compile(r"\bcarte\b")  # too vague to count unless it comes with an amount


class LaterCredit(BaseModel):
    """Money that comes back after paying, or only under a condition."""

    kind: Kind = Field(
        description="rebate: refunded after a claim; loyalty: credited on a store card; "
        "voucher: store credit; trade_in: only when handing in an old device."
    )
    amount: float | None = Field(description="Euros; null when the title does not say.")


def later_credits(title: str) -> list[LaterCredit]:
    text = fold(title)
    parts = re.findall(r"\(([^()]*)\)", text)
    rest = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", text)
    if match := re.search(r"\bvia\b.*", rest):
        parts.append(match[0])

    credits = []
    for part in parts:
        if not _CONDITIONS.search(part):
            continue
        for clause in _SEPARATOR.split(part):
            amount = _amount(clause)
            kind = next((kind for kind, words in _KINDS if words.search(clause)), None)
            if kind is None and amount is not None and _CARD.search(clause):
                kind = "loyalty"
            if kind:
                credits.append(LaterCredit(kind=kind, amount=amount))
    return credits


def _amount(text: str) -> float | None:
    match = _AMOUNT.search(text)
    return float(f"{match[1].replace(' ', '')}.{match[2] or 0}") if match else None


def pay_now(
    price: float | None, shipping: float | None, credits: list[LaterCredit]
) -> float | None:
    """The amount due at checkout, or None when it cannot be worked out."""
    if price is None:
        return None
    total = price + (shipping or 0)
    for credit in credits:
        if credit.amount is None:
            return None
        total += credit.amount
    return round(total, 2)

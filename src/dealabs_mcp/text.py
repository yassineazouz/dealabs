"""Text comparisons."""

import unicodedata


def fold(text: str) -> str:
    """Lowercase without accents, for comparisons."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def words(text: str | None) -> list[str]:
    """The folded words of a query; commas between them are ignored."""
    return [word for word in (w.strip(",;") for w in fold(text or "").split()) if word]

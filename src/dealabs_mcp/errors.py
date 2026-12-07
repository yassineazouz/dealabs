"""Errors whose messages are safe and useful to show to the model."""


class DealabsError(Exception):
    """Base class for anticipated failures."""


class InvalidInput(DealabsError):
    """An argument is malformed or points outside the allowed Dealabs pages."""


class NotFound(DealabsError):
    """Dealabs has no such page."""


class Blocked(DealabsError):
    """Dealabs refused the request; the server backs off instead of retrying."""


class FetchError(DealabsError):
    """The network or Dealabs failed."""


class StoreError(DealabsError):
    """The local memory cannot be read or written."""


class NotifyError(DealabsError):
    """A desktop notification could not be shown."""


class ParseError(DealabsError):
    """A response did not have the expected structure."""

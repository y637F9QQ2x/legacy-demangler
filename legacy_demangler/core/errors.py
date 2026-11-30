"""Exceptions raised by the demanglers.

Every parser in :mod:`legacy_demangler.core` either returns a result or raises
:class:`ParseError` (or its subclass :class:`LimitExceeded`).  No other exception
type is part of the contract; the fuzz tests enforce this.
"""

from __future__ import annotations

from typing import Optional

__all__ = ["Cancelled", "DemangleError", "LimitExceeded", "ParseError", "StateError"]


class DemangleError(Exception):
    """Base class of all exceptions raised by this package."""


class ParseError(DemangleError, ValueError):
    """The input is not a valid mangled name for the scheme being parsed."""

    def __init__(self, message: str, position: Optional[int] = None) -> None:
        self.message = message
        self.position = position
        if position is None:
            super().__init__(message)
        else:
            super().__init__(f"{message} (at offset {position})")


class LimitExceeded(ParseError):
    """A hard resource cap (length, nesting depth, work or output size) was hit."""


class StateError(DemangleError, ValueError):
    """Stored plugin state could not be read."""


class Cancelled(DemangleError):
    """A long-running operation was cancelled by the user."""

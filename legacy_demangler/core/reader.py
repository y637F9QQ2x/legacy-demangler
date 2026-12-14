"""Bounds-checked cursor over a mangled name, input validation and hard caps.

Mangled names are short ASCII strings, so :class:`ByteReader` works on ``str``
(``bytes`` input is decoded as ASCII by :func:`check_symbol`).  Every read is
bounds checked: reading past the end raises :class:`~.errors.ParseError`, and
:meth:`ByteReader.peek` returns :data:`EOF` (a NUL character, which validated
input never contains) instead of raising.

:class:`Budget` bounds the work a single demangling may do: nesting depth,
number of steps and output length.  A budget belongs to one call; nothing here
is global or shared between calls.
"""

from __future__ import annotations

from typing import Optional, Union

from .errors import LimitExceeded, ParseError

__all__ = [
    "AUTOMATIC_STEPS_BASE",
    "AUTOMATIC_STEPS_PER_CHAR",
    "EOF",
    "MAX_DEPTH",
    "MAX_NUMBER_DIGITS",
    "MAX_OUTPUT_LENGTH",
    "MAX_STEPS",
    "MAX_SYMBOL_LENGTH",
    "Budget",
    "ByteReader",
    "automatic_steps",
    "check_symbol",
]

#: Longest accepted mangled name (characters).
MAX_SYMBOL_LENGTH = 16384
#: Deepest accepted nesting of types, templates, scopes and embedded names.
MAX_DEPTH = 64
#: Longest demangled text a single call may produce (characters).
MAX_OUTPUT_LENGTH = 65536
#: Upper bound on parser steps per call (protects against exponential inputs).
MAX_STEPS = 400_000
#: Steps every name gets while binaries load and in menu checks (see :func:`automatic_steps`).
AUTOMATIC_STEPS_BASE = 4_096
#: Additional steps per character of the name on those paths.
AUTOMATIC_STEPS_PER_CHAR = 4
#: Longest run of decimal digits parsed as one number.
MAX_NUMBER_DIGITS = 18

#: Returned by :meth:`ByteReader.peek` past the end of the input.
EOF = "\0"

SymbolInput = Union[str, bytes, bytearray, memoryview]


def automatic_steps(length: int) -> int:
    """The step cap for one name of ``length`` characters on the automatic and menu paths.

    Those paths run for every symbol of a binary while it loads, or on the UI
    thread, so they get a budget proportional to the name instead of
    :data:`MAX_STEPS`.  Real names need about one step per character; this
    leaves more than four times that, and never more than :data:`MAX_STEPS`.
    """
    return min(MAX_STEPS, AUTOMATIC_STEPS_BASE + AUTOMATIC_STEPS_PER_CHAR * max(0, length))


def check_symbol(name: object) -> str:
    """Validate ``name`` and return it as ``str``.

    Accepted: 1 to :data:`MAX_SYMBOL_LENGTH` printable ASCII characters other
    than space.  ``bytes``-like input is decoded as ASCII.
    """
    if isinstance(name, (bytes, bytearray, memoryview)):
        raw = bytes(name)
        if len(raw) > MAX_SYMBOL_LENGTH:
            raise LimitExceeded("symbol name is too long")
        try:
            name = raw.decode("ascii")
        except UnicodeDecodeError:
            raise ParseError("symbol name is not ASCII") from None
    if not isinstance(name, str):
        raise ParseError("symbol name must be a str")
    if not name:
        raise ParseError("empty symbol name")
    if len(name) > MAX_SYMBOL_LENGTH:
        raise LimitExceeded("symbol name is too long")
    if not name.isascii() or not name.isprintable() or " " in name:
        raise ParseError("symbol name contains unsupported characters")
    return name


class Budget:
    """Per-call resource accounting.  Raises :class:`LimitExceeded` when a cap is hit."""

    __slots__ = ("depth", "max_depth", "max_output", "max_steps", "steps")

    def __init__(
        self,
        max_steps: int = MAX_STEPS,
        max_output: int = MAX_OUTPUT_LENGTH,
        max_depth: int = MAX_DEPTH,
    ) -> None:
        self.steps = 0
        self.depth = 0
        self.max_steps = max_steps
        self.max_output = max_output
        self.max_depth = max_depth

    def tick(self, amount: int = 1) -> None:
        """Account for ``amount`` units of work."""
        self.steps += amount
        if self.steps > self.max_steps:
            raise LimitExceeded("demangling needs too much work")

    def enter(self) -> None:
        """Enter one nesting level (pair with :meth:`leave` in a ``finally``)."""
        self.depth += 1
        self.steps += 1
        if self.depth > self.max_depth:
            raise LimitExceeded("name is nested too deeply")
        if self.steps > self.max_steps:
            raise LimitExceeded("demangling needs too much work")

    def leave(self) -> None:
        self.depth -= 1

    def check(self, text: str) -> str:
        """Return ``text`` unless it is longer than the output cap.

        Building a long text costs work too, so every check also charges one
        step per 256 characters: repeated large concatenations hit the step cap.
        """
        if len(text) > self.max_output:
            raise LimitExceeded("demangled name is too long")
        self.tick(len(text) // 256)
        return text


class ByteReader:
    """Cursor over ``text[pos:end]``.  All reads are bounds checked."""

    __slots__ = ("end", "pos", "text")

    def __init__(self, text: str, pos: int = 0, end: Optional[int] = None) -> None:
        length = len(text)
        if end is None:
            end = length
        if not 0 <= pos <= end <= length:
            raise ParseError("reader bounds are outside the text")
        self.text = text
        self.pos = pos
        self.end = end

    def __repr__(self) -> str:
        return f"ByteReader({self.text[self.pos:self.end]!r})"

    # -- inspection -------------------------------------------------------------

    def eof(self) -> bool:
        return self.pos >= self.end

    def remaining(self) -> int:
        return self.end - self.pos

    def peek(self, offset: int = 0) -> str:
        """The character ``offset`` places ahead, or :data:`EOF`."""
        index = self.pos + offset
        if offset < 0 or index >= self.end:
            return EOF
        return self.text[index]

    def startswith(self, prefix: str) -> bool:
        return self.text.startswith(prefix, self.pos, self.end)

    def rest(self) -> str:
        return self.text[self.pos : self.end]

    def find(self, needle: str, start: Optional[int] = None) -> int:
        """Absolute index of ``needle`` in ``text[start or pos:end]``, or -1."""
        return self.text.find(needle, self.pos if start is None else start, self.end)

    # -- consumption ------------------------------------------------------------

    def next(self) -> str:
        if self.pos >= self.end:
            raise ParseError("unexpected end of name", self.pos)
        char = self.text[self.pos]
        self.pos += 1
        return char

    def skip(self, count: int = 1) -> None:
        if count < 0 or count > self.end - self.pos:
            raise ParseError("unexpected end of name", self.pos)
        self.pos += count

    def take(self, count: int) -> str:
        if count < 0 or count > self.end - self.pos:
            raise ParseError("length runs past the end of the name", self.pos)
        start = self.pos
        self.pos += count
        return self.text[start : self.pos]

    def accept(self, char: str) -> bool:
        if self.pos < self.end and self.text[self.pos] == char:
            self.pos += 1
            return True
        return False

    def expect(self, char: str) -> None:
        if not self.accept(char):
            raise ParseError(f"expected {char!r}", self.pos)

    def read_digits(self, max_digits: int = MAX_NUMBER_DIGITS) -> str:
        """Consume a run of ASCII digits (possibly empty)."""
        start = self.pos
        text = self.text
        end = self.end
        pos = start
        while pos < end and "0" <= text[pos] <= "9":
            pos += 1
            if pos - start > max_digits:
                raise LimitExceeded("number is too long", start)
        self.pos = pos
        return text[start:pos]

    def read_decimal(self, max_digits: int = MAX_NUMBER_DIGITS) -> int:
        """Consume a non-empty run of digits and return its value."""
        digits = self.read_digits(max_digits)
        if not digits:
            raise ParseError("expected a number", self.pos)
        return int(digits)

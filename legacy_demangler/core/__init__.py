"""Pure-Python core of Legacy Demangler (standard library only, no Binary Ninja imports).

Each ``demangle_<scheme>`` function returns the demangled text or ``None``;
each ``parse_<scheme>`` function returns a :class:`Demangled` or raises
:class:`ParseError`.  :func:`detect_scheme` and :func:`demangle_any` pick the
scheme automatically.
"""

from __future__ import annotations

from .borland import demangle_borland, parse_borland
from .codewarrior import demangle_codewarrior, parse_codewarrior
from .delphi import demangle_delphi, parse_delphi
from .detector import (
    VoteTally,
    candidates,
    choose,
    demangle,
    demangle_any,
    detect_scheme,
    plausible_for_automatic,
    preferred_schemes,
)
from .errors import Cancelled, DemangleError, LimitExceeded, ParseError, StateError
from .gnu_v2 import demangle_gnu_v2, parse_gnu_v2
from .model import (
    BORLAND,
    CODEWARRIOR,
    DELPHI,
    GNU_V2,
    SCHEME_TITLES,
    SCHEMES,
    WATCOM,
    Demangled,
    Signature,
    split_qualified,
)
from .options import Options
from .plan import Plan, candidates_for, demangle_one, resolve
from .watcom import demangle_watcom, parse_watcom

__all__ = [
    "BORLAND",
    "CODEWARRIOR",
    "DELPHI",
    "GNU_V2",
    "SCHEMES",
    "SCHEME_TITLES",
    "WATCOM",
    "Cancelled",
    "DemangleError",
    "Demangled",
    "LimitExceeded",
    "Options",
    "ParseError",
    "Plan",
    "Signature",
    "StateError",
    "VoteTally",
    "candidates",
    "candidates_for",
    "choose",
    "demangle",
    "demangle_any",
    "demangle_borland",
    "demangle_codewarrior",
    "demangle_delphi",
    "demangle_gnu_v2",
    "demangle_one",
    "demangle_watcom",
    "detect_scheme",
    "parse_borland",
    "parse_codewarrior",
    "parse_delphi",
    "parse_gnu_v2",
    "parse_watcom",
    "plausible_for_automatic",
    "preferred_schemes",
    "resolve",
    "split_qualified",
]

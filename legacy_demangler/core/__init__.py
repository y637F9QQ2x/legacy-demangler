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
from .model import (
    BORLAND,
    CODEWARRIOR,
    DELPHI,
    RETIRED_SCHEMES,
    SCHEME_TITLES,
    SCHEMES,
    Demangled,
    Signature,
    split_qualified,
)
from .options import Options
from .plan import Plan, candidates_for, demangle_one, resolve

__all__ = [
    "BORLAND",
    "CODEWARRIOR",
    "DELPHI",
    "RETIRED_SCHEMES",
    "SCHEMES",
    "SCHEME_TITLES",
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
    "demangle_one",
    "detect_scheme",
    "parse_borland",
    "parse_codewarrior",
    "parse_delphi",
    "plausible_for_automatic",
    "preferred_schemes",
    "resolve",
    "split_qualified",
]

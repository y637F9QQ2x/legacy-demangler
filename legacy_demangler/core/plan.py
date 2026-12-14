"""Demangle many names from one binary consistently.

Borland-mangled names, which can be written as C++ signatures or as Delphi
paths (see :mod:`.detector`), are written the way the binary's names vote
for, so a Delphi package gets Delphi paths throughout and a C++Builder
program C++ signatures.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import AbstractSet, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from .delphi import with_known_classes
from .detector import VoteTally, candidates, choose
from .errors import Cancelled, ParseError
from .model import Demangled
from .options import Options
from .reader import MAX_STEPS

__all__ = ["Plan", "Survey", "candidates_for", "demangle_one", "resolve", "survey"]

ProgressCallback = Callable[[int, int], None]
CancelCallback = Callable[[], bool]

#: Names between progress reports / cancellation checks.
CHECK_INTERVAL = 256


@dataclass(frozen=True)
class Plan:
    """Chosen demangling per mangled name, plus what the binary's names decided.

    ``preferences`` are the family preferences that resolved ties, ``voted``
    the families the binary's names decided by themselves (the rest follow
    the fallback settings) and ``classes`` the scopes the names prove to be
    classes (see :func:`~.delphi.with_known_classes`).
    """

    results: Mapping[str, Demangled]
    preferences: Mapping[str, str]
    examined: int
    voted: Mapping[str, str] = field(default_factory=dict)
    classes: AbstractSet[str] = frozenset()

    def __len__(self) -> int:
        return len(self.results)


def candidates_for(name: object, options: Options, *, max_steps: int = MAX_STEPS) -> List[Demangled]:
    """:func:`~.detector.candidates` with the schemes and parsing flags of ``options``."""
    return candidates(
        name,
        options.schemes,
        strip_underscore=options.strip_underscore,
        extensions=options.mw_extensions,
        max_steps=max_steps,
    )


@dataclass(frozen=True)
class Survey:
    """What a binary's names decide, without the per-name results (see :func:`survey`)."""

    voted: Mapping[str, str]
    classes: AbstractSet[str]
    examined: int


def _collect(
    names: Iterable[str],
    options: Options,
    progress: Optional[ProgressCallback],
    cancelled: Optional[CancelCallback],
    keep: bool,
) -> Tuple[Dict[str, List[Demangled]], VoteTally, int]:
    """``(candidates per mangled name if keep, votes, number of distinct names)``."""
    unique: List[str] = list(dict.fromkeys(name for name in names if isinstance(name, str)))
    total = len(unique)
    found: Dict[str, List[Demangled]] = {}
    tally = VoteTally()
    for index, name in enumerate(unique):
        if index % CHECK_INTERVAL == 0:
            if cancelled is not None and cancelled():
                raise Cancelled("cancelled")
            if progress is not None:
                progress(index, total)
        tally.add_name(name)
        try:
            results = candidates_for(name, options)
        except ParseError:
            # Defence in depth: one name the demanglers cannot handle never
            # stops the names of the rest of the binary.
            results = []
        if results:
            tally.add(results)
            if keep:
                found[name] = results
    if progress is not None:
        progress(total, total)
    return found, tally, total


def survey(
    names: Iterable[str],
    options: Optional[Options] = None,
    progress: Optional[ProgressCallback] = None,
    cancelled: Optional[CancelCallback] = None,
) -> Survey:
    """The votes and proven classes of ``names`` (all names of a binary), as :func:`resolve` computes them."""
    _, tally, total = _collect(names, options or Options(), progress, cancelled, keep=False)
    return Survey(tally.preferences(), frozenset(tally.classes), total)


def resolve(
    names: Iterable[str],
    options: Optional[Options] = None,
    progress: Optional[ProgressCallback] = None,
    cancelled: Optional[CancelCallback] = None,
) -> Plan:
    """Demangle every distinct name in ``names``.

    Ties are resolved with the votes of all names (see
    :func:`~.detector.preferred_schemes`), and Delphi routines qualified by a
    class that other names prove to be one get a hidden ``Self``.
    ``progress(done, total)`` is called periodically and ``cancelled()``
    polled; when it returns true :class:`~.errors.Cancelled` is raised.
    """
    options = options or Options()
    found, tally, total = _collect(names, options, progress, cancelled, keep=True)
    voted = tally.preferences()
    preferences = options.effective_preferences(voted)
    classes = frozenset(tally.classes)
    chosen: Dict[str, Demangled] = {}
    for name, results in found.items():
        picked = choose(results, preferences)
        assert picked is not None  # ``results`` is never empty
        chosen[name] = with_known_classes(picked, classes)
    return Plan(chosen, preferences, total, voted, classes)


def demangle_one(name: str, options: Optional[Options] = None) -> Optional[Demangled]:
    """Demangle a single name without binary context (static preferences only)."""
    options = options or Options()
    return choose(candidates_for(name, options), options.static_preferences())

"""Scheme detection and a single entry point for all demanglers.

Detection checks each scheme's prefix pattern and then confirms it by fully
demangling the name, so ``detect_scheme(name) == s`` implies the ``s``
demangler accepts ``name``.  Order: CodeWarrior, Borland / Delphi (``@``).

Borland and Delphi are two renderings of one mangling, so every Borland name
is valid in both; :func:`~.delphi.looks_like_delphi` picks the first.
Callers that see many names from one binary can pass ``prefer`` (see
:func:`preferred_schemes`) to resolve this tie consistently.

On targets whose compilers prefix symbols with ``_`` (``strip_underscore``),
the CodeWarrior parser reads a name with and without one leading underscore
and keeps the likelier form (see :func:`_choose_underscore_form`).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from types import MappingProxyType
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .borland import is_borland_candidate, parse_borland_symbol, render_borland
from .codewarrior import is_codewarrior_candidate, parse_codewarrior
from .delphi import looks_like_delphi, render_delphi
from .errors import ParseError
from .model import (
    BORLAND,
    CODEWARRIOR,
    DELPHI,
    EVIDENCE_CPP,
    EVIDENCE_DELPHI,
    KIND_SPECIAL,
    SCHEMES,
    Demangled,
)
from .reader import MAX_STEPS, check_symbol

__all__ = [
    "CPP_RUNTIME_NAMES",
    "FAMILIES",
    "FOREIGN_PREFIXES",
    "candidates",
    "choose",
    "demangle",
    "demangle_any",
    "detect_scheme",
    "family_of",
    "is_special_form",
    "plausible_for_automatic",
    "preferred_schemes",
    "VoteTally",
]

#: Prefixes of the Itanium (``_Z``, ``__Z`` on Mach-O) and Microsoft (``?``)
#: schemes, which Binary Ninja demangles itself.  Such names are never claimed,
#: even if a legacy grammar happens to accept them.
FOREIGN_PREFIXES: Tuple[str, ...] = ("_Z", "__Z", "?")

#: Schemes grouped by the mangling they read (the members of a family claim the same names).
FAMILIES: Mapping[str, Tuple[str, ...]] = MappingProxyType({
    "codewarrior": (CODEWARRIOR,),
    "borland": (BORLAND, DELPHI),
})

#: Raw symbol names only the C++Builder runtime defines: a binary that has one
#: is C++Builder code, so its Borland names are written as C++ signatures.
CPP_RUNTIME_NAMES = frozenset({"__CPPdebugHook", "___CPPdebugHook", "__CPPexceptionList", "___CPPexceptionList"})

_FAMILY_OF = MappingProxyType({scheme: family for family, members in FAMILIES.items() for scheme in members})


def family_of(scheme: str) -> str:
    """The family a scheme belongs to (``codewarrior`` or ``borland``)."""
    try:
        return _FAMILY_OF[scheme]
    except KeyError:
        raise ValueError(f"unknown scheme {scheme!r}") from None


def _enabled(schemes: Optional[Iterable[str]]) -> Tuple[str, ...]:
    if schemes is None:
        return SCHEMES
    wanted = set(schemes)
    unknown = wanted.difference(SCHEMES)
    if unknown:
        raise ValueError(f"unknown scheme(s): {', '.join(sorted(unknown))}")
    return tuple(scheme for scheme in SCHEMES if scheme in wanted)


def candidates(
    name: object,
    schemes: Optional[Iterable[str]] = None,
    *,
    strip_underscore: bool = False,
    extensions: bool = False,
    max_steps: int = MAX_STEPS,
) -> List[Demangled]:
    """Every successful demangling of ``name``, in detection order.

    ``schemes`` restricts the schemes tried (default: all).  Returns an empty
    list for names that are not mangled in any of them.  ``strip_underscore``
    lets the CodeWarrior parser also try the name without one leading ``_``
    (compilers for COFF/PE x86 and Mach-O prefix every symbol, export tables
    omit the prefix); :func:`_choose_underscore_form` decides which form is
    used.  The results keep the original ``mangled`` text.  ``extensions``
    enables the Metrowerks extension types.  ``max_steps`` caps the work of
    each parse (a name that needs more is not offered).
    """
    enabled = _enabled(schemes)
    try:
        text = check_symbol(name)
    except ParseError:
        return []
    if text.startswith(FOREIGN_PREFIXES):
        return []
    out: List[Demangled] = []
    borland_done = False
    for scheme in enabled:
        if scheme in (BORLAND, DELPHI):
            if not borland_done:
                borland_done = True
                out.extend(_borland_renderings(text, enabled, max_steps))
        else:
            rendered = _codewarrior_renderings(text, extensions, max_steps)
            if strip_underscore and len(text) > 1 and text[0] == "_":
                stripped = [
                    replace(result, mangled=text) for result in _codewarrior_renderings(text[1:], extensions, max_steps)
                ]
                rendered = _choose_underscore_form(text, stripped, rendered)
            out.extend(rendered)
    return out


def is_special_form(result: Demangled) -> bool:
    """True for a special (virtual table, thunk, initializer ...), constructor, destructor or operator name."""
    if result.kind == KIND_SPECIAL:
        return True
    components = result.components
    if not components:
        return False
    last = components[-1]
    if last.startswith(("~", "operator")) or last == "__vtable":
        return True
    if len(components) >= 2:
        owner = components[-2].split("<", 1)[0]
        return bool(owner) and last.split("<", 1)[0].split("(", 1)[0] == owner
    return False


def _choose_underscore_form(text: str, stripped: List[Demangled], unstripped: List[Demangled]) -> List[Demangled]:
    """The CodeWarrior renderings of ``text`` on a target that prefixes symbols with ``_``.

    ``stripped`` are the renderings without the prefix, ``unstripped`` those of
    the name as it is (an export-table name has no prefix).  When both parse:

    * a special, constructor, destructor or operator form wins over an
      ordinary one, so ``__ct__3FooFv`` stays a constructor instead of
      ``Foo::_ct()``;
    * otherwise the stripped form wins, unless it would start with ``_``
      (the name starts with ``__``): such names are far more often an
      unprefixed special or operator name than a prefixed identifier that
      itself starts with an underscore.

    A stripped form whose identifier starts with ``_`` is only used on its own
    when it is a special form (``___ct__3FooFv`` is the prefixed constructor
    ``__ct__3FooFv``).
    """
    if not stripped:
        return unstripped
    stripped_special = any(is_special_form(result) for result in stripped)
    if unstripped:
        unstripped_special = any(is_special_form(result) for result in unstripped)
        if stripped_special != unstripped_special:
            return stripped if stripped_special else unstripped
        return unstripped if text.startswith("__") else stripped
    if text.startswith("__") and not stripped_special:
        return []
    return stripped


def _codewarrior_renderings(text: str, extensions: bool, max_steps: int = MAX_STEPS) -> List[Demangled]:
    """The CodeWarrior demangling of ``text`` (a list of at most one result)."""
    if not is_codewarrior_candidate(text):
        return []
    try:
        return [parse_codewarrior(text, extensions, max_steps=max_steps)]
    except ParseError:
        return []


def _borland_renderings(text: str, enabled: Tuple[str, ...], max_steps: int = MAX_STEPS) -> List[Demangled]:
    """Borland and/or Delphi renderings, the likelier one first."""
    if not is_borland_candidate(text):
        return []
    # All or nothing: a name only one of the renderings can write (for example
    # because it is too long) is not offered at all, so the Borland and Delphi
    # renderings always vote as a pair.
    try:
        _, symbol = parse_borland_symbol(text, max_steps=max_steps)
        renderings = []
        if BORLAND in enabled:
            renderings.append(render_borland(text, symbol))
        if DELPHI in enabled:
            delphi = render_delphi(text, symbol)
            if looks_like_delphi(symbol):
                renderings.insert(0, delphi)
            else:
                renderings.append(delphi)
    except ParseError:
        return []
    return renderings


def choose(found: Sequence[Demangled], prefer: Optional[Mapping[str, str]] = None) -> Optional[Demangled]:
    """Pick one result from :func:`candidates`.

    ``prefer`` maps a family (``borland``) to the scheme to use when that
    family's schemes compete; otherwise the first result wins.
    """
    if not found:
        return None
    first = found[0]
    if prefer:
        wanted = prefer.get(family_of(first.scheme))
        if wanted is not None:
            for result in found:
                if result.scheme == wanted:
                    return result
    return first


def demangle_any(
    name: object,
    schemes: Optional[Iterable[str]] = None,
    prefer: Optional[Mapping[str, str]] = None,
) -> Optional[Demangled]:
    """Demangle ``name`` with whichever enabled scheme accepts it."""
    return choose(candidates(name, schemes), prefer)


def detect_scheme(name: str, prefer: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The scheme ``name`` is mangled with, or ``None`` if it is not mangled.

    One of ``"codewarrior"``, ``"borland"`` and ``"delphi"``.
    """
    result = demangle_any(name, prefer=prefer)
    return None if result is None else result.scheme


def demangle(name: str, scheme: Optional[str] = None) -> Optional[str]:
    """Demangle ``name`` with ``scheme`` (default: detect it); ``None`` on failure."""
    if scheme is None:
        result = demangle_any(name)
    else:
        found = candidates(name, (scheme,))
        result = found[0] if found else None
    return None if result is None else result.full


class VoteTally:
    """Votes of a growing set of names (see :func:`preferred_schemes`).

    The automatic demangler feeds names one at a time as Binary Ninja loads a
    binary; the commands feed all names of the binary at once.
    """

    __slots__ = ("classes", "cpp_runtime", "evidence", "votes")

    def __init__(self) -> None:
        self.votes: Dict[str, Counter] = {"borland": Counter()}
        self.evidence: Counter = Counter()
        self.cpp_runtime = False
        #: Scopes proven to be classes (see :attr:`~.model.Demangled.defines_class`).
        self.classes: Set[str] = set()

    def add(self, found: Sequence[Demangled]) -> None:
        """Count one name's :func:`candidates`."""
        if not found:
            return
        self.classes.update(result.defines_class for result in found if result.defines_class)
        if family_of(found[0].scheme) == "borland":
            self.votes["borland"][found[0].scheme] += 1
            if found[0].evidence:
                self.evidence[found[0].evidence] += 1

    def add_name(self, name: str) -> None:
        """Note a raw symbol name (C++Builder runtime names are strong evidence)."""
        if name in CPP_RUNTIME_NAMES:
            self.cpp_runtime = True

    def preferences(self) -> Dict[str, str]:
        preferences: Dict[str, str] = {}
        for family, counter in self.votes.items():
            if counter:
                ranked = sorted(counter.items(), key=lambda item: (-item[1], FAMILIES[family].index(item[0])))
                preferences[family] = ranked[0][0]
        if self.votes["borland"]:
            cpp, delphi = self.evidence[EVIDENCE_CPP], self.evidence[EVIDENCE_DELPHI]
            if self.cpp_runtime or (cpp and cpp * 4 >= delphi):
                preferences["borland"] = BORLAND
            elif delphi:
                preferences["borland"] = DELPHI
        return preferences


def preferred_schemes(results: Iterable[Sequence[Demangled]], names: Iterable[str] = ()) -> Dict[str, str]:
    """Family preferences voted by many names (for example all symbols of a binary).

    ``results`` holds one :func:`candidates` list per name.  Only the
    ``borland`` family has competing schemes.  Strong evidence decides first (see
    :attr:`~.model.Demangled.evidence`): a C++Builder runtime name among
    ``names`` (the raw symbol names, see :data:`CPP_RUNTIME_NAMES`), or
    C++-only names making up at least a fifth of the names with evidence,
    choose C++ signatures (C++Builder programs also link Delphi-compiled
    units); otherwise Delphi-only names choose Delphi paths.  Without evidence
    every name votes for its first rendering.
    """
    tally = VoteTally()
    for found in results:
        tally.add(found)
    for name in names:
        tally.add_name(name)
    return tally.preferences()


def plausible_for_automatic(result: Demangled) -> bool:
    """Whether automatic demangling should claim ``result`` without seeing the rest of the binary.

    Borland names have an unmistakable prefix.  A CodeWarrior name (cfront
    style) is only claimed when it is a special form (constructor,
    destructor, virtual table, thunk ...), has an explicit function marker
    (``__F``) or is qualified by a class name of at least two characters, so
    C identifiers such as ``xyz__1a`` keep their names.
    """
    if result.scheme != CODEWARRIOR:
        return True
    if result.kind == KIND_SPECIAL or "__F" in result.mangled:
        return True
    components = result.components
    return len(components) >= 2 and len(components[-2]) >= 2

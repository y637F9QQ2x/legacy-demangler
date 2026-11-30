"""Scheme detection and a single entry point for all demanglers.

Detection checks each scheme's prefix pattern and then confirms it by fully
demangling the name, so ``detect_scheme(name) == s`` implies the ``s``
demangler accepts ``name``.  Order: Watcom (``W?``), CodeWarrior, Borland /
Delphi (``@``), GNU v2.

Some names are valid in more than one scheme:

* CodeWarrior and GNU v2 share the cfront ``__F`` layout (``foo__Fi`` is
  ``foo(int)`` in both).  CodeWarrior is tried first because names that use
  its extensions (``__ct__``, ``CF`` const methods) are also accepted, with a
  wrong result, by the GNU v2 grammar.
* Borland and Delphi are two renderings of one mangling;
  :func:`~.delphi.looks_like_delphi` picks the first.

Callers that see many names from one binary can pass ``prefer`` (see
:func:`preferred_schemes`) to resolve these ties consistently.

On targets whose compilers prefix symbols with ``_`` (``strip_underscore``),
the cfront schemes parse a name with and without one leading underscore and
keep the likelier form (see :func:`_choose_underscore_form`).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
import re
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .borland import is_borland_candidate, parse_borland_symbol, render_borland
from .codewarrior import is_codewarrior_candidate, parse_codewarrior
from .delphi import looks_like_delphi, render_delphi
from .errors import ParseError
from .gnu_v2 import is_gnu_v2_candidate, parse_gnu_v2
from .model import (
    BORLAND,
    CODEWARRIOR,
    DELPHI,
    EVIDENCE_CPP,
    EVIDENCE_DELPHI,
    GNU_V2,
    KIND_FUNCTION,
    KIND_SPECIAL,
    SCHEMES,
    WATCOM,
    Demangled,
)
from .reader import check_symbol
from .watcom import is_watcom_candidate, parse_watcom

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

#: Schemes that can claim the same names.
FAMILIES: Mapping[str, Tuple[str, ...]] = {
    "watcom": (WATCOM,),
    "borland": (BORLAND, DELPHI),
    "cfront": (CODEWARRIOR, GNU_V2),
}

#: Raw symbol names only the C++Builder runtime defines: a binary that has one
#: is C++Builder code, so its Borland names are written as C++ signatures.
CPP_RUNTIME_NAMES = frozenset({"__CPPdebugHook", "___CPPdebugHook", "__CPPexceptionList", "___CPPexceptionList"})

#: A GNU v2 template function instance: ``__H<count>`` template parameters
#: (the parse then also yields the return type, after the parameter list).
_GNU_TEMPLATE_FUNCTION = re.compile(r"__H[1-9]")

_FAMILY_OF = {scheme: family for family, members in FAMILIES.items() for scheme in members}
_CFRONT = (CODEWARRIOR, GNU_V2)

_CANDIDATE_CHECKS: Dict[str, Callable[[str], bool]] = {
    WATCOM: is_watcom_candidate,
    CODEWARRIOR: is_codewarrior_candidate,
    GNU_V2: is_gnu_v2_candidate,
}


def family_of(scheme: str) -> str:
    """The family a scheme belongs to (``watcom``, ``borland`` or ``cfront``)."""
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
) -> List[Demangled]:
    """Every successful demangling of ``name``, in detection order.

    ``schemes`` restricts the schemes tried (default: all).  Returns an empty
    list for names that are not mangled in any of them.  ``strip_underscore``
    lets the CodeWarrior and GNU v2 parsers also try the name without one
    leading ``_`` (compilers for COFF/PE x86 and Mach-O prefix every symbol,
    export tables omit the prefix); :func:`_choose_underscore_form` decides
    which form is used.  The results keep the original ``mangled`` text.
    ``extensions`` enables the Metrowerks extension types.
    """
    enabled = _enabled(schemes)
    try:
        text = check_symbol(name)
    except ParseError:
        return []
    if text.startswith(FOREIGN_PREFIXES):
        return []
    cfront = _cfront_renderings(text, enabled, extensions)
    if strip_underscore and len(text) > 1 and text[0] == "_":
        stripped = [replace(result, mangled=text) for result in _cfront_renderings(text[1:], enabled, extensions)]
        cfront = _choose_underscore_form(text, stripped, cfront)
    out: List[Demangled] = []
    borland_done = False
    for scheme in enabled:
        if scheme in (BORLAND, DELPHI):
            if not borland_done:
                borland_done = True
                out.extend(_borland_renderings(text, enabled))
        elif scheme in _CFRONT:
            out.extend(result for result in cfront if result.scheme == scheme)
        elif is_watcom_candidate(text):
            try:
                out.append(parse_watcom(text))
            except ParseError:
                pass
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
    """The cfront renderings of ``text`` on a target that prefixes symbols with ``_``.

    ``stripped`` are the renderings without the prefix, ``unstripped`` those of
    the name as it is (an export-table name has no prefix).  When both parse:

    * a special, constructor, destructor or operator form wins over an
      ordinary one, so ``__ct__3FooFv`` stays a constructor instead of
      ``Foo::_ct()`` and ``_GLOBAL_$I$foo__Fv`` a global constructor;
    * otherwise the stripped form wins, unless it would start with ``_``
      (the name starts with ``__``): such names are far more often an
      unprefixed special or operator name than a prefixed identifier that
      itself starts with an underscore.

    A stripped form whose identifier starts with ``_`` is only used on its own
    when it is a special form (``__$_3Foo`` is the prefixed destructor
    ``_$_3Foo``); ``__vt__Q2_3Foo3Bar`` is not ``Foo::Bar::_vt(void)``.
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


def _cfront_renderings(text: str, enabled: Tuple[str, ...], extensions: bool) -> List[Demangled]:
    """The CodeWarrior and GNU v2 demanglings of ``text`` (those that are enabled)."""
    out: List[Demangled] = []
    for scheme in _CFRONT:
        if scheme not in enabled or not _CANDIDATE_CHECKS[scheme](text):
            continue
        try:
            out.append(parse_codewarrior(text, extensions) if scheme == CODEWARRIOR else parse_gnu_v2(text))
        except ParseError:
            continue
    return out


def _borland_renderings(text: str, enabled: Tuple[str, ...]) -> List[Demangled]:
    """Borland and/or Delphi renderings, the likelier one first."""
    if not is_borland_candidate(text):
        return []
    try:
        _, symbol = parse_borland_symbol(text)
    except ParseError:
        return []
    renderings = []
    if BORLAND in enabled:
        renderings.append(render_borland(text, symbol))
    if DELPHI in enabled:
        delphi = render_delphi(text, symbol)
        if looks_like_delphi(symbol):
            renderings.insert(0, delphi)
        else:
            renderings.append(delphi)
    return renderings


def choose(found: Sequence[Demangled], prefer: Optional[Mapping[str, str]] = None) -> Optional[Demangled]:
    """Pick one result from :func:`candidates`.

    ``prefer`` maps a family (``borland``, ``cfront``) to the scheme to use
    when that family's schemes compete; otherwise the first result wins.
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

    One of ``"watcom"``, ``"codewarrior"``, ``"borland"``, ``"delphi"`` and
    ``"gnu_v2"``.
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
        self.votes: Dict[str, Counter] = {"borland": Counter(), "cfront": Counter()}
        self.evidence: Counter = Counter()
        self.cpp_runtime = False
        #: Scopes proven to be classes (see :attr:`~.model.Demangled.defines_class`).
        self.classes: Set[str] = set()

    def add(self, found: Sequence[Demangled]) -> None:
        """Count one name's :func:`candidates`."""
        if not found:
            return
        self.classes.update(result.defines_class for result in found if result.defines_class)
        family = family_of(found[0].scheme)
        if family == "borland":
            self.votes["borland"][found[0].scheme] += 1
            if found[0].evidence:
                self.evidence[found[0].evidence] += 1
        elif family == "cfront":
            schemes = {result.scheme for result in found if family_of(result.scheme) == "cfront"}
            if len(schemes) == 1:
                self.votes["cfront"][next(iter(schemes))] += 1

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

    ``results`` holds one :func:`candidates` list per name.  For the
    ``cfront`` family only names that a single scheme accepts vote.  For the
    ``borland`` family strong evidence decides first (see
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

    Watcom and Borland names have unmistakable prefixes.  A cfront-style name
    (CodeWarrior, GNU v2) is only claimed when it is a special form
    (constructor, destructor, virtual table, thunk ...), has an explicit
    function marker (``__F``), is a GNU v2 template function instance
    (``foo__H1Zi_X01_v``: template parameters after ``__H``, and a return
    type, which only template functions encode) or is qualified by a class name of at least two characters, so C
    identifiers such as ``xyz__1a`` keep their names.
    """
    if result.scheme not in _CFRONT:
        return True
    if result.kind == KIND_SPECIAL or "__F" in result.mangled:
        return True
    if (
        result.scheme == GNU_V2
        and result.kind == KIND_FUNCTION
        and result.signature is not None
        and result.signature.result is not None
        and _GNU_TEMPLATE_FUNCTION.search(result.mangled)
    ):
        return True
    components = result.components
    return len(components) >= 2 and len(components[-2]) >= 2

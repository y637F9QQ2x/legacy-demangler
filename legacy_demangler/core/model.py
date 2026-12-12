"""Result model shared by all demanglers."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Optional, Tuple

from .declarator import Type

__all__ = [
    "BORLAND",
    "CC_CDECL",
    "CC_FASTCALL",
    "CC_FORTRAN",
    "CC_INTERRUPT",
    "CC_MSFASTCALL",
    "CC_STDCALL",
    "EVIDENCE_CPP",
    "EVIDENCE_DELPHI",
    "CODEWARRIOR",
    "DELPHI",
    "KIND_DATA",
    "KIND_FUNCTION",
    "KIND_SPECIAL",
    "CONVENTIONS",
    "RETIRED_SCHEMES",
    "SCHEMES",
    "SCHEME_TITLES",
    "Demangled",
    "Signature",
    "split_qualified",
]

BORLAND = "borland"
DELPHI = "delphi"
CODEWARRIOR = "codewarrior"

#: All schemes, in the order the detector tries them.
SCHEMES: Tuple[str, ...] = (CODEWARRIOR, BORLAND, DELPHI)

#: Schemes that the first release also demangled (Watcom C++ and GNU g++ 2.x) and
#: that were removed since (see the README's Limitations).  A record written
#: by that version may name them; such records are still read, so the names
#: those versions changed can be reverted.
RETIRED_SCHEMES: Tuple[str, ...] = ("watcom", "gnu_v2")

SCHEME_TITLES = MappingProxyType({
    BORLAND: "Borland C++",
    DELPHI: "Delphi",
    CODEWARRIOR: "CodeWarrior",
})

KIND_FUNCTION = "function"
KIND_DATA = "data"
KIND_SPECIAL = "special"

#: Calling conventions a :class:`Signature` can name.  ``None`` means the
#: scheme does not encode one (the platform's default convention applies).
CC_CDECL = "cdecl"
CC_STDCALL = "stdcall"
CC_FASTCALL = "fastcall"  # Borland/Delphi register convention (EAX, EDX, ECX)
CC_MSFASTCALL = "msfastcall"  # Microsoft __fastcall (ECX, EDX)
CC_FORTRAN = "fortran"
CC_INTERRUPT = "interrupt"
CONVENTIONS = (CC_CDECL, CC_STDCALL, CC_FASTCALL, CC_MSFASTCALL, CC_FORTRAN, CC_INTERRUPT)

#: Strong per-binary hints a Borland-mangled name gives (see :attr:`Demangled.evidence`).
EVIDENCE_DELPHI = "delphi"
EVIDENCE_CPP = "c++"

_OPEN = "<([{"
_CLOSE = ">)]}"


@dataclass(frozen=True)
class Signature:
    """What a mangled name says about the symbol's type.

    For functions: ``parameters`` (without the implicit ``this``), ``result``
    (``None`` when the scheme does not encode the return type) and
    ``convention`` (one of :data:`CONVENTIONS` or ``None``).  ``member`` is
    ``True`` when the function certainly has an implicit ``this`` pointer to
    ``owner`` (qualified with ``this_cv``), ``False`` when it certainly has
    none, and ``None`` when the name does not tell (a class-qualified function
    may be static, and a Delphi routine may belong to a unit namespace rather
    than a class).  ``scope`` is the qualifying scope (class or namespace) of
    the function whether or not it is a member, so that knowledge from other
    names of the binary can settle ``member`` later.  ``hidden_arguments`` is
    true when the compiler passes arguments the name does not list (the
    in-charge or delete flags of constructors and destructors), so the
    parameter list is incomplete.  A ``result`` of ``None`` also leaves the
    parameter list incomplete in general: functions returning strings,
    interfaces or structures receive a hidden result pointer the name does
    not show.  For data symbols ``variable`` is the variable's type, if the
    scheme encodes it.
    """

    parameters: Tuple[Type, ...] = ()
    result: Optional[Type] = None
    convention: Optional[str] = None
    member: Optional[bool] = False
    owner: Optional[str] = None
    this_cv: str = ""
    variable: Optional[Type] = None
    hidden_arguments: bool = False
    scope: Optional[str] = None


@dataclass(frozen=True)
class Demangled:
    """A successfully demangled name.

    ``full`` is the complete text (parameters, qualifiers, return type where the
    scheme encodes one).  ``name`` is the qualified name alone, suitable as a
    short symbol name.  ``separator`` joins the components of ``name``.
    ``parameters`` is the parameter list and trailing qualifiers as written in
    ``full`` (``(int) const``), so the name and its parameters can be shown
    without the return type or calling convention.  ``signature`` describes the
    types for building a prototype, and ``evidence`` is a strong hint about the
    compiler that produced the name (``"delphi"`` or ``"c++"``) used when a
    binary's names vote on how ambiguous names are rendered.  ``defines_class``
    is the qualified name (``::``-joined, as in :attr:`Signature.scope`) of a
    class the symbol proves to be a class (its virtual table, constructor or
    destructor), or ``""``.
    """

    scheme: str
    mangled: str
    full: str
    name: str
    kind: str = KIND_FUNCTION
    separator: str = "::"
    parameters: str = ""
    signature: Optional[Signature] = field(default=None, compare=False, repr=False)
    evidence: str = field(default="", compare=False)
    defines_class: str = field(default="", compare=False)

    @property
    def components(self) -> Tuple[str, ...]:
        """``name`` split into its qualified-name components."""
        if self.kind == KIND_SPECIAL:
            return (self.name,)
        return split_qualified(self.name, self.separator)

    @property
    def title(self) -> str:
        return SCHEME_TITLES.get(self.scheme, self.scheme)


def _is_operator_start(text: str, index: int) -> bool:
    if not text.startswith("operator", index):
        return False
    after = index + len("operator")
    return after >= len(text) or not (text[after].isalnum() or text[after] == "_")


def split_qualified(name: str, separator: str = "::") -> Tuple[str, ...]:
    """Split ``name`` at ``separator`` outside brackets.

    Template arguments, parameter lists and array bounds are kept intact, and a
    component that starts with ``operator`` ends the split (operator names such
    as ``operator<`` or ``operator()`` contain unbalanced brackets).
    """
    if not name:
        return ()
    if not separator:
        return (name,)
    parts = []
    depth = 0
    start = 0
    index = 0
    length = len(name)
    width = len(separator)
    while index < length:
        if depth == 0 and index == start and _is_operator_start(name, index):
            break
        char = name[index]
        if char in _OPEN:
            depth += 1
        elif char in _CLOSE:
            depth = max(0, depth - 1)
        elif depth == 0 and name.startswith(separator, index):
            parts.append(name[start:index])
            index += width
            start = index
            continue
        index += 1
    parts.append(name[start:])
    return tuple(part for part in parts if part) or (name,)

"""A small C/C++ type model, a declarator renderer and a builder for parsers.

Every demangler describes the types it decodes with these classes, so the
Binary Ninja adapter can turn a demangled name into a function prototype or a
variable type without knowing the mangling scheme.  The Borland demangler also
renders its output from them (``pqi$v`` is a pointer to a function taking
``int`` and returning ``void``).  Types render in conventional C++ spelling:
``const char *``, ``char * const``, ``ios & (*)(ios &)``, ``int (*)[8]``,
``void (Foo::*)(int)``, ``void (__fastcall *)(void *)``.

Fundamental types use the canonical spellings listed in :data:`FUNDAMENTALS`
(``unsigned int``, ``signed char``, ``long long``, ``__int64`` ...), whatever
word order a scheme prints; every other :class:`Named` type is a class, struct,
union or enum name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Sequence, Tuple, Union

__all__ = [
    "ELLIPSIS",
    "FUNDAMENTALS",
    "Array",
    "Chain",
    "Function",
    "MemberPointer",
    "Named",
    "Pointer",
    "Type",
    "join_cv",
    "render",
    "render_parameters",
]

#: Canonical names of fundamental types (anything else is a named class type).
FUNDAMENTALS = frozenset(
    {
        "void",
        "bool",
        "char",
        "signed char",
        "unsigned char",
        "wchar_t",
        "short",
        "unsigned short",
        "int",
        "unsigned int",
        "long",
        "unsigned long",
        "long long",
        "unsigned long long",
        "__int64",
        "unsigned __int64",
        "__int128",
        "unsigned __int128",
        "float",
        "double",
        "long double",
        "...",
    }
)

#: The type of a ``...`` parameter.
ELLIPSIS = "..."

_CV_ORDER = ("const", "volatile", "__restrict")


def join_cv(*parts: str) -> str:
    """``const volatile`` from any mix of qualifier words (duplicates removed, fixed order)."""
    words = set()
    for part in parts:
        words.update(word for word in part.split() if word)
    ordered = [word for word in _CV_ORDER if word in words]
    ordered.extend(sorted(words.difference(_CV_ORDER)))
    return " ".join(ordered)


@dataclass(frozen=True)
class Named:
    """A fundamental or named type, e.g. ``int`` or ``System::AnsiString``.

    ``parts`` optionally carries the scheme's own structure of a class name
    (the Borland demangler stores its name components there, so the Delphi
    renderer can write ``System.Classes.TList`` instead of the C++ spelling).
    """

    name: str
    cv: str = ""
    parts: Tuple[Any, ...] = ()


@dataclass(frozen=True)
class Pointer:
    """Pointer or reference; ``token`` is ``*``, ``&``, ``&&``, ``far *``, ``huge &`` ..."""

    target: "Type"
    token: str = "*"
    cv: str = ""


@dataclass(frozen=True)
class MemberPointer:
    """Pointer to a member of ``owner`` (a data member or member function)."""

    owner: str
    target: "Type"
    cv: str = ""


@dataclass(frozen=True)
class Array:
    target: "Type"
    size: str = ""


@dataclass(frozen=True)
class Function:
    """A function type; ``result`` is ``None`` when the scheme does not encode it.

    ``convention`` is the calling-convention keyword (``__fastcall`` ...) when
    the mangled name states one.
    """

    parameters: Tuple["Type", ...]
    result: Optional["Type"] = None
    convention: Optional[str] = None


Type = Union[Named, Pointer, MemberPointer, Array, Function]


def render_parameters(parameters: Tuple[Type, ...]) -> str:
    """``(int, char *)``; a lone ``void`` renders as ``()``."""
    if len(parameters) == 1 and parameters[0] == Named("void"):
        return "()"
    return "(" + ", ".join(render(parameter) for parameter in parameters) + ")"


def _attach(token: str, decl: str) -> str:
    if not decl:
        return token
    if decl[0] in "*&" and not token.endswith(("const", "volatile")):
        return token + decl
    return token + " " + decl


def render(type_: Type, decl: str = "") -> str:
    """Render ``type_`` around the declarator ``decl`` (empty for an abstract type)."""
    convention_done = False
    while True:
        if isinstance(type_, Named):
            base = f"{type_.cv} {type_.name}" if type_.cv else type_.name
            return f"{base} {decl}" if decl else base
        if isinstance(type_, (Pointer, MemberPointer)):
            if isinstance(type_, Pointer):
                token = type_.token
            else:
                token = f"{type_.owner}::*"
            if type_.cv:
                token = f"{token} {type_.cv}"
            decl = _attach(token, decl)
            target = type_.target
            if isinstance(target, Function) and target.convention:
                decl = f"{target.convention} {decl}"
                convention_done = True
            if isinstance(target, (Function, Array)):
                decl = f"({decl})"
            type_ = target
            continue
        if isinstance(type_, Array):
            decl = f"{decl}[{type_.size}]"
            type_ = type_.target
            continue
        if isinstance(type_, Function):
            if type_.convention and not convention_done:
                decl = f"{type_.convention} {decl}" if decl else type_.convention
            convention_done = False
            decl = decl + render_parameters(type_.parameters)
            if type_.result is None:
                return decl
            type_ = type_.result
            continue
        raise TypeError(f"not a type: {type_!r}")


# ------------------------------------------------------------------ builder

_POINTER = "pointer"
_MEMBER = "member"
_ARRAY = "array"
_FUNCTION = "function"


@dataclass(frozen=True)
class Chain:
    """Type operators read left to right from a mangled type, outermost first.

    Mangled types are prefix codes: ``PCc`` is a pointer to a const char and
    ``CPc`` a const pointer to char, so a qualifier applies to whatever comes
    next.  Parsers extend a chain as they read and call :meth:`finish` with the
    base type.  Chains are immutable, so a parser can hand one to a nested
    call and keep its own.
    """

    ops: Tuple[Tuple[Any, ...], ...] = ()
    pending: str = ""

    @classmethod
    def of_pointers(cls, pointers: Sequence[Tuple[str, str]], pending: str = "") -> "Chain":
        """A chain of pointers, outermost first: ``(token, qualifiers)`` pairs, then ``pending``.

        The same chain as calling :meth:`pointer` once per pair (after
        :meth:`qualify` with its qualifiers), built in one step instead of
        copying the operators for every pointer.
        """
        return cls(tuple((_POINTER, token, cv) for token, cv in pointers), pending)

    def qualify(self, cv: str) -> "Chain":
        """Qualify the next operator (or the base type) with ``const``/``volatile``."""
        return Chain(self.ops, join_cv(self.pending, cv))

    def pointer(self, token: str = "*") -> "Chain":
        return Chain(self.ops + ((_POINTER, token, self.pending),))

    def member_pointer(self, owner: str) -> "Chain":
        return Chain(self.ops + ((_MEMBER, owner, self.pending),))

    def array(self, size: str = "") -> "Chain":
        # A qualifier in front of an array qualifies its elements.
        return Chain(self.ops + ((_ARRAY, size),), self.pending)

    def function(self, parameters: Tuple[Type, ...], convention: Optional[str] = None) -> "Chain":
        return Chain(self.ops + ((_FUNCTION, parameters, convention),))

    def pop_pointer(self) -> Optional["Chain"]:
        """The chain without its last operator if that is a plain pointer, else ``None``."""
        if self.ops and self.ops[-1][0] == _POINTER and self.ops[-1][1] == "*" and not self.pending:
            return Chain(self.ops[:-1])
        return None

    def finish(self, base: Type) -> Type:
        """Apply every operator to ``base`` (innermost first) and return the full type."""
        result = base
        if self.pending:
            result = _qualified(result, self.pending)
        for op in reversed(self.ops):
            kind = op[0]
            if kind == _POINTER:
                result = Pointer(result, op[1], op[2])
            elif kind == _MEMBER:
                result = MemberPointer(op[1], result, op[2])
            elif kind == _ARRAY:
                result = Array(result, op[1])
            else:
                result = Function(op[1], result, op[2])
        return result

    def __bool__(self) -> bool:
        return bool(self.ops) or bool(self.pending)


def _qualified(type_: Type, cv: str) -> Type:
    if isinstance(type_, Named):
        return Named(type_.name, join_cv(type_.cv, cv), type_.parts)
    if isinstance(type_, Pointer):
        return Pointer(type_.target, type_.token, join_cv(type_.cv, cv))
    if isinstance(type_, MemberPointer):
        return MemberPointer(type_.owner, type_.target, join_cv(type_.cv, cv))
    if isinstance(type_, Array):
        return Array(_qualified(type_.target, cv), type_.size)
    return type_  # qualifiers on a function type have no meaning here

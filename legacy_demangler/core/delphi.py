"""Delphi symbol demangler.

Delphi (Win32) uses the Borland mangling scheme for exported and debug
symbols, e.g. in package (``.bpl``) export tables::

    @Classes@TList@Add$qqrpv        Classes.TList.Add(Pointer)
    @System@TObject@$bdtr$qqrv      System.TObject.Destroy()
    @System@@LStrAsg$qqrpvpxv       System.@LStrAsg(Pointer, Pointer)
    @Forms@Application              Forms.Application
    @$xp$13Classes@TList            TypeInfo(Classes.TList)

This module parses the name with :mod:`.borland` and writes it the way Delphi
itself names things: unit, class and routine joined with dots, compiler
helper ("linker") procedures as ``Unit.@Name`` and generic types as
``TList<Integer>`` (the ``__1`` arity suffix of generic type names is
dropped).  The parameter list uses Delphi type names (``Integer``,
``string``, ``var Integer``, ``const array of const`` ...); class types are
shown by name, since Delphi passes class instances as implicit pointers.
The register convention (``__fastcall``) is Delphi's default and is not
shown; other conventions are appended as in Delphi (``; stdcall``).
Return types are not encoded in the mangled name.  Constructor and
destructor markers are shown as ``Create`` and ``Destroy``, the names Delphi
uses by convention; the mangled name does not record the original method
name.

:func:`looks_like_delphi` is the heuristic the detector uses to choose
between the Delphi and Borland C++ renderings of a Borland-mangled name.
"""

from __future__ import annotations

import re
from dataclasses import replace
from types import MappingProxyType
from typing import AbstractSet, List, Optional, Sequence, Tuple

from .borland import (
    CONSTRUCTOR,
    DESTRUCTOR,
    LINKPROC,
    NAME,
    RTTI_TYPEINFO,
    TEMPLATE,
    BorlandName,
    BorlandSymbol,
    TemplateArgument,
    TemplateValue,
    borland_evidence,
    borland_signature,
    certain_membership,
    parse_borland_symbol,
)
from .declarator import FUNDAMENTALS, Array, Function, MemberPointer, Named, Pointer, Type, render
from .errors import LimitExceeded, ParseError
from .model import DELPHI, KIND_DATA, KIND_FUNCTION, KIND_SPECIAL, Demangled, Signature
from .reader import Budget

__all__ = [
    "delphi_type",
    "demangle_delphi",
    "looks_like_delphi",
    "parse_delphi",
    "render_delphi",
    "with_known_classes",
]

# Delphi writes unit names in mangled symbols with only the first letter in
# upper case ("Sysutils", "Classes"), whatever their declared spelling.
_UNIT_NAME = re.compile(r"[A-Z][a-z0-9_]*\Z")
_GENERIC_ARITY = re.compile(r"__\d+\Z")
_CLASS_NAME = re.compile(r"[TIE][A-Z]")

_FUNDAMENTAL_NAMES = MappingProxyType({
    "void": "void",
    "bool": "Boolean",
    "char": "AnsiChar",
    "signed char": "ShortInt",
    "unsigned char": "Byte",
    "wchar_t": "WideChar",
    "short": "SmallInt",
    "unsigned short": "Word",
    "int": "Integer",
    "unsigned int": "Cardinal",
    "long": "Longint",
    "unsigned long": "LongWord",
    "__int64": "Int64",
    "unsigned __int64": "UInt64",
    "float": "Single",
    "double": "Double",
    "long double": "Extended",
    "...": "...",
})
_SYSTEM_NAMES = MappingProxyType({
    "AnsiString": "AnsiString",
    "UnicodeString": "string",
    "WideString": "WideString",
    "ShortString": "ShortString",
    "Variant": "Variant",
    "OleVariant": "OleVariant",
    "Currency": "Currency",
    "Comp": "Comp",
    "TDateTime": "TDateTime",
})
_POINTER_NAMES = MappingProxyType({"void": "Pointer", "char": "PAnsiChar", "wchar_t": "PWideChar"})
_CONVENTIONS = MappingProxyType({"__stdcall": "stdcall", "__fortran": "fortran", "__msfastcall": "msfastcall", "__interrupt": "interrupt"})


# ----------------------------------------------------------------- type names


def _generic_name(text: str) -> str:
    return _GENERIC_ARITY.sub("", text)


def _argument_text(argument: TemplateArgument) -> str:
    if isinstance(argument, TemplateValue):
        return _value_text(argument)
    return delphi_type(argument)


def _value_text(argument: TemplateValue) -> str:
    type_ = argument.type
    if argument.entity is not None:
        name = _path(argument.entity.components)
        return ("@" + name) if isinstance(type_, Pointer) and type_.token.endswith("*") else name
    value = argument.value
    if isinstance(type_, Named):
        if type_.name == "bool" and value in (0, 1):
            return "True" if value else "False"
        if type_.name in ("char", "wchar_t") and 0x20 <= value < 0x7F and chr(value) != "'":
            return f"'{chr(value)}'"
        if type_.name in ("char", "wchar_t"):
            return f"#{value}"
        if type_.name not in FUNDAMENTALS:
            return f"{_type_name(type_)}({value})"
    return str(value)


def _component(part: BorlandName) -> str:
    if part.kind == LINKPROC:
        return "@" + part.text
    if part.kind == CONSTRUCTOR:
        return "Create"
    if part.kind == DESTRUCTOR:
        return "Destroy"
    if part.kind == TEMPLATE:
        return _generic_name(part.text) + "<" + ", ".join(_argument_text(arg) for arg in part.arguments) + ">"
    return part.text


def _path(components: Sequence[BorlandName]) -> str:
    return ".".join(_component(part) for part in components)


def _class_name(parts: Tuple[BorlandName, ...]) -> str:
    """The Delphi spelling of a class or record type (well-known System types by their alias)."""
    last = parts[-1]
    in_system = len(parts) == 2 and parts[0].kind == NAME and parts[0].text == "System"
    if last.kind == TEMPLATE and (in_system or len(parts) == 1):
        arguments = last.arguments
        if last.text == "DynamicArray" and arguments:
            return "array of " + _argument_text(arguments[0])
        if last.text == "Set" and arguments:
            return "set of " + _argument_text(arguments[0])
        if last.text == "DelphiInterface" and arguments:
            return _argument_text(arguments[0])
        if last.text == "SmallString":
            return "ShortString"
    if in_system and last.kind == NAME and last.text in _SYSTEM_NAMES:
        return _SYSTEM_NAMES[last.text]
    return _component(last)


def _type_name(type_: Named) -> str:
    if type_.name in _FUNDAMENTAL_NAMES:
        return _FUNDAMENTAL_NAMES[type_.name]
    if type_.parts:
        return _class_name(type_.parts)
    return type_.name.rsplit("::", 1)[-1]


def _is_class(type_: Type) -> bool:
    if not isinstance(type_, Named) or type_.name in FUNDAMENTALS:
        return False
    name = _type_name(type_)
    return bool(_CLASS_NAME.match(name)) or name == "TObject"


def _procedure(type_: Function) -> str:
    parameters = _parameter_list(type_.parameters)
    if parameters == "()":
        parameters = ""
    result = type_.result
    if result is None or result == Named("void"):
        text = f"procedure{parameters}"
    else:
        text = f"function{parameters}: {delphi_type(result)}"
    if type_.convention != "__fastcall":
        text += "; " + _CONVENTIONS.get(type_.convention or "", "cdecl")
    return text


def delphi_type(type_: Type) -> str:
    """``type_`` written as in a Delphi parameter list (``var Integer``, ``PAnsiChar`` ...)."""
    if isinstance(type_, Named):
        name = _type_name(type_)
        return f"const {name}" if "const" in type_.cv.split() else name
    if isinstance(type_, Pointer):
        target = type_.target
        if type_.token == "&":
            if isinstance(target, Named) and "const" in target.cv.split():
                return "const " + delphi_type(Named(target.name, "", target.parts))
            return "var " + delphi_type(target)
        if type_.token != "*":
            return render(type_)
        if isinstance(target, Named):
            if target.name in _POINTER_NAMES:
                return _POINTER_NAMES[target.name]
            if _is_class(target):
                return _type_name(target)
            return "^" + _type_name(target)
        if isinstance(target, Function):
            return _procedure(target)
        return "^" + delphi_type(target)
    if isinstance(type_, Array):
        element = delphi_type(type_.target)
        if type_.size and int(type_.size) > 0:
            return f"array[0..{int(type_.size) - 1}] of {element}"
        # No size, or a zero-size array (a0$<type>): no index range to show.
        return f"array of {element}"
    if isinstance(type_, Function):
        return _procedure(type_)
    assert isinstance(type_, MemberPointer)
    return render(type_)


def _open_array(parameters: Sequence[Type], index: int) -> Optional[str]:
    """``const array of T`` for Delphi's open array pair ``px<T>`` + ``xi`` (pointer, high bound)."""
    if index + 1 >= len(parameters):
        return None
    first, second = parameters[index], parameters[index + 1]
    if second != Named("int", "const"):
        return None
    if not isinstance(first, Pointer) or first.token != "*" or not isinstance(first.target, Named):
        return None
    element = first.target
    if "const" not in element.cv.split():
        return None
    if element.parts and element.parts[-1].kind == NAME and element.parts[-1].text == "TVarRec":
        return "const array of const"
    return "const array of " + _type_name(element)


def _parameter_list(parameters: Sequence[Type]) -> str:
    if len(parameters) == 1 and parameters[0] == Named("void"):
        return "()"
    out: List[str] = []
    index = 0
    while index < len(parameters):
        combined = _open_array(parameters, index)
        if combined is not None:
            out.append(combined)
            index += 2
            continue
        out.append(delphi_type(parameters[index]))
        index += 1
    return "(" + ", ".join(out) + ")"


# ------------------------------------------------------------------ rendering


def render_delphi(text: str, symbol: BorlandSymbol) -> Demangled:
    """Render a parsed Borland name as a Delphi path with a Delphi-style parameter list."""
    try:
        return _render_delphi(text, symbol)
    except (RecursionError, MemoryError):
        raise LimitExceeded("name is too complex to demangle") from None


def _render_delphi(text: str, symbol: BorlandSymbol) -> Demangled:
    budget = Budget()
    evidence = borland_evidence(symbol)
    if symbol.rtti is not None:
        assert symbol.rtti_type is not None
        type_ = symbol.rtti_type
        name = _rtti_name(type_)
        if symbol.rtti == RTTI_TYPEINFO:
            full = budget.check(f"TypeInfo({name})")
        else:
            full = budget.check(f"{name} type descriptor")
        return Demangled(DELPHI, text, full, full, KIND_SPECIAL, ".", evidence=evidence)
    path = budget.check(_path(symbol.components))
    components = symbol.components
    if symbol.vtable:
        full = budget.check(path + " virtual table")
        return Demangled(
            DELPHI, text, full, full, KIND_SPECIAL, ".", evidence=evidence, defines_class=_scope(components)
        )
    if not symbol.function:
        return Demangled(DELPHI, text, path, path, KIND_DATA, ".", evidence=evidence, signature=Signature())
    parameters = _parameter_list(symbol.parameters)
    if symbol.calling_convention != "__fastcall":
        parameters += "; " + _CONVENTIONS.get(symbol.calling_convention or "", "cdecl")
    # Delphi always qualifies a name by its unit, so ``Unit.Routine`` is a
    # plain routine.  ``Unit.Class.Method`` and ``Unit.Namespace.Routine``
    # look alike, though: since Delphi XE2 unit names are dotted
    # (System.SysUtils.IntToStr), so the number of components does not show
    # whether there is a hidden Self.  Only the name itself (constructors,
    # destructors) or a class proven by other names of the binary (see
    # :func:`with_known_classes`) settles it.
    member = certain_membership(symbol)
    if member is None and len(components) == 2:
        member = False
    owner = _scope(components[:-1]) or None
    signature = borland_signature(symbol, member, owner)
    defines_class = (owner or "") if components[-1].kind in (CONSTRUCTOR, DESTRUCTOR) else ""
    return Demangled(
        DELPHI,
        text,
        budget.check(path + parameters),
        path,
        KIND_FUNCTION,
        ".",
        parameters=budget.check(parameters),
        signature=signature,
        evidence=evidence,
        defines_class=defines_class,
    )


def _scope(components: Sequence[BorlandName]) -> str:
    """The ``::``-joined Delphi spelling of a scope (the key of :attr:`~.model.Demangled.defines_class`)."""
    return "::".join(_component(part) for part in components)


def with_known_classes(result: Demangled, classes: AbstractSet[str]) -> Demangled:
    """``result`` with a hidden ``Self`` when its scope is a class proven by other names of the binary.

    ``classes`` holds the :attr:`~.model.Demangled.defines_class` values of the
    binary's names (virtual tables, constructors and destructors).  Only Delphi
    routines whose membership the name leaves open are changed: in Delphi a
    routine qualified by a class is a method (class methods also receive a
    hidden ``Self``), while one qualified by a unit is a plain routine.
    """
    signature = result.signature
    if (
        result.scheme != DELPHI
        or result.kind != KIND_FUNCTION
        or signature is None
        or signature.member is not None
        or not signature.scope
        or signature.scope not in classes
    ):
        return result
    return replace(result, signature=replace(signature, member=True, owner=signature.scope))


def _rtti_name(type_: Type) -> str:
    """The type a ``TypeInfo`` or type descriptor is for, written unambiguously.

    Classes and records keep their full dotted path (``Classes.TList``),
    well-known ``System`` types their Delphi alias (``string``).  Pointers are
    written explicitly (``^Classes.TList``), also to classes: ``delphi_type``
    shows a pointer to a class by the class name alone, as a Delphi parameter
    list does, but the descriptors of ``TList`` and ``TList *`` are different
    symbols.
    """
    if isinstance(type_, Named):
        if not type_.parts:
            return delphi_type(type_)
        alias = _class_name(type_.parts)
        name = alias if alias != _component(type_.parts[-1]) else _path(type_.parts)
        return f"const {name}" if "const" in type_.cv.split() else name
    if isinstance(type_, Pointer) and type_.token == "*":
        target = type_.target
        if isinstance(target, Named) and target.name in _POINTER_NAMES and not target.parts:
            return _POINTER_NAMES[target.name]
        if isinstance(target, Function):
            return delphi_type(type_)
        return "^" + _rtti_name(target)
    return delphi_type(type_)


def looks_like_delphi(symbol: BorlandSymbol) -> bool:
    """Heuristic: was this Borland-mangled name produced by the Delphi compiler?

    True for linker procedures (``@Unit@@Name``, which C++ cannot produce) and
    ``TypeInfo`` pointers, and for ``__fastcall`` routines (Delphi's default
    ``register`` convention) whose first component is spelled like a Delphi
    unit name (``Sysutils``: Delphi writes unit names with only the first
    letter capitalized).  Data symbols carry no such signal and are not
    considered Delphi here.  C++Builder code can look the same name by name
    (``@Unit1@TForm1@Button1Click$qqrp14System@TObject``), which is why the
    commands decide per binary (see :func:`~.detector.preferred_schemes`).
    """
    evidence = borland_evidence(symbol)
    if evidence:
        return evidence == "delphi"
    components = symbol.components
    if symbol.vtable or not symbol.function or len(components) < 2:
        return False
    first = components[0]
    if first.kind != NAME or not _UNIT_NAME.match(first.text):
        return False
    if symbol.calling_convention != "__fastcall":
        return False
    return all(part.kind in (NAME, TEMPLATE, CONSTRUCTOR, DESTRUCTOR) for part in components)


def parse_delphi(name: object) -> Demangled:
    """Demangle a Borland-mangled Delphi name or raise :class:`~.errors.ParseError`."""
    text, symbol = parse_borland_symbol(name)
    return render_delphi(text, symbol)


def demangle_delphi(name: str) -> Optional[str]:
    """Return the Delphi rendering of ``name``, or ``None`` if it is not mangled."""
    try:
        return parse_delphi(name).full
    except ParseError:
        return None

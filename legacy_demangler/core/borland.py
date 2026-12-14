"""Borland C++ / C++Builder demangler (also used for Delphi symbols).

The scheme, as documented in Agner Fog's "Calling conventions for different
C++ compilers and operating systems" (section 8.2 and tables 9-17)::

    @[@]<scope>@...@<name>[$[x|w]q[q<cc>]<parameters>]

* ``<scope>``/``<name>``: identifiers, ``%<name>$t<type>...$i<type>$<value>%``
  template names, and as the last component ``$b<op>`` operators
  (``$bctr``/``$bdtr`` constructor/destructor, ``$badd`` ``+`` ...) or
  ``$o<type>`` conversion operators.  A leading ``@@`` marks template
  functions and members of templates; ``@@<class>@3`` is a virtual table.
  An empty component (``@System@@LStrAsg``) marks a Delphi linker
  procedure.
* ``@$xt$<type>`` is a C++Builder type descriptor (``__tpdsc__``) and
  ``@$xp$<type>`` a Delphi ``TypeInfo`` pointer (exported by every package).
* ``x``/``w`` before ``q``: const/volatile member function.
* ``q<cc>`` after ``q``: calling convention (``r`` __fastcall, ``s``
  __stdcall, ``f`` __fortran, ``m`` __msfastcall, ``i`` __interrupt); the
  same applies to function types inside parameters (``pqqrpv$v`` is a
  pointer to a ``__fastcall`` function).
* Parameters: ``v c s i l j f d g o b e`` (void, char, short, int, long,
  __int64, float, double, long double, bool, wchar_t, ...), ``zc`` signed
  char, ``u`` unsigned, ``x``/``w`` const/volatile, ``p``/``r`` pointer and
  reference, ``n``/``m`` far pointer/reference, ``up``/``ur``/``um`` huge
  pointer, _seg pointer, huge reference, ``a<n>$<type>`` array,
  ``q<params>$<ret>`` function, ``M<class><type>`` member pointer,
  ``<len><name>`` class or enum names (``12ios@seek_dir``), and ``t<n>``
  (n = 1-9, a-z) repeating parameter n.
* Template value arguments ``$i<type>$<value>`` are written according to
  their type (``true``, ``'A'``, ``(Color)2``); pointer and reference
  arguments may name an object or function by its mangled name.

Return types are not encoded.  Output is conventional C++:
``__fastcall Classes::TList::Add(void *)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Dict, List, Optional, Sequence, Tuple, Union

from .declarator import (
    FUNDAMENTALS,
    Array,
    Function,
    MemberPointer,
    Named,
    Pointer,
    Type,
    render,
    render_parameters,
)
from .errors import LimitExceeded, ParseError
from .model import (
    BORLAND,
    CC_CDECL,
    CC_FASTCALL,
    CC_FORTRAN,
    CC_INTERRUPT,
    CC_MSFASTCALL,
    CC_STDCALL,
    EVIDENCE_CPP,
    EVIDENCE_DELPHI,
    KIND_DATA,
    KIND_FUNCTION,
    KIND_SPECIAL,
    Demangled,
    Signature,
)
from .reader import MAX_STEPS, Budget, ByteReader, check_symbol

__all__ = [
    "BorlandName",
    "BorlandSymbol",
    "TemplateValue",
    "borland_evidence",
    "certain_membership",
    "demangle_borland",
    "is_borland_candidate",
    "parse_borland",
    "parse_borland_symbol",
    "render_borland",
]

_BASIC = MappingProxyType({
    "v": "void",
    "c": "char",
    "s": "short",
    "i": "int",
    "l": "long",
    "j": "__int64",
    "f": "float",
    "d": "double",
    "g": "long double",
    "o": "bool",
    "b": "wchar_t",
    "e": "...",
})
_UNSIGNED = MappingProxyType({"c": "unsigned char", "s": "unsigned short", "i": "unsigned int", "l": "unsigned long", "j": "unsigned __int64"})
_POINTERS = MappingProxyType({"p": "*", "r": "&", "n": "far *", "m": "far &"})
_U_POINTERS = MappingProxyType({"p": "huge *", "r": "_seg *", "m": "huge &"})
_CALLING_CONVENTIONS = MappingProxyType({"r": "__fastcall", "s": "__stdcall", "f": "__fortran", "m": "__msfastcall", "i": "__interrupt"})
#: Calling-convention keyword -> :data:`~.model.CONVENTIONS` entry.
CONVENTION_IDS = MappingProxyType({
    None: CC_CDECL,
    "__fastcall": CC_FASTCALL,
    "__stdcall": CC_STDCALL,
    "__fortran": CC_FORTRAN,
    "__msfastcall": CC_MSFASTCALL,
    "__interrupt": CC_INTERRUPT,
})
_OPERATORS = MappingProxyType({
    "subs": "[]",
    "call": "()",
    "arow": "->",
    "inc": "++",
    "dec": "--",
    "new": " new",
    "nwa": " new[]",
    "dele": " delete",
    "dla": " delete[]",
    "ind": "*",
    "adr": "&",
    "add": "+",
    "sub": "-",
    "not": "!",
    "cmp": "~",
    "arwm": "->*",
    "mul": "*",
    "div": "/",
    "mod": "%",
    "lsh": "<<",
    "rsh": ">>",
    "lss": "<",
    "gtr": ">",
    "leq": "<=",
    "geq": ">=",
    "eql": "==",
    "neq": "!=",
    "and": "&",
    "or": "|",
    "xor": "^",
    "land": "&&",
    "lor": "||",
    "asg": "=",
    "rmul": "*=",
    "rdiv": "/=",
    "rmod": "%=",
    "rplu": "+=",
    "rmin": "-=",
    "rlsh": "<<=",
    "rrsh": ">>=",
    "rand": "&=",
    "ror": "|=",
    "rxor": "^=",
    "coma": ",",
})
#: Operators that are implicitly static members (no ``this``).
STATIC_OPERATORS = frozenset({"operator new", "operator new[]", "operator delete", "operator delete[]"})
_REF_DIGITS = "123456789abcdefghijklmnopqrstuvwxyz"
_MAX_PARAMETERS = 256
_CHAR_TYPES = ("char", "signed char")

# Name component kinds.
NAME = "name"
TEMPLATE = "template"
CONSTRUCTOR = "constructor"
DESTRUCTOR = "destructor"
OPERATOR = "operator"
CONVERSION = "conversion"
LINKPROC = "linkproc"

# Runtime type information kinds (``@$x<kind>$<type>``).
RTTI_DESCRIPTOR = "t"
RTTI_TYPEINFO = "p"


@dataclass(frozen=True)
class TemplateValue:
    """A non-type template argument: its type and an integer or a named entity."""

    type: Type
    value: int = 0
    entity: Optional["BorlandSymbol"] = None


TemplateArgument = Union[Named, Pointer, MemberPointer, Array, Function, TemplateValue]


@dataclass(frozen=True)
class BorlandName:
    """One ``@``-separated component of a Borland name."""

    kind: str
    text: str = ""
    arguments: Tuple[TemplateArgument, ...] = ()
    conversion: Optional[Type] = None


@dataclass(frozen=True)
class BorlandSymbol:
    """The parsed structure of a Borland name (rendering is separate)."""

    components: Tuple[BorlandName, ...]
    template: bool = False
    vtable: bool = False
    function: bool = False
    qualifiers: Tuple[str, ...] = ()
    calling_convention: Optional[str] = None
    parameters: Tuple[Type, ...] = ()
    rtti: Optional[str] = None
    rtti_type: Optional[Type] = None


class _Fail(ParseError):
    """Internal: this input is not a valid Borland name."""


def _fail(message: str = "not a valid Borland name") -> _Fail:
    return _Fail(message)


def _is_identifier(text: str) -> bool:
    if not text or not (text[0].isalpha() or text[0] == "_"):
        return False
    return all(char.isalnum() or char == "_" for char in text)


# ----------------------------------------------------------------- C++ text


def char_literal(value: int, prefix: str = "") -> str:
    """``'A'``, ``'\\''`` or ``'\\x0a'`` (``L'A'`` with ``prefix="L"``)."""
    if 0x20 <= value < 0x7F:
        char = chr(value)
        if char in "'\\":
            char = "\\" + char
        return f"{prefix}'{char}'"
    if 0 <= value <= 0xFF:
        return f"{prefix}'\\x{value:02x}'"
    return f"{prefix}'\\x{value & 0xFFFFFFFF:x}'"


def cpp_value(argument: TemplateValue) -> str:
    """A template value argument in C++ syntax, written according to its type."""
    type_ = argument.type
    if argument.entity is not None:
        name = _symbol_name(argument.entity)
        return ("&" + name) if isinstance(type_, Pointer) and type_.token.endswith("*") else name
    value = argument.value
    if isinstance(type_, Named):
        if type_.name == "bool":
            if value in (0, 1):
                return "true" if value else "false"
            return f"(bool){value}"
        if type_.name in _CHAR_TYPES:
            return char_literal(value)
        if type_.name == "wchar_t":
            return char_literal(value, "L")
        if type_.name not in FUNDAMENTALS:
            return f"({type_.name}){value}"
    return str(value)


def cpp_argument(argument: TemplateArgument) -> str:
    if isinstance(argument, TemplateValue):
        return cpp_value(argument)
    return render(argument)


def _component_base(component: BorlandName) -> str:
    if component.kind == TEMPLATE:
        return component.text + "<" + ", ".join(cpp_argument(argument) for argument in component.arguments) + ">"
    return component.text


def _component_text(component: BorlandName) -> str:
    if component.kind == LINKPROC:
        return "__linkproc__ " + component.text
    if component.kind == CONSTRUCTOR:
        return component.text
    if component.kind == DESTRUCTOR:
        return "~" + component.text
    return _component_base(component)


def _symbol_name(symbol: BorlandSymbol) -> str:
    return "::".join(_component_text(part) for part in symbol.components)


# ------------------------------------------------------------------- parser


class _Parser:
    __slots__ = ("budget", "lengths")

    def __init__(self, budget: Budget) -> None:
        self.budget = budget
        #: ``id(type) -> (type, lower bound of its rendered length)`` (see :meth:`_min_length`).
        self.lengths: Dict[int, Tuple[Type, int]] = {}

    # -- output bounds -----------------------------------------------------------------
    #
    # ``t<n>`` repeats a parameter by reference, so a short name can describe a
    # type whose rendering is exponentially long.  The parser keeps a lower
    # bound of the rendered length of everything it builds and stops as soon
    # as that bound passes the output cap, before anything is rendered.  Every
    # bound below is at most the length the C++ rendering has, so a name
    # rejected here would also be rejected by the output check of
    # :func:`render_borland`.

    def _too_long(self, length: int) -> None:
        if length > self.budget.max_output:
            raise LimitExceeded("demangled name is too long")

    def _min_length(self, type_: Type) -> int:
        """A lower bound of ``len(render(type_))``, memoized per type object (O(type nodes))."""
        entry = self.lengths.get(id(type_))
        if entry is not None and entry[0] is type_:
            return entry[1]
        if isinstance(type_, Named):
            length = len(type_.name) + (len(type_.cv) + 1 if type_.cv else 0)
        elif isinstance(type_, Pointer):
            length = len(type_.token) + len(type_.cv) + self._min_length(type_.target)
        elif isinstance(type_, MemberPointer):
            length = len(type_.owner) + 3 + len(type_.cv) + self._min_length(type_.target)
        elif isinstance(type_, Array):
            length = 2 + len(type_.size) + self._min_length(type_.target)
        else:
            parameters = type_.parameters
            if len(parameters) == 1 and parameters[0] == Named("void"):
                length = 2
            else:
                length = 2 + sum(self._min_length(parameter) for parameter in parameters)
                length += 2 * max(len(parameters) - 1, 0)
            if type_.result is not None:
                length += self._min_length(type_.result)
            length += len(type_.convention or "")
        self.lengths[id(type_)] = (type_, length)
        return length

    def _argument_min_length(self, argument: TemplateArgument) -> int:
        """A lower bound of the rendered length of a template argument."""
        if not isinstance(argument, TemplateValue):
            return self._min_length(argument)
        if argument.entity is not None:
            return self._components_min_length(argument.entity.components)
        text = str(argument.value)
        type_ = argument.type
        if isinstance(type_, Named) and (type_.name in _CHAR_TYPES or type_.name == "wchar_t"):
            # Character values are written as literals ('A', '\x12c'), at least three characters.
            return min(len(text), 3)
        return len(text)

    def _components_min_length(self, components: Sequence[BorlandName]) -> int:
        """A lower bound of the length of the ``::``-joined C++ spelling of ``components``."""
        length = 2 * max(len(components) - 1, 0)
        for component in components:
            length += len(component.text)
            if component.kind == TEMPLATE:
                arguments = component.arguments
                length += 2 + sum(self._argument_min_length(argument) for argument in arguments)
                length += 2 * max(len(arguments) - 1, 0)
            elif component.kind == DESTRUCTOR:
                length += 1
            elif component.kind == LINKPROC:
                length += len("__linkproc__ ")
        return length

    # -- names -----------------------------------------------------------------------

    def identifier(self, r: ByteReader) -> str:
        start = r.pos
        while True:
            char = r.peek()
            if char.isascii() and (char.isalnum() or char == "_"):
                r.pos += 1
            else:
                break
        # Charge the scan: embedded names re-parse prefixes of the input.
        self.budget.tick(r.pos - start)
        text = r.text[start : r.pos]
        if not _is_identifier(text):
            raise _fail("invalid identifier")
        return text

    def template_value(self, r: ByteReader, type_: Type) -> TemplateValue:
        if isinstance(type_, (Pointer, MemberPointer)) and r.peek() == "@":
            return TemplateValue(type_, entity=self.embedded_symbol(r))
        negative = r.accept("-")
        digits = r.read_digits()
        if not digits:
            raise _fail("template value without digits")
        value = int(digits)
        return TemplateValue(type_, -value if negative else value)

    def embedded_symbol(self, r: ByteReader) -> BorlandSymbol:
        """A mangled name used as a template argument; it ends where the argument list continues."""
        text = r.text
        start = r.pos
        index = start + 1
        while index < r.end:
            self.budget.tick()
            char = text[index]
            if char == "%" or (char == "$" and index + 1 < r.end and text[index + 1] in "ti"):
                # Every attempt re-parses the prefix: charge it, so a long scan hits the step cap.
                self.budget.tick(index - start)
                try:
                    symbol = _Parser(self.budget).symbol(text[start:index])
                except LimitExceeded:
                    raise
                except ParseError:
                    symbol = None
                if symbol is not None and not symbol.vtable and symbol.rtti is None:
                    r.pos = index
                    return symbol
            index += 1
        raise _fail("invalid template argument name")

    def template_name(self, r: ByteReader) -> BorlandName:
        self.budget.enter()
        try:
            r.expect("%")
            name = self.identifier(r)
            arguments: List[TemplateArgument] = []
            total = 0
            while r.accept("$"):
                self.budget.tick()
                kind = r.next()
                if kind == "t":
                    arguments.append(self.type(r))
                elif kind == "i":
                    type_ = self.type(r)
                    r.expect("$")
                    arguments.append(self.template_value(r, type_))
                else:
                    raise _fail("unknown template argument kind")
                if len(arguments) > _MAX_PARAMETERS:
                    raise LimitExceeded("too many template arguments")
                total += self._argument_min_length(arguments[-1]) + 2
                self._too_long(total)
            if not arguments:
                raise _fail("template without arguments")
            r.expect("%")
            return BorlandName(TEMPLATE, name, tuple(arguments))
        finally:
            self.budget.leave()

    def special(self, r: ByteReader, owner: Optional[BorlandName]) -> BorlandName:
        r.expect("$")
        kind = r.next()
        if kind == "b":
            start = r.pos
            while "a" <= r.peek() <= "z":
                r.pos += 1
            code = r.text[start : r.pos]
            if code in ("ctr", "dtr"):
                if owner is None:
                    raise _fail("constructor or destructor outside a class")
                base = owner.text
                return BorlandName(CONSTRUCTOR if code == "ctr" else DESTRUCTOR, base)
            operator = _OPERATORS.get(code)
            if operator is None:
                raise _fail("unknown operator code")
            return BorlandName(OPERATOR, "operator" + operator)
        if kind == "o":
            target = self.type(r)
            return BorlandName(CONVERSION, "operator " + render(target), conversion=target)
        raise _fail("unknown special name")

    def components(self, r: ByteReader, stop_at_signature: bool) -> List[BorlandName]:
        """Components up to the end of ``r`` (or the signature's ``$``)."""
        self.budget.enter()
        try:
            out: List[BorlandName] = []
            linkproc = False
            while True:
                self.budget.tick()
                char = r.peek()
                previous = out[-1] if out else None
                if char == "%":
                    component = self.template_name(r)
                elif char == "$":
                    component = self.special(r, previous)
                elif char == "@" and out and not linkproc:
                    linkproc = True
                    r.pos += 1
                    continue
                else:
                    text = self.identifier(r)
                    component = BorlandName(LINKPROC if linkproc else NAME, text)
                if linkproc and component.kind != LINKPROC:
                    raise _fail("invalid linker procedure name")
                linkproc = False
                out.append(component)
                if len(out) > _MAX_PARAMETERS:
                    raise LimitExceeded("too many name components")
                char = r.peek()
                if char == "@":
                    if component.kind not in (NAME, TEMPLATE):
                        raise _fail("special name in the middle of a qualified name")
                    r.pos += 1
                    continue
                if not (stop_at_signature and char == "$") and not r.eof():
                    raise _fail("unexpected character in name")
                # Template arguments are only written out later: bound the name first.
                self._too_long(self._components_min_length(out))
                return out
        finally:
            self.budget.leave()

    def class_name(self, r: ByteReader) -> Named:
        length = r.read_decimal()
        if length <= 0:
            raise _fail("empty class name")
        text = r.take(length)
        components = self.components(ByteReader(text), stop_at_signature=False)
        if any(part.kind not in (NAME, TEMPLATE) for part in components):
            raise _fail("invalid class name")
        name = self.budget.check("::".join(_component_base(part) for part in components))
        return Named(name, parts=tuple(components))

    # -- types -------------------------------------------------------------------------

    def convention(self, r: ByteReader) -> Optional[str]:
        """An optional ``q<cc>`` calling convention after a function's ``q``."""
        if r.peek() != "q":
            return None
        r.skip(1)
        convention = _CALLING_CONVENTIONS.get(r.next())
        if convention is None:
            raise _fail("unknown calling convention")
        return convention

    def type(self, r: ByteReader) -> Type:
        self.budget.enter()
        try:
            cv_parts = []
            while r.peek() in ("x", "w"):
                cv_parts.append("const" if r.next() == "x" else "volatile")
            cv = " ".join(dict.fromkeys(cv_parts))
            char = r.peek()
            if char == "u":
                second = r.peek(1)
                if second in _UNSIGNED:
                    r.skip(2)
                    return Named(_UNSIGNED[second], cv)
                if second in _U_POINTERS:
                    r.skip(2)
                    return Pointer(self.type(r), _U_POINTERS[second], cv)
                raise _fail("unknown unsigned type")
            if char == "z":
                if r.peek(1) != "c":
                    raise _fail("unknown signed type")
                r.skip(2)
                return Named("signed char", cv)
            if char in _BASIC:
                r.skip(1)
                return Named(_BASIC[char], cv)
            if char in _POINTERS:
                r.skip(1)
                return Pointer(self.type(r), _POINTERS[char], cv)
            if char == "a":
                r.skip(1)
                size = r.read_digits()
                r.expect("$")
                if cv:
                    raise _fail("qualified array type")
                return Array(self.type(r), str(int(size)) if size else "")
            if char == "q":
                r.skip(1)
                convention = self.convention(r)
                parameters = self.parameters(r, terminator="$")
                r.expect("$")
                if cv:
                    raise _fail("qualified function type")
                function = Function(tuple(parameters), self.type(r), convention)
                self._too_long(self._min_length(function))
                return function
            if char == "M":
                r.skip(1)
                owner = self.class_name(r)
                return MemberPointer(owner.name, self.type(r), cv)
            if "0" <= char <= "9":
                named = self.class_name(r)
                return Named(named.name, cv, named.parts)
            raise _fail("unknown type code")
        finally:
            self.budget.leave()

    def parameters(self, r: ByteReader, terminator: Optional[str]) -> List[Type]:
        out: List[Type] = []
        # Lower bound of the rendered list "(a, b, ...)": every parameter and its separator.
        total = 0
        while not r.eof() and r.peek() != terminator:
            self.budget.tick()
            if r.peek() == "t":
                r.skip(1)
                index = _REF_DIGITS.find(r.next()) + 1
                if index <= 0 or index > len(out):
                    raise _fail("reference to an unknown parameter")
                out.append(out[index - 1])
            else:
                out.append(self.type(r))
            if len(out) > _MAX_PARAMETERS:
                raise LimitExceeded("too many parameters")
            total += self._min_length(out[-1]) + 2
            self._too_long(total)
        return out

    # -- symbol -----------------------------------------------------------------------

    def rtti(self, text: str) -> BorlandSymbol:
        """``@$xt$<type>`` (type descriptor) or ``@$xp$<type>`` (Delphi TypeInfo)."""
        r = ByteReader(text, 5)
        kind = text[3]
        type_ = self.type(r)
        if not r.eof():
            raise _fail("unexpected characters after a type descriptor")
        return BorlandSymbol((), rtti=kind, rtti_type=type_)

    def symbol(self, text: str) -> BorlandSymbol:
        if len(text) > 5 and text.startswith("@$x") and text[4] == "$" and text[3] in (RTTI_DESCRIPTOR, RTTI_TYPEINFO):
            return self.rtti(text)
        r = ByteReader(text)
        r.expect("@")
        template = r.accept("@")
        if template and len(text) > 4 and text.endswith("@3"):
            # @@<class>@3: virtual table.
            try:
                parts: Optional[List[BorlandName]] = self.components(
                    ByteReader(text, 2, len(text) - 2), stop_at_signature=False
                )
            except LimitExceeded:
                raise
            except ParseError:
                parts = None
            if parts and all(part.kind in (NAME, TEMPLATE) for part in parts):
                return BorlandSymbol(tuple(parts), template=True, vtable=True)
        components = self.components(r, stop_at_signature=True)
        if not r.accept("$"):
            if components[-1].kind not in (NAME, TEMPLATE, LINKPROC):
                raise _fail("special name without a signature")
            return BorlandSymbol(tuple(components), template=template)
        qualifiers = []
        while r.peek() in ("x", "w"):
            qualifiers.append("const" if r.next() == "x" else "volatile")
        r.expect("q")
        convention = self.convention(r)
        parameters = self.parameters(r, terminator=None)
        return BorlandSymbol(
            tuple(components),
            template=template,
            function=True,
            qualifiers=tuple(dict.fromkeys(qualifiers)),
            calling_convention=convention,
            parameters=tuple(parameters),
        )


def is_borland_candidate(name: str) -> bool:
    """Cheap pre-check: could ``name`` be a Borland name at all?"""
    return len(name) > 1 and name[0] == "@" and not name.startswith(("@GUARD@", "@LOCAL@"))


def parse_borland_symbol(name: object, *, max_steps: int = MAX_STEPS) -> Tuple[str, BorlandSymbol]:
    """Parse ``name`` into a :class:`BorlandSymbol` or raise :class:`~.errors.ParseError`.

    ``max_steps`` caps the parsing work (:class:`~.errors.LimitExceeded` past it).
    """
    text = check_symbol(name)
    if not is_borland_candidate(text):
        raise ParseError("not a Borland name: no '@' prefix")
    try:
        return text, _Parser(Budget(max_steps=max_steps)).symbol(text)
    except _Fail as exc:
        raise ParseError(exc.message, exc.position) from None
    except (RecursionError, MemoryError):
        raise LimitExceeded("name is too complex to demangle") from None


# --------------------------------------------------------------- signatures


def _function_parameters(symbol: BorlandSymbol) -> Tuple[Type, ...]:
    parameters = symbol.parameters
    if len(parameters) == 1 and parameters[0] == Named("void"):
        return ()
    return parameters


def certain_membership(symbol: BorlandSymbol) -> Optional[bool]:
    """Whether the function certainly has an implicit ``this`` (``None``: the name does not say)."""
    components = symbol.components
    last = components[-1]
    if last.kind in (CONSTRUCTOR, DESTRUCTOR, CONVERSION) or symbol.qualifiers:
        return True
    if last.kind == LINKPROC or len(components) == 1:
        return False
    if last.kind == OPERATOR and last.text in STATIC_OPERATORS:
        return False
    return None


def borland_signature(symbol: BorlandSymbol, member: Optional[bool], owner: Optional[str]) -> Signature:
    return Signature(
        parameters=_function_parameters(symbol),
        convention=CONVENTION_IDS.get(symbol.calling_convention),
        member=member,
        owner=owner if member else None,
        this_cv=" ".join(part for part in symbol.qualifiers),
        # Constructors and destructors take hidden allocation/deletion flags.
        hidden_arguments=symbol.components[-1].kind in (CONSTRUCTOR, DESTRUCTOR),
        scope=owner,
    )


def borland_evidence(symbol: BorlandSymbol) -> str:
    """A strong hint about the compiler: ``"delphi"``, ``"c++"`` or ``""``.

    Linker procedures and ``TypeInfo`` pointers only exist in Delphi code;
    type descriptors, the C++ standard library namespaces and ``__cdecl``
    member functions only in C++Builder code.
    """
    if symbol.rtti == RTTI_TYPEINFO:
        return EVIDENCE_DELPHI
    if symbol.rtti == RTTI_DESCRIPTOR:
        return EVIDENCE_CPP
    components = symbol.components
    if any(part.kind == LINKPROC for part in components):
        return EVIDENCE_DELPHI
    if components and components[0].kind == NAME and components[0].text in ("std", "_STL", "stlp_std"):
        return EVIDENCE_CPP
    if symbol.function and symbol.calling_convention is None and len(components) >= 2:
        return EVIDENCE_CPP
    if symbol.function and any(parameter == Named("...") for parameter in symbol.parameters):
        return EVIDENCE_CPP
    return ""


# ---------------------------------------------------------------- rendering


def render_borland(text: str, symbol: BorlandSymbol) -> Demangled:
    """Render a parsed Borland name in C++ syntax."""
    try:
        return _render_borland(text, symbol)
    except (RecursionError, MemoryError):
        raise LimitExceeded("name is too complex to demangle") from None


def _render_borland(text: str, symbol: BorlandSymbol) -> Demangled:
    budget = Budget()
    evidence = borland_evidence(symbol)
    if symbol.rtti is not None:
        assert symbol.rtti_type is not None
        type_text = render(symbol.rtti_type)
        if symbol.rtti == RTTI_TYPEINFO:
            full = budget.check(f"TypeInfo({type_text})")
        else:
            full = budget.check(f"{type_text} type descriptor")
        return Demangled(BORLAND, text, full, full, KIND_SPECIAL, evidence=evidence)
    name = budget.check(_symbol_name(symbol))
    if symbol.vtable:
        full = budget.check(name + " virtual table")
        return Demangled(BORLAND, text, full, full, KIND_SPECIAL, evidence=evidence)
    if not symbol.function:
        return Demangled(BORLAND, text, name, name, KIND_DATA, evidence=evidence, signature=Signature())
    parameters = render_parameters(symbol.parameters)
    if symbol.qualifiers:
        parameters += " " + " ".join(symbol.qualifiers)
    full = name + parameters
    if symbol.calling_convention:
        full = symbol.calling_convention + " " + full
    owner = "::".join(_component_text(part) for part in symbol.components[:-1]) or None
    signature = borland_signature(symbol, certain_membership(symbol), owner)
    return Demangled(
        BORLAND,
        text,
        budget.check(full),
        name,
        KIND_FUNCTION,
        parameters=budget.check(parameters),
        signature=signature,
        evidence=evidence,
    )


def parse_borland(name: object) -> Demangled:
    """Demangle a Borland name or raise :class:`~.errors.ParseError`."""
    text, symbol = parse_borland_symbol(name)
    return render_borland(text, symbol)


def demangle_borland(name: str) -> Optional[str]:
    """Return the demangled Borland name, or ``None`` if ``name`` is not one."""
    try:
        return parse_borland(name).full
    except ParseError:
        return None

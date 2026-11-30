"""Watcom C/C++ (Watcom 10.x/11.x, Open Watcom) demangler.

Watcom names start with ``W?`` and have the shape::

    W?<name>$[:<scope>$]... <storage> <type>

``<name>`` is an identifier ending in ``$``, a ``$``-prefixed operator code
(``$CT`` constructor, ``$DT`` destructor, ``$CV`` conversion, ``$NW``/``$NA``
new, ``$DL``/``$DA`` delete, ``$A?`` assignment, ``$R?`` relational, ``$O?``
other operators, ``$W??`` compiler-generated objects) or a digit that repeats
an earlier name.  Scopes are listed innermost first; ``::`` after a scope
starts its template arguments (``1<type>``, ``0<base-32 value>Z|Y`` or an
embedded ``?<name>``).  Type codes: ``a`` char, ``c`` signed char, ``s``
short, ``i`` int, ``l`` long, ``z`` __int64, ``b`` float, ``d`` double,
``t`` long double, ``q`` bool, ``w`` wchar_t, ``v`` void, ``e`` ...,
modifiers ``u`` unsigned, ``x`` const, ``y`` volatile, ``n``/``f``/``g``/``h``
near/far/far16/huge, ``j`` __based(...), ``p``/``r``/``m`` pointer, reference,
member pointer, ``[n]`` arrays, ``(args)ret`` functions, ``.x(args)ret``
const member functions and ``$Name$`` class types.  Codes are case
insensitive.

The output reproduces the format of the Open Watcom demangler
(``bld/lib_misc/c/demangle.c``) as printed by Watcom's own tools, for
example ``void __near foo( int, int unsigned, char * )``.  Classic compilers
write ``$W`` object lengths as two base-36 digits, Open Watcom 2 as three;
both are accepted.  Truncated ``T?`` names are only demangled when the rest
of the name happens to be complete.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from .declarator import Chain, Function, Named, Type, join_cv
from .errors import LimitExceeded, ParseError
from .model import CC_WATCALL, KIND_DATA, KIND_FUNCTION, WATCOM, Demangled, Signature
from .reader import EOF, Budget, ByteReader, check_symbol

__all__ = ["demangle_watcom", "is_watcom_candidate", "parse_watcom"]

_BASIC = {
    "A": "char ",
    "B": "float ",
    "C": "char ",
    "D": "double ",
    "E": "... ",
    "I": "int ",
    "L": "long ",
    "Q": "bool ",
    "S": "short ",
    "T": "long double ",
    "V": "void ",
    "W": "wchar_t ",
    "Z": "__int64 ",
    "_": "",
}

_MODIFIERS = {
    "F": "__far ",
    "G": "__far16 ",
    "H": "__huge ",
    "J": "__based(",
    "N": "__near ",
    "U": "unsigned ",
    "X": "const ",
    "Y": "volatile ",
}

_POINTERS = {"M": "::* ", "P": "* ", "R": "& "}
_QUALIFIERS = {"X": "const", "Y": "volatile"}
_SEGMENTED = frozenset("FGH")

#: Canonical type names (see :data:`~.declarator.FUNDAMENTALS`).
_TYPE_NAMES = {
    "A": "char",
    "B": "float",
    "D": "double",
    "E": "...",
    "I": "int",
    "L": "long",
    "Q": "bool",
    "S": "short",
    "T": "long double",
    "V": "void",
    "W": "wchar_t",
    "Z": "__int64",
}
_SIGNED_INTEGERS = frozenset({"int", "long", "short", "__int64"})
_STATIC_OPERATORS = frozenset({"operator new", "operator new []", "operator delete", "operator delete []"})

_OPERATORS = (">>", "<<", "!", "[]", "->", "*", "++", "--", "-", "+", "&", "->*", "/", "%", ",", "()", "~", "^", "|", "&&", "||")
_RELATIONAL = ("==", "!=", "<", "<=", ">", ">=")
_ASSIGNMENT = ("=", "*=", "+=", "-=", "/=", "%=", ">>=", "<<=", "&=", "|=", "^=")

_OBJECTS = {
    "BI": "__onceonly",
    "DA": "__arrdtorblk",
    "DF": "__defarg",
    "DI": "__debuginfo",
    "DO": "__dtorobjblk",
    "MP": "__mbrptrthunk",
    "SI": "__staticinit",
    "TH": "__throwblk",
    "TI": "__typeid",
    "TS": "__typesig",
    "VA": "__rtti",
    "VB": "__vbtbl",
    "VF": "__vftbl",
    "VM": "__vmtbl",
    "VT": "__vfthunk",
    "ST": "__typstattab",
    "CM": "__stattabcmd",
    "UN": "<unique>",
}

_MAX_REPLICATE = 10
_CTOR = "\x01ctor"
_DTOR = "\x01dtor"
_SLOT = "\x02"  # placeholder declarator; validated names never contain it


class _Fail(ParseError):
    """Internal: this input is not a valid Watcom name."""


def _fail(message: str = "not a valid Watcom name") -> _Fail:
    return _Fail(message)


def _zap(text: str) -> str:
    """Remove one trailing space (the reference's ``ZAP_SPACE``)."""
    return text[:-1] if text.endswith(" ") else text


def _join_list(items: List[str], separator: str) -> str:
    """Every item but the last loses one trailing space before the separator."""
    if not items:
        return ""
    return separator.join([_zap(item) for item in items[:-1]] + [items[-1]])


def _base36(char: str) -> Optional[int]:
    if "0" <= char <= "9":
        return ord(char) - 48
    if "A" <= char <= "Z":
        return ord(char) - 55
    return None


class _Shared:
    """State shared with embedded names: replicated names, budget, length format."""

    __slots__ = ("budget", "replicate", "used_zz", "zz_digits")

    def __init__(self, budget: Budget, zz_digits: int) -> None:
        self.budget = budget
        self.replicate: List[str] = []
        self.zz_digits = zz_digits
        self.used_zz = False


class _Parser:
    __slots__ = (
        "cdtor_name",
        "cdtor_pending",
        "conversion",
        "conversion_type",
        "is_function",
        "last_base",
        "last_cdtor",
        "last_scopes",
        "parameter_types",
        "parameters_text",
        "r",
        "shared",
        "this_cv",
        "this_qualified",
        "top_base",
        "top_cdtor",
        "top_scopes",
        "top_type",
        "unsupported",
    )

    def __init__(self, r: ByteReader, shared: _Shared) -> None:
        self.r = r
        self.shared = shared
        self.cdtor_pending = False
        self.cdtor_name: Optional[str] = None
        self.conversion = False
        self.conversion_type: Optional[str] = None
        self.is_function = False
        self.last_scopes: List[str] = []
        self.last_base = ""
        self.last_cdtor = False
        self.top_scopes: List[str] = []
        self.top_base = ""
        self.top_cdtor = False
        self.top_type: Optional[Type] = None
        self.parameters_text = ""
        self.parameter_types: Tuple[Type, ...] = ()
        self.this_qualified = False
        self.this_cv = ""
        self.unsupported = False

    # -- character access ------------------------------------------------------------

    def cur(self) -> str:
        return self.r.peek().upper()

    def advance(self) -> None:
        self.r.skip(1)

    def prev(self) -> str:
        r = self.r
        return r.text[r.pos - 1].upper() if r.pos > 0 else EOF

    # -- lengths ---------------------------------------------------------------------

    def zz_len(self) -> int:
        value = 0
        for _ in range(self.shared.zz_digits):
            digit = _base36(self.cur())
            if digit is None:
                raise _fail()
            value = value * 36 + digit
            self.advance()
        self.shared.used_zz = True
        return value

    def base32(self) -> int:
        value = 0
        digits = 0
        while True:
            char = self.cur()
            if "0" <= char <= "9":
                digit = ord(char) - 48
            elif "A" <= char <= "V":
                digit = ord(char) - 55
            else:
                break
            value = value * 32 + digit
            digits += 1
            if value > 0x7FFFFFFFFFFFFFFF:
                raise LimitExceeded("template value is too large")
            self.advance()
        if not digits:
            raise _fail()
        return value

    # -- names -----------------------------------------------------------------------

    def name(self) -> str:
        char = self.cur()
        if "0" <= char <= "9":
            index = ord(char) - 48
            if index >= len(self.shared.replicate):
                raise _fail("reference to an unknown name")
            ident = self.shared.replicate[index]
            self.advance()
        else:
            r = self.r
            start = r.pos
            while True:
                raw = r.peek()
                if raw.isalnum() and raw.isascii() or raw in ("_", "."):
                    r.pos += 1
                else:
                    break
            if r.peek() != "$" or r.pos == start:
                raise _fail()
            ident = r.text[start : r.pos]
            r.pos += 1
            if len(self.shared.replicate) < _MAX_REPLICATE:
                self.shared.replicate.append(ident)
        if self.cdtor_pending:
            self.cdtor_name = ident
            self.cdtor_pending = False
        return ident

    def watcom_object(self) -> str:
        char = self.cur()
        if char == EOF:
            raise _fail()
        self.advance()
        second = self.cur()
        if second == EOF:
            raise _fail()
        self.advance()
        name = "__internal" if char == "A" else _OBJECTS.get(char + second, "__internal")
        length = self.zz_len()
        if length > self.r.remaining():
            raise _fail()
        self.r.skip(length)
        if self.cur() != "$":
            raise _fail()
        self.advance()
        return name

    def op_name(self) -> Tuple[str, bool]:
        char = self.cur()
        if char == EOF:
            raise _fail()
        self.advance()
        second = self.cur()
        if char == "C":
            if second == "T":
                self.advance()
                self.cdtor_pending = True
                return _CTOR, False
            if second == "V":
                self.advance()
                self.conversion = True
                return "operator", True
            raise _fail()
        if char == "D":
            if second == "T":
                self.advance()
                self.cdtor_pending = True
                return _DTOR, False
            if second == "L":
                self.advance()
                return "operator delete", False
            if second == "A":
                self.advance()
                return "operator delete []", False
            raise _fail()
        if char == "N":
            if second == "W":
                self.advance()
                return "operator new", False
            if second == "A":
                self.advance()
                return "operator new []", False
            raise _fail()
        table = {"A": _ASSIGNMENT, "R": _RELATIONAL, "O": _OPERATORS}.get(char)
        if table is not None:
            index = ord(second) - 65 if second != EOF else -1
            if not 0 <= index < len(table):
                raise _fail()
            self.advance()
            return "operator " + table[index], False
        if char == "T":
            if second != "E":
                raise _fail()
            self.advance()
            while True:
                found = self.cur()
                if found == EOF:
                    raise _fail()
                self.advance()
                if found == "$":
                    return "__anonymous_enum", True
        if char == "W":
            return self.watcom_object(), False
        raise _fail()

    def sym_name(self) -> Tuple[str, bool]:
        if self.cur() == "$":
            self.advance()
            return self.op_name()
        return self.name(), True

    def embedded(self) -> str:
        """An embedded ``?<mangled name>`` (scope or template argument)."""
        inner = _Parser(self.r, self.shared)
        _, full = inner.mangled_name()
        return full.rstrip(" ")

    def template_args(self, right: bool) -> str:
        budget = self.shared.budget
        budget.enter()
        try:
            args: List[str] = []
            while True:
                char = self.cur()
                if char == "0":
                    self.advance()
                    value = self.base32()
                    sign = self.cur()
                    if sign == "Z":
                        args.append(str(value))
                    elif sign == "Y":
                        args.append(str(-value))
                    else:
                        raise _fail()
                    self.advance()
                elif char == "1":
                    self.advance()
                    args.append(self.type_encoding("", Chain(), right)[0])
                elif char == "?":
                    self.advance()
                    args.append(self.embedded())
                else:
                    break
                budget.tick()
            return budget.check("<" + _join_list(args, ",") + ">")
        finally:
            budget.leave()

    def scoped_name(self, right: bool) -> Tuple[str, bool]:
        """``(qualified name, ends with a space)`` of the next scoped name."""
        budget = self.shared.budget
        budget.enter()
        try:
            base, trailing = self.sym_name()
            scopes: List[str] = []
            last_is_name = True
            while self.cur() == ":":
                budget.tick()
                self.advance()
                if self.cur() == ":":
                    self.advance()
                    if not last_is_name:
                        raise _fail("template arguments after an embedded name")
                    args = self.template_args(right)
                    if scopes:
                        scopes[-1] += args
                    else:
                        base += args
                elif self.cur() == "?":
                    self.advance()
                    scopes.append(self.embedded())
                    last_is_name = False
                else:
                    scope, _ = self.sym_name()
                    scopes.append(scope)
                    last_is_name = True
            cdtor = base.startswith(_CTOR) or base.startswith(_DTOR)
            if cdtor:
                if self.cdtor_name is None:
                    raise _fail("constructor or destructor without a class")
                tail = base[len(_CTOR) :]
                base = ("~" if base.startswith(_DTOR) else "") + self.cdtor_name + tail
            parts = list(reversed(scopes))
            self.last_scopes = list(parts)
            self.last_base = base
            self.last_cdtor = cdtor
            parts.append(base)
            return budget.check("::".join(parts)), trailing
        finally:
            budget.leave()

    # -- types -----------------------------------------------------------------------

    def based(self, right: bool) -> str:
        self.unsupported = True  # __based pointers have no Binary Ninja equivalent
        char = self.cur()
        if char == "S":
            self.advance()
            return "__based(__self) "
        if char == "V":
            self.advance()
            return "__based(void) "
        if char == "L":
            self.advance()
            length = self.zz_len()
            text = self.r.take(length)
            return f'__based("{text}") '
        if char in ("A", "F"):
            self.advance()
            if self.cur() != "$":
                raise _fail()
            self.advance()
            name, _ = self.scoped_name(right)
            return f"__based({name}) "
        raise _fail()

    def type_encoding(self, decl: str, chain: Chain, right: bool, top: bool = False) -> Tuple[str, Type]:
        budget = self.shared.budget
        budget.enter()
        try:
            unsigned = False
            while self.cur() in _MODIFIERS:
                char = self.cur()
                self.advance()
                if char == "U":
                    unsigned = True
                    if self.cur() == "A":
                        continue  # plain char is unsigned by default
                if char == "J":
                    decl = self.based(right) + decl
                else:
                    decl = _MODIFIERS[char] + decl
                    if char in _QUALIFIERS:
                        chain = chain.qualify(_QUALIFIERS[char])
                    elif char in _SEGMENTED and not top:
                        self.unsupported = True  # far/huge data has no flat equivalent
                budget.check(decl)
            if top:
                self.is_function = self.cur() in ("(", ".")
            text, type_ = self.unmodified(decl, chain, right, unsigned, top)
            return budget.check(text), type_
        finally:
            budget.leave()

    def unmodified(self, decl: str, chain: Chain, right: bool, unsigned: bool, top: bool) -> Tuple[str, Type]:
        char = self.cur()
        if char == "$":
            self.advance()
            name, trailing = self.scoped_name(right)
            if self.cur() != "$":
                raise _fail()
            self.advance()
            return name + (" " if trailing else "") + decl, chain.finish(Named(name))
        if char == "(":
            self.advance()
            return self.function(decl, chain, right, top)
        if char == ".":
            self.advance()
            return self.this_function(decl, chain, right, top)
        if char == "[":
            return self.array(decl, chain, right)
        if char in _POINTERS:
            self.advance()
            token = _POINTERS[char]
            owner = ""
            if char == "M" and self.cur() == "$":
                self.advance()
                owner, _ = self.scoped_name(right)
                if self.cur() != "$":
                    raise _fail()
                self.advance()
                token = owner + token
            if char == "M":
                chain = chain.member_pointer(owner)
            else:
                chain = chain.pointer("&" if char == "R" else "*")
            return self.type_encoding(token + decl, chain, True)
        token = _BASIC.get(char)
        if token is None:
            raise _fail()
        previous = self.prev()
        self.advance()
        if char == "_":
            # No return type (constructors, destructors, conversion operators).
            return token + decl, chain.finish(Named("void"))
        if char == "C":
            base = "unsigned char" if unsigned else "signed char"
        else:
            base = _TYPE_NAMES[char]
        if unsigned and base in _SIGNED_INTEGERS:
            base = "unsigned " + base
        type_ = chain.finish(Named(base))
        if char == "C" and previous != "U":
            return "char signed " + decl, type_
        return token + decl, type_

    def function(self, decl: str, chain: Chain, right: bool, top: bool) -> Tuple[str, Type]:
        conversion = self.conversion
        self.conversion = False
        lead = decl + " " if conversion else _zap(decl)
        if right:
            lead = "(" + lead + ")"
        args: List[str] = []
        types: List[Type] = []
        while self.cur() != ")":
            if self.cur() == EOF:
                raise _fail()
            text, type_ = self.type_encoding("", Chain(), False)
            args.append(text)
            types.append(type_)
            self.shared.budget.tick()
        self.advance()
        params = "( " + _join_list(args, ", ") + ")" if args else "()"
        if top:
            self.parameters_text = params
            self.parameter_types = tuple(types)
        chain = chain.function(tuple(types))
        if conversion:
            # The target type is written between "operator" and the parameters.
            pieces, type_ = self.type_encoding(_SLOT, chain, False)
            if self.conversion_type is None:
                self.conversion_type = pieces.replace(_SLOT, "").strip(" ")
            return lead + pieces.replace(_SLOT, params), type_
        return self.type_encoding(lead + params, chain, False)

    def this_function(self, decl: str, chain: Chain, right: bool, top: bool) -> Tuple[str, Type]:
        quals = ""
        cv = ""
        while self.cur() in _MODIFIERS:
            char = self.cur()
            if char == "J":
                raise _fail("based this-qualifiers are not supported")
            quals += _MODIFIERS[char]
            if char in _QUALIFIERS:
                cv = join_cv(cv, _QUALIFIERS[char])
            self.advance()
        if self.cur() != "(":
            raise _fail()
        self.advance()
        text, type_ = self.function(decl, chain, right, top)
        if top:
            self.this_qualified = True
            self.this_cv = cv
        if quals:
            text += " " + _zap(quals)
            if top:
                self.parameters_text += " " + _zap(quals)
        return text, type_

    def array(self, decl: str, chain: Chain, right: bool) -> Tuple[str, Type]:
        lead = _zap(decl)
        if right:
            lead = "(" + lead + ")"
        dims = ""
        while self.cur() == "[":
            self.advance()
            digits = self.r.read_digits()
            if self.cur() != "]":
                raise _fail()
            self.advance()
            size = int(digits) if digits else 0
            dims += f"[{size}]" if size else "[]"
            chain = chain.array(str(size) if size else "")
            self.shared.budget.tick()
        return self.type_encoding(lead + dims, chain, False)

    # -- top level ------------------------------------------------------------------

    def mangled_name(self) -> Tuple[str, str]:
        budget = self.shared.budget
        budget.enter()
        try:
            name, _ = self.scoped_name(False)
            self.top_scopes = list(self.last_scopes)
            self.top_base = self.last_base
            self.top_cdtor = self.last_cdtor
            full, type_ = self.type_encoding(name, Chain(), False, top=True)
            self.top_type = type_
            if self.conversion_type:
                name = f"{name} {self.conversion_type}"
            return name, full
        finally:
            budget.leave()


def _strip_prefix(text: str) -> int:
    """Offset of the mangled part, after optional ``.PREFIX_DATA.``/``__imp_`` and ``W?``/``T?hhhh``."""
    offset = 0
    if text.startswith(".PREFIX_DATA."):
        offset = 13
    elif text.startswith("__imp_") or text.startswith("__IMP_"):
        offset = 6
    rest = len(text) - offset
    if rest <= 2:
        raise ParseError("not a Watcom name")
    if text.startswith("W?", offset):
        return offset + 2
    if text.startswith("T?", offset) and rest - 2 > 4:
        return offset + 6
    raise ParseError("not a Watcom name: no W? prefix")


_Parsed = Tuple[str, str, bool, str, Optional[Signature]]


def _signature(parser: _Parser) -> Optional[Signature]:
    """The types the name describes, or ``None`` if they have no flat-memory equivalent."""
    if parser.unsupported or parser.top_type is None:
        return None
    if not parser.is_function:
        return Signature(variable=parser.top_type)
    type_ = parser.top_type
    if not isinstance(type_, Function):  # pragma: no cover - the top-level type of a function is a function
        return None
    parameters = parser.parameter_types
    if len(parameters) == 1 and parameters[0] == Named("void"):
        parameters = ()
    scopes = parser.top_scopes
    member: Optional[bool]
    if parser.top_cdtor or parser.this_qualified or (scopes and parser.conversion_type is not None):
        member = True
    elif not scopes or parser.top_base in _STATIC_OPERATORS:
        member = False
    else:
        member = None  # a class member function may be static
    return Signature(
        parameters=parameters,
        result=type_.result,
        convention=CC_WATCALL,
        member=member,
        owner="::".join(scopes) if member and scopes else None,
        this_cv=parser.this_cv,
        hidden_arguments=parser.top_cdtor,  # constructors and destructors take hidden flags
    )


def _parse(text: str, start: int, zz_digits: int, budget: Budget) -> Tuple[Optional[_Parsed], bool]:
    """``((name, full, is_function, parameters, signature) or None, used a $W length)``."""
    shared = _Shared(budget, zz_digits)
    reader = ByteReader(text, start)
    parser = _Parser(reader, shared)
    try:
        name, full = parser.mangled_name()
        if not reader.eof():
            raise _fail("unexpected characters after the type")
    except _Fail:
        return None, shared.used_zz
    parameters = parser.parameters_text if parser.is_function else ""
    return (name, full.rstrip(" "), parser.is_function, parameters, _signature(parser)), shared.used_zz


def is_watcom_candidate(name: str) -> bool:
    """Cheap pre-check: could ``name`` be a Watcom name at all?"""
    try:
        _strip_prefix(name)
    except ParseError:
        return False
    return True


def parse_watcom(name: object) -> Demangled:
    """Demangle a Watcom name or raise :class:`~.errors.ParseError`."""
    text = check_symbol(name)
    start = _strip_prefix(text)
    budget = Budget()
    try:
        result, used_zz = _parse(text, start, 2, budget)
        if result is None and used_zz:
            result, _ = _parse(text, start, 3, budget)
    except (RecursionError, MemoryError):
        raise LimitExceeded("name is too complex to demangle") from None
    if result is None:
        raise ParseError("not a valid Watcom name")
    short, full, is_function, parameters, signature = result
    kind = KIND_FUNCTION if is_function else KIND_DATA
    return Demangled(WATCOM, text, full, short, kind, parameters=parameters, signature=signature)


def demangle_watcom(name: str) -> Optional[str]:
    """Return the demangled Watcom name, or ``None`` if ``name`` is not one."""
    try:
        return parse_watcom(name).full
    except ParseError:
        return None

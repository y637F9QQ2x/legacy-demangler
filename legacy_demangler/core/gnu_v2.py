"""GNU g++ 2.x ("GNU v2") demangler.

The pre-3.0 g++ scheme derives from cfront::

    <name>__F<parameters>                  free function
    <name>__<class><parameters>            member function (C<class> if const)
    __<class><parameters>                  constructor
    _$_<class> / _._<class>                destructor
    _<class>$<member>                      static data member
    _vt$<class> / __vt_<class>             virtual table
    __ti<type> / __tf<type>                type_info node / function
    __thunk_<delta>_<name>                 virtual function thunk
    _GLOBAL_$I$<name> / _GLOBAL_$D$<name>  global constructors / destructors

with ``Q<n>`` qualified names, ``t<len><name><count>Z<type>...`` templates,
``H`` template functions and ``T<n>``/``N<count><n>`` back-references to
earlier argument types.  Type codes: ``v c s i l x f d r b w`` (void, char,
short, int, long, long long, float, double, long double, bool, wchar_t),
``U``/``S`` (unsigned/signed), ``C``/``V`` (const/volatile), ``P``/``R``
(pointer/reference), ``A<n>_`` (array), ``F<args>_<ret>`` (function),
``M<class>[C]F<args>_<ret>`` (pointer to member function), ``PO<class>_``
(pointer to data member), ``e`` (``...``).  Names compiled with ``-fsquangle`` (egcs, gcc 2.9x)
also use ``K<n>`` (an earlier qualified name), ``B<n>`` (an earlier type) and
``n<count>`` (repeat the previous argument), and template template
parameters are written ``z``.

This is an independent implementation.  Its output format follows the
``cplus-dem`` demangler of GNU libiberty (GNU style, as shipped up to GCC 8),
e.g. ``ivTSolver::AddAlignment(unsigned int, ivInteractor *, ivTGlue *)``
and ``String::_gsub(Regex const &, char const *, int)``.  ``PO<class>_`` is
decoded as a pointer to data member (g++ 2.x); any other ``O`` as an rvalue
reference, as late libiberty versions do.

Unlike the reference, forms that g++ never writes are rejected, because they
are other schemes' names that would otherwise demangle to garbage: an ``F``
right after a member function's class (cfront/CodeWarrior style
``foo__3BarFi``), argument lists without a class or ``F`` (``tmp__l``),
CodeWarrior special names (``__ct``, ``__dt``, ``__vt``, ``__RTTI``),
``__vt__`` with a stray ``_``, and any ``@``.
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .declarator import Chain, Named, Type
from .errors import LimitExceeded, ParseError
from .model import GNU_V2, KIND_DATA, KIND_FUNCTION, KIND_SPECIAL, Demangled, Signature
from .reader import EOF, Budget, ByteReader, check_symbol

__all__ = ["demangle_gnu_v2", "is_gnu_v2_candidate", "parse_gnu_v2"]

_MARKERS = "$."
_INT_MAX = 0x7FFFFFFF
_MAX_TYPES = 4096
_MAX_TEMPLATE_ARGS = 1024
_MAX_QUALIFIERS = 1024
_MAX_SQUANGLED = 4096
#: Function names that only other schemes (CodeWarrior) write.
_FOREIGN_NAMES = frozenset({"__ct", "__dt", "__vt", "__RTTI"})
_PREFIXED_GLOBAL = re.compile(r"__+GLOBAL_[.$_]")
_STATIC_OPERATORS = ("operator new", "operator delete", "operator new []", "operator delete []")

# Type kinds (decide how a template value argument is written).
_TK_NONE = 0
_TK_POINTER = 1
_TK_REFERENCE = 2
_TK_RVALUE = 3
_TK_INTEGRAL = 4
_TK_BOOL = 5
_TK_CHAR = 6
_TK_REAL = 7

_QUAL_CONST = 1
_QUAL_VOLATILE = 2
_QUAL_RESTRICT = 4
_QUAL_CODES = {"C": _QUAL_CONST, "V": _QUAL_VOLATILE, "u": _QUAL_RESTRICT}
_QUAL_NAMES = {_QUAL_CONST: "const", _QUAL_VOLATILE: "volatile", _QUAL_RESTRICT: "__restrict"}

_FUNDAMENTAL = {
    "v": ("void", _TK_INTEGRAL),
    "x": ("long long", _TK_INTEGRAL),
    "l": ("long", _TK_INTEGRAL),
    "i": ("int", _TK_INTEGRAL),
    "s": ("short", _TK_INTEGRAL),
    "b": ("bool", _TK_BOOL),
    "c": ("char", _TK_CHAR),
    "w": ("wchar_t", _TK_CHAR),
    "r": ("long double", _TK_REAL),
    "d": ("double", _TK_REAL),
    "f": ("float", _TK_REAL),
}

# Operator codes in the order the reference table lists them (lookups take the
# first match, which matters for expression operands).
_OPERATORS = (
    ("nw", " new"),
    ("dl", " delete"),
    ("new", " new"),
    ("delete", " delete"),
    ("vn", " new []"),
    ("vd", " delete []"),
    ("as", "="),
    ("ne", "!="),
    ("eq", "=="),
    ("ge", ">="),
    ("gt", ">"),
    ("le", "<="),
    ("lt", "<"),
    ("plus", "+"),
    ("pl", "+"),
    ("apl", "+="),
    ("minus", "-"),
    ("mi", "-"),
    ("ami", "-="),
    ("mult", "*"),
    ("ml", "*"),
    ("amu", "*="),
    ("aml", "*="),
    ("convert", "+"),
    ("negate", "-"),
    ("trunc_mod", "%"),
    ("md", "%"),
    ("amd", "%="),
    ("trunc_div", "/"),
    ("dv", "/"),
    ("adv", "/="),
    ("truth_andif", "&&"),
    ("aa", "&&"),
    ("truth_orif", "||"),
    ("oo", "||"),
    ("truth_not", "!"),
    ("nt", "!"),
    ("postincrement", "++"),
    ("pp", "++"),
    ("postdecrement", "--"),
    ("mm", "--"),
    ("bit_ior", "|"),
    ("or", "|"),
    ("aor", "|="),
    ("bit_xor", "^"),
    ("er", "^"),
    ("aer", "^="),
    ("bit_and", "&"),
    ("ad", "&"),
    ("aad", "&="),
    ("bit_not", "~"),
    ("co", "~"),
    ("call", "()"),
    ("cl", "()"),
    ("alshift", "<<"),
    ("ls", "<<"),
    ("als", "<<="),
    ("arshift", ">>"),
    ("rs", ">>"),
    ("ars", ">>="),
    ("component", "->"),
    ("pt", "->"),
    ("rf", "->"),
    ("indirect", "*"),
    ("method_call", "->()"),
    ("addr", "&"),
    ("array", "[]"),
    ("vc", "[]"),
    ("compound", ", "),
    ("cm", ", "),
    ("cond", "?:"),
    ("cn", "?:"),
    ("max", ">?"),
    ("mx", ">?"),
    ("min", "<?"),
    ("mn", "<?"),
    ("nop", ""),
    ("rm", "->*"),
    ("sz", "sizeof "),
)


class _Fail(ParseError):
    """Internal: the current interpretation of the input does not work."""


def _fail(message: str = "not a valid GNU v2 name") -> _Fail:
    return _Fail(message)


def _is_garbage_identifier(name: str) -> bool:
    """True for function names no compiler writes.

    Names made only of underscores, names starting with three underscores and
    ``__GLOBAL_`` names are an underscore-prefixed special or operator name
    (``___thunk_4_foo``, ``___vt``, ``__GLOBAL_$I$foo``) read without removing
    the prefix, not identifiers.
    """
    return not name.strip("_") or name.startswith("___") or _PREFIXED_GLOBAL.match(name) is not None


def _is_digit(char: str) -> bool:
    return "0" <= char <= "9"


def _qualifier_string(quals: int) -> str:
    return " ".join(_QUAL_NAMES[bit] for bit in (_QUAL_CONST, _QUAL_VOLATILE, _QUAL_RESTRICT) if quals & bit)


def _char_literal(value: int) -> str:
    value &= 0xFF
    if 0x20 <= value < 0x7F:
        return chr(value)
    return f"\\x{value:02x}"


def _find_marker(text: str, start: int, end: int) -> int:
    best = -1
    for marker in _MARKERS:
        index = text.find(marker, start, end)
        if index != -1 and (best == -1 or index < best):
            best = index
    return best


class _State:
    """Mutable demangling state (snapshot/restore support for backtracking)."""

    __slots__ = (
        "btypevec",
        "cdtor",
        "constructor",
        "destructor",
        "dllimported",
        "forgetting",
        "ktypevec",
        "last_qualified",
        "name",
        "nrepeats",
        "owner",
        "params",
        "previous",
        "proc",
        "result",
        "static_type",
        "tmpl_args",
        "type_quals",
        "typevec",
    )

    def __init__(self) -> None:
        self.typevec: List[str] = []
        self.ktypevec: List[str] = []
        self.btypevec: List[Optional[str]] = []
        self.forgetting = 0
        self.constructor = 0
        self.destructor = 0
        self.static_type = False
        self.type_quals = 0
        self.tmpl_args: Optional[List[Optional[str]]] = None
        self.proc: List[int] = []
        self.dllimported = False
        self.name: Optional[str] = None
        self.nrepeats = 0
        self.previous: Optional[Tuple[str, Type]] = None
        self.last_qualified = ""
        self.owner: Optional[str] = None
        self.params: Optional[Tuple[str, Tuple[Type, ...]]] = None
        self.result: Optional[Type] = None
        self.cdtor = False

    def copy(self) -> "_State":
        other = _State()
        other.typevec = list(self.typevec)
        other.ktypevec = list(self.ktypevec)
        other.btypevec = list(self.btypevec)
        other.forgetting = self.forgetting
        other.constructor = self.constructor
        other.destructor = self.destructor
        other.static_type = self.static_type
        other.type_quals = self.type_quals
        other.tmpl_args = None if self.tmpl_args is None else list(self.tmpl_args)
        other.proc = list(self.proc)
        other.dllimported = self.dllimported
        other.name = self.name
        other.nrepeats = self.nrepeats
        other.previous = self.previous
        other.last_qualified = self.last_qualified
        other.owner = self.owner
        other.params = self.params
        other.result = self.result
        other.cdtor = self.cdtor
        return other


class _Demangler:
    __slots__ = ("budget", "kind", "s")

    def __init__(self, budget: Budget) -> None:
        self.budget = budget
        self.s = _State()
        self.kind = KIND_FUNCTION

    # -- numbers --------------------------------------------------------------------

    def consume_count(self, r: ByteReader) -> int:
        """All leading digits as a number; -1 if there are none or on overflow."""
        if not _is_digit(r.peek()):
            return -1
        value = 0
        overflow = False
        while _is_digit(r.peek()):
            if not overflow:
                value = value * 10 + (ord(r.peek()) - 48)
                if value > _INT_MAX:
                    overflow = True
            r.pos += 1
            self.budget.tick()
        return -1 if overflow else value

    def count_with_underscores(self, r: ByteReader) -> int:
        """``_<digits>_`` or a single digit; -1 on failure."""
        if r.peek() == "_":
            r.pos += 1
            if not _is_digit(r.peek()):
                return -1
            value = self.consume_count(r)
            if r.peek() != "_":
                return -1
            r.pos += 1
            return value
        char = r.peek()
        if not _is_digit(char):
            return -1
        r.pos += 1
        return ord(char) - 48

    def get_count(self, r: ByteReader) -> Optional[int]:
        """One digit, or several digits when an underscore follows them."""
        char = r.peek()
        if not _is_digit(char):
            return None
        r.pos += 1
        count = ord(char) - 48
        if _is_digit(r.peek()):
            scan = r.pos
            value = count
            digits = 1
            while scan < r.end and _is_digit(r.text[scan]):
                value = value * 10 + (ord(r.text[scan]) - 48)
                scan += 1
                digits += 1
                if digits > 18:
                    raise LimitExceeded("number is too long", scan)
            if scan < r.end and r.text[scan] == "_":
                r.pos = scan + 1
                count = value
        return count

    # -- remembered types -----------------------------------------------------------

    def remember(self, text: str) -> None:
        if self.s.forgetting:
            return
        if len(self.s.typevec) >= _MAX_TYPES:
            raise LimitExceeded("too many remembered types")
        self.s.typevec.append(text)

    def remember_k(self, text: str) -> None:
        """Squangling: remember a qualified name for ``K<n>``."""
        if len(self.s.ktypevec) >= _MAX_SQUANGLED:
            raise LimitExceeded("too many remembered names")
        self.s.ktypevec.append(text)

    def register_b(self) -> int:
        """Squangling: reserve the next ``B<n>`` slot (filled by :meth:`remember_b`)."""
        if len(self.s.btypevec) >= _MAX_SQUANGLED:
            raise LimitExceeded("too many remembered types")
        self.s.btypevec.append(None)
        return len(self.s.btypevec) - 1

    def remember_b(self, index: int, text: str) -> None:
        self.s.btypevec[index] = text

    def k_reference(self, r: ByteReader) -> str:
        """``K<n>``: a qualified name remembered earlier."""
        r.pos += 1
        index = self.count_with_underscores(r)
        if index < 0 or index >= len(self.s.ktypevec):
            raise _fail()
        return self.s.ktypevec[index]

    def b_reference(self, r: ByteReader) -> str:
        """``B<n>``: a type remembered earlier."""
        r.pos += 1
        index = self.get_count(r)
        if index is None or index >= len(self.s.btypevec):
            raise _fail()
        text = self.s.btypevec[index]
        if text is None:
            raise _fail("reference to a type that is still being read")
        return text

    # -- names ------------------------------------------------------------------------

    def class_name(self, r: ByteReader) -> str:
        length = self.consume_count(r)
        if length < 0 or r.remaining() < length:
            raise _fail()
        text = r.take(length)
        if "@" in text:
            raise _fail("'@' in a class name")
        if (
            length > 10
            and text.startswith("_GLOBAL_")
            and text[9] == "N"
            and text[8] == text[10]
            and text[8] in _MARKERS
        ):
            return "{anonymous}"
        return text

    def demangle_class(self, r: ByteReader, decl: str) -> str:
        bindex = self.register_b()
        name = self.class_name(r)
        s = self.s
        s.owner = name
        if (s.constructor & 1) or (s.destructor & 1):
            decl = name + decl
            if s.destructor & 1:
                decl = "~" + decl
                s.destructor -= 1
            else:
                s.constructor -= 1
        self.remember_k(name)
        self.remember_b(bindex, name)
        return self.budget.check(name + "::" + decl)

    def qualified(self, r: ByteReader, result: str, isfuncname: bool, append: bool) -> str:
        self.budget.enter()
        try:
            s = self.s
            isfuncname = isfuncname and bool((s.constructor & 1) or (s.destructor & 1))
            bindex = self.register_b()
            temp = ""
            last = ""
            count = 0
            if r.peek() == "K":
                temp = self.k_reference(r)
            elif r.peek() != "Q":
                raise _fail()
            else:
                second = r.peek(1)
                if second == "_":
                    r.pos += 1
                    count = self.count_with_underscores(r)
                    if count < 0:
                        raise _fail()
                elif "1" <= second <= "9":
                    count = ord(second) - 48
                    if r.peek(2) == "_":
                        r.pos += 1
                    r.pos += 2
                else:
                    raise _fail()
            if count > _MAX_QUALIFIERS:
                raise LimitExceeded("too many qualifiers")
            while count > 0:
                count -= 1
                self.budget.tick()
                remember = True
                last = ""
                if r.peek() == "_":
                    r.pos += 1
                char = r.peek()
                if char == "t":
                    name, last = self.template(r, is_type=True)
                    temp += name
                elif char == "K":
                    temp += self.k_reference(r)
                    remember = False
                else:
                    last, _, _ = self.do_type(r)
                    temp += last
                if remember:
                    self.remember_k(temp)
                if count > 0:
                    temp += "::"
                self.budget.check(temp)
            self.remember_b(bindex, temp)
            s.last_qualified = temp
            if isfuncname:
                temp += "::"
                if s.destructor & 1:
                    temp += "~"
                temp += last
            if append:
                return self.budget.check(result + temp)
            if result:
                temp += "::"
            return self.budget.check(temp + result)
        finally:
            self.budget.leave()

    # -- templates --------------------------------------------------------------------

    def template(self, r: ByteReader, is_type: bool, remember: bool = False) -> Tuple[str, str]:
        """``t<len><name><count><args>`` (``is_type``) or ``H<count><args>_``."""
        self.budget.enter()
        try:
            r.pos += 1  # 't' or 'H'
            name = ""
            raw = ""
            if is_type:
                if r.peek() == "z":
                    # A template template parameter used as the template name.
                    r.pos += 1
                    if r.eof():
                        raise _fail()
                    r.pos += 1
                    index = self.count_with_underscores(r)
                    values = self.s.tmpl_args
                    if index < 0 or (values is not None and index >= len(values)):
                        raise _fail()
                    if self.count_with_underscores(r) < 0:
                        raise _fail()
                    raw = (values[index] or "") if values is not None else f"T{index}"
                    name = raw
                else:
                    length = self.consume_count(r)
                    if length <= 0 or r.remaining() < length:
                        raise _fail()
                    raw = r.take(length)
                    name = raw
            name += "<"
            count = self.get_count(r)
            if count is None or count == 0:
                raise _fail()
            if count > _MAX_TEMPLATE_ARGS:
                raise LimitExceeded("too many template arguments")
            values: Optional[List[Optional[str]]] = None
            if not is_type:
                values = [None] * count
                self.s.tmpl_args = values
            for index in range(count):
                self.budget.tick()
                if index:
                    name += ", "
                char = r.peek()
                if char == "Z":
                    r.pos += 1
                    text, _, _ = self.do_type(r)
                    saved = text
                elif char == "z":
                    r.pos += 1
                    text = self.template_template_parm(r)
                    saved = None
                    length = self.consume_count(r)
                    if length > 0 and r.remaining() >= length:
                        saved = r.take(length)
                        text += " " + saved
                else:
                    _, kind, _ = self.do_type(r)
                    text = self.template_value(r, kind)
                    saved = text
                if values is not None:
                    values[index] = saved
                name = self.budget.check(name + text)
            if name.endswith(">"):
                name += " "
            name += ">"
            if is_type and remember:
                self.remember_b(self.register_b(), name)
            return name, raw
        finally:
            self.budget.leave()

    def template_template_parm(self, r: ByteReader) -> str:
        """``z``: the parameter list of a template template parameter."""
        self.budget.enter()
        try:
            out = "template <"
            count = self.get_count(r)
            if count is not None:
                if count > _MAX_TEMPLATE_ARGS:
                    raise LimitExceeded("too many template arguments")
                for index in range(count):
                    self.budget.tick()
                    if index:
                        out += ", "
                    char = r.peek()
                    if char == "Z":
                        r.pos += 1
                        out += "class"
                    elif char == "z":
                        r.pos += 1
                        out += self.template_template_parm(r)
                    else:
                        text, _, _ = self.do_type(r)
                        out += text
                    self.budget.check(out)
            if out.endswith(">"):
                out += " "
            return out + "> class"
        finally:
            self.budget.leave()

    def template_value(self, r: ByteReader, kind: int) -> str:
        self.budget.enter()
        try:
            if r.peek() == "Y":
                r.pos += 1
                index = self.count_with_underscores(r)
                values = self.s.tmpl_args
                if index < 0 or (values is not None and index >= len(values)):
                    raise _fail()
                if self.count_with_underscores(r) < 0:
                    raise _fail()
                if values is not None:
                    return values[index] or ""
                return f"T{index}"
            if kind == _TK_INTEGRAL:
                return self.integral_value(r)
            if kind == _TK_CHAR:
                out = ""
                if r.peek() == "m":
                    out = "-"
                    r.pos += 1
                value = self.consume_count(r)
                if value <= 0:
                    raise _fail()
                return f"{out}'{_char_literal(value)}'"
            if kind == _TK_BOOL:
                value = self.consume_count(r)
                if value == 0:
                    return "false"
                if value == 1:
                    return "true"
                raise _fail()
            if kind == _TK_REAL:
                return self.real_value(r)
            # Pointer, reference or rvalue reference to a named entity.
            if r.peek() == "Q":
                return self.qualified(r, "", isfuncname=False, append=True)
            length = self.consume_count(r)
            if length < 0 or length > r.remaining():
                raise _fail()
            if length == 0:
                return "0"
            entity = r.take(length)
            inner = _demangle_nested(entity, self.budget)
            prefix = "&" if kind == _TK_POINTER else ""
            return self.budget.check(prefix + (entity if inner is None else inner))
        finally:
            self.budget.leave()

    def integral_value(self, r: ByteReader) -> str:
        char = r.peek()
        if char == "E":
            return self.expression(r, _TK_INTEGRAL)
        if char in ("Q", "K"):
            return self.qualified(r, "", isfuncname=False, append=True)
        out = ""
        multidigit = False
        leave_underscore = False
        if char == "_":
            if r.peek(1) == "m":
                multidigit = True
                out = "-"
                r.pos += 2
            else:
                leave_underscore = True
        else:
            if char == "m":
                out = "-"
                r.pos += 1
            multidigit = True
            leave_underscore = True
        value = self.consume_count(r) if multidigit else self.count_with_underscores(r)
        if value < 0:
            raise _fail()
        out += str(value)
        if (value > 9 or multidigit) and not leave_underscore and r.peek() == "_":
            r.pos += 1
        return out

    def real_value(self, r: ByteReader) -> str:
        if r.peek() == "E":
            return self.expression(r, _TK_REAL)
        out = ""
        if r.peek() == "m":
            out = "-"
            r.pos += 1
        out += r.read_digits(64)
        if r.peek() == ".":
            r.pos += 1
            out += "." + r.read_digits(64)
        if r.peek() == "e":
            r.pos += 1
            out += "e" + r.read_digits(64)
        return out

    def expression(self, r: ByteReader, kind: int) -> str:
        self.budget.enter()
        try:
            out = "("
            r.pos += 1  # 'E'
            need_operator = False
            while r.peek() not in ("W", EOF):
                self.budget.tick()
                if need_operator:
                    for code, text in _OPERATORS:
                        if r.startswith(code):
                            out += " " + text + " "
                            r.pos += len(code)
                            break
                    else:
                        raise _fail()
                else:
                    need_operator = True
                out = self.budget.check(out + self.template_value(r, kind))
            if r.peek() != "W":
                raise _fail()
            r.pos += 1
            return out + ")"
        finally:
            self.budget.leave()

    # -- types -------------------------------------------------------------------------

    def member_pointer(self, r: ByteReader, decl: str, member: bool) -> Tuple[str, str, Tuple[Type, ...]]:
        """``(declarator, class, parameter types)`` of ``M<class>[C]F<args>_`` or ``O<class>_``."""
        r.pos += 1  # 'M' or 'O'
        decl = decl + ")"
        char = r.peek()
        if char != "Q":
            decl = "::" + decl
        if _is_digit(char):
            length = self.consume_count(r)
            if length < 0 or r.remaining() < length:
                raise _fail()
            owner = r.take(length)
            decl = owner + decl
        elif char in ("X", "Y"):
            owner, _, _ = self.do_type(r)
            decl = owner + decl
        elif char == "t":
            owner, _ = self.template(r, is_type=True, remember=True)
            decl = owner + decl
        elif char == "Q":
            decl = self.qualified(r, decl, isfuncname=False, append=False)
            owner = self.s.last_qualified
        else:
            raise _fail()
        decl = "(" + decl
        quals = 0
        types: Tuple[Type, ...] = ()
        if member:
            code = _QUAL_CODES.get(r.peek())
            if code is not None:
                quals |= code
                r.pos += 1
            if r.peek() != "F":
                raise _fail()
            r.pos += 1
            decl, types = self.args(r, decl, nested=True)
        if r.peek() != "_":
            raise _fail()
        r.pos += 1
        if quals:
            decl += " " + _qualifier_string(quals)
        return decl, owner, types

    def do_type(self, r: ByteReader) -> Tuple[str, int, Type]:
        """``(text, kind of the type, structured type)`` of the next type."""
        budget = self.budget
        budget.enter()
        proc = self.s.proc
        pushed = 0
        try:
            decl = ""
            kind = _TK_NONE
            chain = Chain()
            while True:
                budget.tick()
                char = r.peek()
                if char == "P" or char == "p":
                    r.pos += 1
                    decl = "*" + decl
                    chain = chain.pointer("*")
                    if kind == _TK_NONE:
                        kind = _TK_POINTER
                elif char == "R":
                    r.pos += 1
                    decl = "&" + decl
                    chain = chain.pointer("&")
                    if kind == _TK_NONE:
                        kind = _TK_REFERENCE
                elif char == "O":
                    # g++ 2.x writes a pointer to data member as P O<class>_<type>;
                    # any other O is an rvalue reference (late libiberty extension).
                    start = r.pos
                    member = False
                    if decl.startswith("*"):
                        mark = self.mark()
                        try:
                            decl, owner, _ = self.member_pointer(r, decl, member=False)
                            member = True
                        except _Fail:
                            r.pos = start
                            self.rollback(mark)
                        else:
                            base = chain.pop_pointer()
                            chain = (base or Chain()).member_pointer(owner)
                    if not member:
                        r.pos = start + 1
                        decl = "&&" + decl
                        chain = chain.pointer("&&")
                        if kind == _TK_NONE:
                            kind = _TK_RVALUE
                elif char == "A":
                    r.pos += 1
                    if decl and decl[0] in "*&":
                        decl = "(" + decl + ")"
                    decl += "["
                    size = ""
                    if r.peek() != "_":
                        size = self.template_value(r, _TK_INTEGRAL)
                        decl += size
                    if r.peek() == "_":
                        r.pos += 1
                    decl += "]"
                    chain = chain.array(size)
                elif char == "T":
                    r.pos += 1
                    index = self.get_count(r)
                    if index is None or index >= len(self.s.typevec) or index in proc:
                        raise _fail()
                    proc.append(index)
                    pushed += 1
                    r = ByteReader(self.s.typevec[index])
                elif char == "F":
                    r.pos += 1
                    if decl and decl[0] in "*&":
                        decl = "(" + decl + ")"
                    decl, types = self.args(r, decl, nested=True)
                    chain = chain.function(types)
                    after = r.peek()
                    if after != "_" and after != EOF:
                        raise _fail()
                    if after == "_":
                        r.pos += 1
                elif char == "M":
                    decl, owner, types = self.member_pointer(r, decl, member=True)
                    chain = chain.member_pointer(owner).function(types)
                elif char == "G":
                    r.pos += 1
                elif char in _QUAL_CODES:
                    name = _QUAL_NAMES[_QUAL_CODES[char]]
                    decl = name + " " + decl if decl else name
                    chain = chain.qualify(name)
                    r.pos += 1
                else:
                    break
                budget.check(decl)
            char = r.peek()
            if char in ("Q", "K"):
                result = self.qualified(r, "", isfuncname=False, append=True)
                base: Type = Named(result)
            elif char == "B":
                result = self.b_reference(r)
                base = Named(result)
            elif char in ("X", "Y"):
                r.pos += 1
                index = self.count_with_underscores(r)
                values = self.s.tmpl_args
                if index < 0 or (values is not None and index >= len(values)):
                    raise _fail()
                if self.count_with_underscores(r) < 0:
                    raise _fail()
                if values is not None:
                    result = values[index] or ""
                else:
                    result = f"T{index}"
                base = Named(result)
            else:
                result, fundamental, base = self.fundamental_type(r)
                if kind == _TK_NONE:
                    kind = fundamental
            if decl:
                result = result + " " + decl
            return budget.check(result), (_TK_INTEGRAL if kind == _TK_NONE else kind), chain.finish(base)
        finally:
            if pushed:
                del proc[len(proc) - pushed :]
            budget.leave()

    def fundamental_type(self, r: ByteReader) -> Tuple[str, int, Type]:
        result = ""
        sign = ""
        complex_ = False
        cv = []
        while True:
            char = r.peek()
            if char in _QUAL_CODES:
                name = _QUAL_NAMES[_QUAL_CODES[char]]
                result = name + " " + result if result else name
                cv.append(name)
            elif char == "U":
                result = result + " unsigned" if result else "unsigned"
                sign = "unsigned"
            elif char == "S":
                result = result + " signed" if result else "signed"
                sign = sign or "signed"
            elif char == "J":
                result = result + " __complex" if result else "__complex"
                complex_ = True
            else:
                break
            r.pos += 1
        qualifiers = " ".join(cv)
        char = r.peek()
        if char == EOF or char == "_":
            return result, _TK_INTEGRAL, Named(_basic_name("", sign, complex_), qualifiers)
        known = _FUNDAMENTAL.get(char)
        if known is not None:
            r.pos += 1
            text = (result + " " if result else "") + known[0]
            return text, known[1], Named(_basic_name(known[0], sign, complex_), qualifiers)
        if char == "I":
            r.pos += 1
            if r.peek() == "_":
                r.pos += 1
                start = r.pos
                end = r.find("_")
                if end == -1 or end - start > 36:
                    raise _fail()
                digits = r.text[start:end]
                r.pos = end + 1
            else:
                digits = r.take(min(2, r.remaining()))
            name = f"int{_scan_hex(digits)}_t"
            text = (result + " " if result else "") + name
            return text, _TK_INTEGRAL, Named(_basic_name(name, sign, complex_), qualifiers)
        if _is_digit(char):
            bindex = self.register_b()
            name = self.class_name(r)
            self.remember_b(bindex, name)
            text = (result + " " if result else "") + name
            return text, _TK_INTEGRAL, Named(_basic_name(name, sign, complex_), qualifiers)
        if char == "t":
            name, _ = self.template(r, is_type=True, remember=True)
            return result + name, _TK_INTEGRAL, Named(_basic_name(name, sign, complex_), qualifiers)
        raise _fail()

    # -- argument lists ------------------------------------------------------------

    def do_arg(self, r: ByteReader) -> Tuple[str, Type]:
        s = self.s
        if s.nrepeats > 0:
            s.nrepeats -= 1
            if s.previous is None:
                raise _fail()
            return s.previous
        if r.peek() == "n":
            # Squangling: repeat the previous argument <count> times.
            r.pos += 1
            count = self.consume_count(r)
            if count <= 0:
                raise _fail()
            if count > 9:
                if r.peek() != "_":
                    raise _fail()
                r.pos += 1
            s.nrepeats = count
            return self.do_arg(r)
        start = r.pos
        text, _, type_ = self.do_type(r)
        s.previous = (text, type_)
        self.remember(r.text[start : r.pos])
        return text, type_

    def args(self, r: ByteReader, decl: str, nested: bool = False) -> Tuple[str, Tuple[Type, ...]]:
        budget = self.budget
        budget.enter()
        s = self.s
        saved_previous = s.previous
        saved_repeats = s.nrepeats
        if nested:
            s.forgetting += 1
            s.previous = None
            s.nrepeats = 0
        elif s.name is None:
            s.name = decl
        try:
            out = "("
            if r.eof():
                out += "void"
            need_comma = False
            types: List[Type] = []
            while r.peek() not in ("_", EOF, "e") or self.s.nrepeats > 0:
                budget.tick()
                char = r.peek()
                if (char == "N" or char == "T") and self.s.nrepeats <= 0:
                    r.pos += 1
                    if char == "N":
                        repeat = self.get_count(r)
                        if repeat is None:
                            raise _fail()
                    else:
                        repeat = 1
                    index = self.get_count(r)
                    if index is None or index >= len(self.s.typevec):
                        raise _fail()
                    while True:
                        if self.s.nrepeats <= 0:
                            repeat -= 1
                            if repeat < 0:
                                break
                        budget.tick()
                        if need_comma:
                            out += ", "
                        self.s.proc.append(index)
                        try:
                            text, type_ = self.do_arg(ByteReader(self.s.typevec[index]))
                        finally:
                            self.s.proc.pop()
                        out += text
                        types.append(type_)
                        need_comma = True
                        budget.check(out)
                else:
                    if need_comma:
                        out += ", "
                    text, type_ = self.do_arg(r)
                    out += text
                    types.append(type_)
                    need_comma = True
                    budget.check(out)
            if r.peek() == "e":
                r.pos += 1
                if need_comma:
                    out += ","
                out += "..."
                types.append(Named("..."))
            out += ")"
            if not nested and self.s.params is None:
                self.s.params = (out, tuple(types))
            return budget.check(decl + out), tuple(types)
        finally:
            if nested:
                self.s.forgetting -= 1
                self.s.previous = saved_previous
                self.s.nrepeats = saved_repeats
            budget.leave()

    # -- function name and signature -------------------------------------------------

    def function_name(self, r: ByteReader, decl: str, scan: int) -> str:
        name = decl + r.text[r.pos : scan]
        r.pos = scan + 2
        length = len(name)
        if "@" in name or name in _FOREIGN_NAMES or _is_garbage_identifier(name):
            raise _fail()
        if length >= 3 and name[0] == "o" and name[1] == "p" and name[2] in _MARKERS:
            if length >= 10 and name[3:10] == "assign_":
                code = name[10:]
                for entry, text in _OPERATORS:
                    if entry == code:
                        name = "operator" + text + "="
                        break
            else:
                code = name[3:]
                for entry, text in _OPERATORS:
                    if entry == code:
                        name = "operator" + text
                        break
        elif length >= 5 and name.startswith("type") and name[4] in _MARKERS:
            converted = self._conversion(name[5:])
            if converted is not None:
                name = converted
        elif name.startswith("__op"):
            converted = self._conversion(name[4:])
            if converted is not None:
                name = converted
        elif length >= 4 and name.startswith("__") and name[2].islower() and name[3].islower():
            if length == 4:
                code = name[2:4]
                for entry, text in _OPERATORS:
                    if len(entry) == 2 and entry == code:
                        name = "operator" + text
                        break
            elif name[2] == "a" and length == 5:
                code = name[2:5]
                for entry, text in _OPERATORS:
                    if len(entry) == 3 and entry == code:
                        name = "operator" + text
                        break
        if name == ".":
            raise _fail()
        return name

    def _conversion(self, text: str) -> Optional[str]:
        mark = self.mark()
        try:
            converted, _, _ = self.do_type(ByteReader(text))
        except _Fail:
            self.rollback(mark)
            return None
        return "operator " + converted

    def mark(self) -> Tuple[int, int, int]:
        """Sizes of the remembered-type tables (see :meth:`rollback`)."""
        s = self.s
        return len(s.typevec), len(s.ktypevec), len(s.btypevec)

    def rollback(self, mark: Tuple[int, int, int]) -> None:
        """Forget what a failed attempt remembered."""
        s = self.s
        del s.typevec[mark[0] :]
        del s.ktypevec[mark[1] :]
        del s.btypevec[mark[2] :]

    def iterate(self, r: ByteReader, decl: str, scan: int) -> str:
        text = r.text
        end = r.end
        if scan + 2 >= end:
            raise _fail()
        if text.find("__", scan + 2, end) == -1:
            return self.function_name(r, decl, scan)
        start = r.pos
        saved = self.s.copy()
        while scan + 2 < end:
            self.budget.tick()
            try:
                name = self.function_name(r, decl, scan)
                return self.signature(r, name)
            except _Fail:
                pass
            r.pos = start
            self.s = saved.copy()
            scan += 2
            following = text.find("__", scan, end)
            if following == -1:
                break
            stop = following
            while stop < end and text[stop] == "_":
                stop += 1
            scan = stop - 2
        raise _fail()

    def prefix(self, r: ByteReader, decl: str) -> str:
        text = r.text
        end = r.end
        start = r.pos
        rest = end - start
        if rest > 6 and (text.startswith("_imp__", start) or text.startswith("__imp_", start)):
            r.pos += 6
            self.s.dllimported = True
        elif rest >= 11 and text.startswith("_GLOBAL_", start):
            marker = text[start + 8]
            if marker in _MARKERS and text[start + 10] == marker and text[start + 9] in "DI":
                if text[start + 9] == "D":
                    self.s.destructor = 2
                else:
                    self.s.constructor = 2
                r.pos += 11
                position = r.pos
                saved = self.s.copy()
                try:
                    return self.gnu_special(r)
                except _Fail:
                    r.pos = position
                    self.s = saved
        begin = r.pos
        scan = text.find("__", begin, end)
        failed = False
        if scan == -1:
            failed = True
        else:
            stop = scan
            while stop < end and text[stop] == "_":
                stop += 1
            if stop - scan > 2:
                scan += stop - scan - 2
            after = text[scan + 2] if scan + 2 < end else EOF
            if scan == begin and (_is_digit(after) or after in ("Q", "t", "K", "H")):
                # GNU constructor: __<class>...
                self.s.constructor += 1
                self.s.cdtor = True
                r.pos = scan + 2
                return decl
            if scan == begin and not (_is_digit(after) or after == "t"):
                skip = scan
                while skip < end and text[skip] == "_":
                    skip += 1
                scan = text.find("__", skip, end)
                if scan == -1 or scan + 2 >= end:
                    failed = True
                else:
                    return self.iterate(r, decl, scan)
            elif scan + 2 < end:
                return self.iterate(r, decl, scan)
            else:
                failed = True
        if failed and (self.s.constructor == 2 or self.s.destructor == 2):
            decl += r.rest()
            r.pos = end
            return decl
        raise _fail()

    @staticmethod
    def _function_type_follows(r: ByteReader) -> bool:
        """True if the arguments start with a (qualified) function type, as in ``CFv``."""
        index = r.pos
        while index < r.end and r.text[index] in _QUAL_CODES:
            index += 1
        return index < r.end and r.text[index] == "F"

    def signature(self, r: ByteReader, decl: str) -> str:
        s = self.s
        text = r.text
        func_done = False
        expect_func = False
        expect_return = False
        scoped = False
        old = -1
        while not r.eof():
            self.budget.tick()
            char = r.peek()
            if char == "Q":
                old = r.pos
                decl = self.qualified(r, decl, isfuncname=True, append=False)
                s.owner = s.last_qualified
                self.remember(text[old : r.pos])
                expect_func = True
                old = -1
            elif char == "K":
                decl = self.qualified(r, decl, isfuncname=True, append=False)
                s.owner = s.last_qualified
                expect_func = True
                old = -1
            elif char == "B":
                owner, _, _ = self.do_type(r)
                s.owner = owner
                decl = self.budget.check(owner + "::" + decl)
                expect_func = True
                old = -1
            elif char == "S":
                if old < 0:
                    old = r.pos
                r.pos += 1
                s.static_type = True
            elif char in _QUAL_CODES:
                s.type_quals |= _QUAL_CODES[char]
                if old < 0:
                    old = r.pos
                r.pos += 1
            elif char == "L":
                raise _fail()
            elif _is_digit(char):
                if old < 0:
                    old = r.pos
                decl = self.demangle_class(r, decl)
                self.remember(text[old : r.pos])
                # The reference also accepts a cfront-style "F" after the class
                # (foo__3BarFi); g++ never writes one, CodeWarrior does.
                if r.peek() == "F":
                    raise _fail("function marker after a member function's class")
                expect_func = True
                old = -1
            elif char == "F":
                old = -1
                func_done = True
                scoped = True
                r.pos += 1
                decl, _ = self.args(r, decl)
            elif char == "t":
                if old < 0:
                    old = r.pos
                name, raw = self.template(r, is_type=True, remember=True)
                s.owner = name
                self.remember(text[old : r.pos])
                decl = name + "::" + decl
                if s.destructor & 1:
                    decl += "~" + raw
                    s.destructor -= 1
                if (s.constructor & 1) or (s.destructor & 1):
                    decl += raw
                    s.constructor -= 1
                old = -1
                expect_func = True
            elif char == "_":
                if not expect_return:
                    raise _fail()
                r.pos += 1
                returned, _, s.result = self.do_type(r)
                if returned:
                    returned += " "
                decl = returned + decl
            elif char == "H":
                arguments, _ = self.template(r, is_type=False)
                decl += arguments
                if not s.constructor & 1:
                    expect_return = True
                if r.eof():
                    raise _fail()
                r.pos += 1
                scoped = True
            else:
                if not (scoped or s.owner is not None or s.constructor or s.destructor):
                    # An argument list without a class or "F" (tmp__l): never g++ output.
                    raise _fail("arguments without a class or function marker")
                func_done = True
                decl, _ = self.args(r, decl)
            if expect_func:
                if self._function_type_follows(r):
                    raise _fail("function type after a member function's class")
                func_done = True
                decl, _ = self.args(r, decl)
                expect_func = False
            self.budget.check(decl)
        if not func_done:
            decl, _ = self.args(r, decl)
        if s.static_type:
            decl += " static"
        if s.type_quals:
            decl = (decl + " " if decl else "") + _qualifier_string(s.type_quals)
        return self.budget.check(decl)

    # -- special forms ---------------------------------------------------------------

    def gnu_special(self, r: ByteReader) -> str:
        text = r.text
        start = r.pos
        end = r.end

        def at(offset: int) -> str:
            index = start + offset
            return text[index] if index < end else EOF

        if at(0) == "_" and at(1) in _MARKERS and at(2) == "_":
            if at(3) == EOF:
                raise _fail("destructor without a class name")
            r.pos += 3
            self.s.destructor += 1
            self.s.cdtor = True
            return ""
        if at(0) == "_" and (
            (at(1) == "_" and at(2) == "v" and at(3) == "t" and at(4) == "_")
            or (at(1) == "v" and at(2) == "t" and at(3) in _MARKERS)
        ):
            r.pos += 5 if at(2) == "v" else 4
            if at(2) == "v" and r.peek() == "_":
                raise _fail("stray '_' after __vt_")
            decl = ""
            while not r.eof():
                self.budget.tick()
                char = r.peek()
                if char in ("Q", "K"):
                    decl = self.qualified(r, decl, isfuncname=False, append=True)
                elif char == "t":
                    name, _ = self.template(r, is_type=True, remember=True)
                    decl += name
                elif _is_digit(char):
                    length = self.consume_count(r)
                    if length < 0:
                        raise _fail()
                    if length <= r.remaining():
                        decl += r.take(length)
                else:
                    stop = _find_marker(text, r.pos, end)
                    decl += r.take((end if stop == -1 else stop) - r.pos)
                marker = _find_marker(text, r.pos, end)
                if marker == -1:
                    continue
                if marker != r.pos:
                    raise _fail()
                decl += "::"
                r.pos += 1
                self.budget.check(decl)
            if not decl:
                raise _fail("virtual table without a class name")
            self.kind = KIND_SPECIAL
            return decl + " virtual table"
        if at(0) == "_" and at(1) in "0123456789Qt" and _find_marker(text, start, end) != -1:
            marker = _find_marker(text, start, end)
            r.pos += 1
            char = r.peek()
            decl = ""
            if char == "Q":
                decl = self.qualified(r, "", isfuncname=False, append=True)
            elif char == "t":
                decl, _ = self.template(r, is_type=True, remember=True)
            else:
                length = self.consume_count(r)
                if length < 0 or length > r.remaining():
                    raise _fail()
                pos = r.pos
                if (
                    length > 10
                    and text.startswith("_GLOBAL_", pos)
                    and text[pos + 9] == "N"
                    and text[pos + 8] == text[pos + 10]
                    and text[pos + 8] in _MARKERS
                ):
                    decl = "{anonymous}"
                    r.pos += length
                    marker = _find_marker(text, r.pos, end)
                else:
                    decl = r.take(length)
            if marker != r.pos:
                raise _fail()
            r.pos += 1
            decl += "::" + r.rest()
            r.pos = end
            self.kind = KIND_DATA
            return decl
        if text.startswith("__thunk_", start):
            r.pos += 8
            delta = self.consume_count(r)
            if delta < 0 or r.peek() != "_":
                raise _fail()
            r.pos += 1
            inner = _demangle_nested(r.rest(), self.budget)
            if inner is None:
                raise _fail()
            r.pos = end
            self.kind = KIND_SPECIAL
            return f"virtual function thunk (delta:{-delta}) for {inner}"
        if text.startswith("__t", start) and at(3) in ("i", "f"):
            suffix = " type_info node" if at(3) == "i" else " type_info function"
            r.pos += 4
            char = r.peek()
            if char in ("Q", "K"):
                decl = self.qualified(r, "", isfuncname=False, append=True)
            elif char == "t":
                decl, _ = self.template(r, is_type=True, remember=True)
            else:
                decl, _, _ = self.do_type(r)
            if not r.eof():
                raise _fail()
            self.kind = KIND_SPECIAL
            return decl + suffix
        raise _fail()

    # -- entry point ------------------------------------------------------------------

    def run(self, text: str) -> Tuple[str, str, str, str, Optional[Signature]]:
        """``(full, short name, kind, parameters, signature)``."""
        budget = self.budget
        budget.enter()
        try:
            if "@" in text:
                raise _fail("'@' in a GNU v2 name")
            r = ByteReader(text)
            saved = self.s.copy()
            decl: Optional[str]
            try:
                decl = self.gnu_special(r)
            except _Fail:
                self.s = saved
                self.kind = KIND_FUNCTION
                r.pos = 0
                decl = None
            if decl is None:
                decl = self.prefix(r, "")
            if not r.eof():
                decl = self.signature(r, decl)
            s = self.s
            lead = ""
            if s.constructor == 2:
                lead = "global constructors keyed to "
            elif s.destructor == 2:
                lead = "global destructors keyed to "
            elif s.dllimported:
                lead = "import stub for "
            full = budget.check(lead + decl)
            parameters = ""
            if self.kind == KIND_FUNCTION and s.name is not None:
                name = (lead + s.name).rstrip()
                if s.params is not None:
                    parameters = s.params[0]
                    if s.type_quals:
                        parameters += " " + _qualifier_string(s.type_quals)
            else:
                name = full
            signature = self.signature_of(s.name) if self.kind == KIND_FUNCTION and not lead else None
            if self.kind == KIND_DATA:
                signature = Signature()
            if lead:
                self.kind = KIND_SPECIAL
                if s.constructor == 2 or s.destructor == 2:
                    signature = Signature(result=Named("void"))
            return full, name or full, self.kind, parameters, signature
        finally:
            budget.leave()

    def signature_of(self, name: Optional[str]) -> Optional[Signature]:
        s = self.s
        if s.params is None:
            return None
        parameters = s.params[1]
        if len(parameters) == 1 and parameters[0] == Named("void"):
            parameters = ()
        owner = s.owner
        member: Optional[bool] = False
        if owner is not None and not s.static_type and not (name or "").endswith(_STATIC_OPERATORS):
            member = True
        cv = _qualifier_string(s.type_quals).replace("__restrict", "").strip()
        return Signature(
            parameters=parameters,
            result=s.result,
            member=member,
            owner=owner if member else None,
            this_cv=cv if member else "",
            # g++ 2.x passes an in-charge flag to destructors (and to constructors of
            # classes with virtual bases) that the name does not list.
            hidden_arguments=s.cdtor,
        )


def _basic_name(name: str, sign: str, complex_: bool) -> str:
    """The canonical spelling of a fundamental type (see :data:`~.declarator.FUNDAMENTALS`)."""
    if complex_:
        return f"__complex {name}".strip()
    if sign == "unsigned" and name in ("char", "short", "int", "long", "long long"):
        return f"unsigned {name}"
    if sign == "signed" and name == "char":
        return "signed char"
    if sign == "unsigned" and name.startswith("int") and name.endswith("_t"):
        return "u" + name
    if not name:
        return "unsigned int" if sign == "unsigned" else "int" if sign else ""
    return name


def _scan_hex(digits: str) -> int:
    """``sscanf("%x")`` semantics on a short string: optional sign, hex digits."""
    sign = 1
    index = 0
    if digits[:1] in ("+", "-"):
        sign = -1 if digits[0] == "-" else 1
        index = 1
    value = 0
    while index < len(digits) and digits[index] in "0123456789abcdefABCDEF":
        value = value * 16 + int(digits[index], 16)
        index += 1
    return (sign * value) & 0xFFFFFFFF


def _demangle_nested(text: str, budget: Budget) -> Optional[str]:
    """Demangle an embedded name with fresh state but the caller's budget."""
    if not text:
        return None
    try:
        full, _, _, _, _ = _Demangler(budget).run(text)
    except _Fail:
        return None
    return full


def is_gnu_v2_candidate(name: str) -> bool:
    """Cheap pre-check: could ``name`` be a GNU v2 name at all?

    g++ 2.x encodes template arguments (``t<len><name><count>...``) and
    operators (``__lt``, ``__gt``), so a literal ``<`` or ``>`` never occurs
    in its names; such names (CodeWarrior templates) are rejected.
    """
    if "<" in name or ">" in name:
        return False
    if "__" in name:
        return True
    if len(name) < 3 or name[0] != "_":
        return False
    if name[1] in _MARKERS and name[2] == "_":
        return True
    if name.startswith("_vt") or name.startswith("_GLOBAL_"):
        return True
    return name[1] in "0123456789Qt" and _find_marker(name, 0, len(name)) != -1


def parse_gnu_v2(name: object) -> Demangled:
    """Demangle a GNU v2 name or raise :class:`~.errors.ParseError`."""
    text = check_symbol(name)
    if not is_gnu_v2_candidate(text):
        raise ParseError("not a GNU v2 name")
    try:
        full, short, kind, parameters, signature = _Demangler(Budget()).run(text)
    except _Fail as exc:
        raise ParseError(exc.message) from None
    except (RecursionError, MemoryError):
        raise LimitExceeded("name is too complex to demangle") from None
    return Demangled(GNU_V2, text, full, short, kind, parameters=parameters, signature=signature)


def demangle_gnu_v2(name: str) -> Optional[str]:
    """Return the demangled GNU v2 name, or ``None`` if ``name`` is not one."""
    try:
        return parse_gnu_v2(name).full
    except ParseError:
        return None

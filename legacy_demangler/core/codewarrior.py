"""Metrowerks CodeWarrior C++ demangler.

CodeWarrior (GameCube, Wii, DS, PS2, PalmOS, classic Mac OS) uses a
cfront-style scheme::

    <name>__<class>[C]F<parameters>[_<return type>]

with ``__ct``/``__dt`` constructors and destructors, ``Q<n>`` qualified
names, length-prefixed class names and template arguments written literally
in angle brackets (``24single_ptr<10CModelData>``).

This parser is a Python adaptation of ``cwdemangle`` by Luke Street
(https://github.com/encounter/cwdemangle), which its author dedicated to the
public domain under CC0-1.0; it is used under that dedication, with thanks.
The output follows cwdemangle's format: ``()`` instead of ``(void)``, and
Metrowerks extension types (``1`` ``__int128``, ``2`` ``__vec2x32float__``,
the Gekko paired-single type) only when requested.  Beyond cwdemangle it
also decodes:

* this-adjusting thunks ``@<offset>@<name>`` and virtual-base thunks
  ``@<offset>@<vbase offset>@<name>``;
* ``@unnamed@<file>@`` scopes, written ``(anonymous namespace)``;
* the ``.`` code-entry prefix of XCOFF/PEF symbols (``.foo__3BarFv``);
* static initializers ``__sinit_<file>``.

Names with an ``@`` anywhere else, and the GNU-only ``__thunk_<n>_`` and
``_GLOBAL_`` forms, are rejected.  Unlike cwdemangle it also rejects
malformed lists instead of printing them: a parameter that is only
qualifiers or is missing (``FiP_v``), and template arguments not separated
by ``,`` (``Foo<iii>``).
"""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import List, Optional, Tuple

from .declarator import Chain, Named, Type, join_cv
from .errors import LimitExceeded, ParseError
from .model import CODEWARRIOR, KIND_DATA, KIND_FUNCTION, KIND_SPECIAL, Demangled, Signature
from .reader import MAX_STEPS, Budget, check_symbol

__all__ = ["demangle_codewarrior", "is_codewarrior_candidate", "parse_codewarrior"]

_USIZE_MAX = (1 << 64) - 1

_BASIC = MappingProxyType({
    "i": "int",
    "b": "bool",
    "c": "char",
    "s": "short",
    "l": "long",
    "x": "long long",
    "f": "float",
    "d": "double",
    "w": "wchar_t",
    "v": "void",
    "e": "...",
})
_EXTENSIONS = MappingProxyType({"1": "__int128", "2": "__vec2x32float__"})
_EXTENSION_NUMBERS = MappingProxyType({1: "__int128", 2: "__vec2x32float__"})
_SIGNED_INTEGERS = frozenset({"int", "short", "long", "long long", "__int128"})

_SPECIAL = MappingProxyType({
    "nw": "operator new",
    "nwa": "operator new[]",
    "dl": "operator delete",
    "dla": "operator delete[]",
    "pl": "operator+",
    "mi": "operator-",
    "ml": "operator*",
    "dv": "operator/",
    "md": "operator%",
    "er": "operator^",
    "ad": "operator&",
    "or": "operator|",
    "co": "operator~",
    "nt": "operator!",
    "as": "operator=",
    "lt": "operator<",
    "gt": "operator>",
    "apl": "operator+=",
    "ami": "operator-=",
    "amu": "operator*=",
    "adv": "operator/=",
    "amd": "operator%=",
    "aer": "operator^=",
    "aad": "operator&=",
    "aor": "operator|=",
    "ls": "operator<<",
    "rs": "operator>>",
    "ars": "operator>>=",
    "als": "operator<<=",
    "eq": "operator==",
    "ne": "operator!=",
    "le": "operator<=",
    "ge": "operator>=",
    "aa": "operator&&",
    "oo": "operator||",
    "pp": "operator++",
    "mm": "operator--",
    "cm": "operator,",
    "rm": "operator->*",
    "rf": "operator->",
    "cl": "operator()",
    "vc": "operator[]",
    "vt": "__vtable",
})
_STATIC_OPERATORS = frozenset({"nw", "nwa", "dl", "dla"})

_THUNK = re.compile(r"@(\d{1,9})@(?:(\d{1,9})@)?(?=[^@\d])")
_UNNAMED = re.compile(r"@unnamed@[^@]*@\Z")
_GNU_GLOBAL = re.compile(r"_GLOBAL_[.$][IDN][.$]")
_SOURCE_SUFFIX = re.compile(r"_(cpp|cp|cxx|cc|c)\Z")

_Arg = Tuple[str, str, str, Optional[Type]]

#: Longest accepted run of ``P R C V U S`` codes in front of one type.  Real
#: types have a handful; the cap keeps hostile runs from costing time.
MAX_QUALIFIERS = 1_024
_QUALIFIER_CODES = frozenset("PRCVUS")


class _Fail(ParseError):
    """Internal: this input is not a valid CodeWarrior name."""


def _fail() -> _Fail:
    return _Fail("not a valid CodeWarrior name")


def _parse_qualifiers(text: str) -> Tuple[str, str, str, Chain, str]:
    """``(pre, post, rest, chain, sign)``: the leading ``P R C V U S`` codes of a type.

    A run of more than :data:`MAX_QUALIFIERS` codes raises
    :class:`~.errors.LimitExceeded`.  The text and the chain are built in
    linear time (each pointer goes in front of the earlier ones).
    """
    count = 0
    for char in text:
        if char not in _QUALIFIER_CODES:
            break
        count += 1
        if count > MAX_QUALIFIERS:
            raise LimitExceeded("type has too many qualifiers")
    pre: List[str] = []
    post: List[str] = []  # pieces in reverse order
    pointers: List[Tuple[str, str]] = []  # (token, qualifiers of that pointer)
    pending = ""
    sign = ""
    for char in text[:count]:
        if char == "P" or char == "R":
            token = "*" if char == "P" else "&"
            post.append(token + " " + "".join(pre).rstrip() if pre else token)
            pre = []
            pointers.append((token, pending))
            pending = ""
        elif char == "C":
            pre.append("const ")
            pending = join_cv(pending, "const")
        elif char == "V":
            pre.append("volatile ")
            pending = join_cv(pending, "volatile")
        elif char == "U":
            pre.append("unsigned ")
            sign = "unsigned"
        else:  # "S"
            pre.append("signed ")
            sign = "signed"
    return "".join(pre), "".join(reversed(post)).rstrip(), text[count:], Chain.of_pointers(pointers, pending), sign


def _parse_digits(text: str) -> Optional[Tuple[int, str]]:
    index = 0
    length = len(text)
    while index < length and "0" <= text[index] <= "9":
        index += 1
        if index > 20:  # more digits than any 64-bit value has
            return None
    if index == 0:
        return None
    value = int(text[:index])
    if value > _USIZE_MAX:
        return None
    return value, text[index:]


def _basic_type(name: str, sign: str) -> str:
    if name == "char" and sign:
        return f"{sign} char"
    if sign == "unsigned" and name in _SIGNED_INTEGERS:
        return f"unsigned {name}"
    return name


def _source_file(text: str) -> str:
    """``main_cpp`` -> ``main.cpp`` (CodeWarrior writes the file name with ``.`` as ``_``)."""
    return _SOURCE_SUFFIX.sub(lambda match: "." + match.group(1), text)


class _Demangler:
    __slots__ = ("budget", "extensions")

    def __init__(self, budget: Budget, extensions: bool = False) -> None:
        self.budget = budget
        self.extensions = extensions

    # -- building blocks ---------------------------------------------------------

    def template_args(self, text: str) -> Tuple[str, str]:
        start = text.find("<")
        if start == -1:
            return text, ""
        end = text.rfind(">")
        if end < start or end != len(text) - 1:
            # The argument list ends the component: nothing may follow its '>'.
            raise _fail()
        args = text[start + 1 : end]
        head = text[:start]
        out = "<"
        self.budget.enter()
        try:
            while args:
                self.budget.tick()
                arg, arg_post, rest, _ = self.arg(args, literal=True)
                out += arg + arg_post
                if not rest:
                    break
                if not rest.startswith(","):
                    # cwdemangle skips any character here; only a separator is valid.
                    raise _fail()
                out += ", "
                args = rest[1:]
                self.budget.check(out)
        finally:
            self.budget.leave()
        return head, out + ">"

    def name(self, text: str) -> Tuple[str, str, str]:
        parsed = _parse_digits(text)
        if parsed is None:
            raise _fail()
        size, rest = parsed
        if size == 0 or len(rest) < size:
            raise _fail()
        part = rest[:size]
        if "@" in part:
            if not _UNNAMED.match(part):
                raise _fail()
            return "(anonymous namespace)", "(anonymous namespace)", rest[size:]
        head, args = self.template_args(part)
        return head, head + args, rest[size:]

    def qualified_name(self, text: str) -> Tuple[str, str, str]:
        if not text.startswith("Q"):
            return self.name(text)
        if len(text) < 3 or not "0" <= text[1] <= "9":
            raise _fail()
        count = ord(text[1]) - 48
        if count == 0:
            raise _fail()
        text = text[2:]
        last = ""
        qualified = ""
        for index in range(count):
            class_name, full, text = self.name(text)
            qualified += full
            last = class_name
            if index < count - 1:
                qualified += "::"
        return last, qualified, text

    def arg(self, text: str, literal: bool = False) -> _Arg:
        """One type; ``literal`` allows the integer literals of template arguments."""
        self.budget.enter()
        try:
            return self._arg(text, literal)
        finally:
            self.budget.leave()

    def _arg(self, text: str, literal: bool) -> _Arg:
        if text.startswith("-"):
            if not literal:
                raise _fail()
            parsed = _parse_digits(text[1:])
            if parsed is None:
                raise _fail()
            return f"-{parsed[0]}", "", parsed[1], None
        pre, post, rest, chain, sign = _parse_qualifiers(text)
        result = pre
        text = rest
        if text and "0" <= text[0] <= "9":
            parsed = _parse_digits(text)
            if parsed is None:
                raise _fail()
            number, after = parsed
            if not after or after.startswith(","):
                # A literal template argument (or a Metrowerks extension type).
                extension = _EXTENSION_NUMBERS.get(number) if self.extensions else None
                if extension is not None:
                    return result + extension, post, after, chain.finish(Named(_basic_type(extension, sign)))
                if not literal or pre or post:
                    # Only template arguments are literals, and literals take no qualifiers.
                    raise _fail()
                return result + str(number) + post, "", after, None
            _, qualified, after = self.name(text)
            return result + qualified + post, "", after, chain.finish(Named(qualified))
        if text.startswith("Q"):
            _, qualified, after = self.qualified_name(text)
            return result + qualified + post, "", after, chain.finish(Named(qualified))
        is_member = False
        const_member = False
        if text.startswith("M"):
            is_member = True
            _, member, after = self.qualified_name(text[1:])
            pre = f"{member}::*{pre}"
            if not after.startswith("F"):
                raise _fail()
            text = after
            chain = chain.member_pointer(member)
        if is_member or text.startswith("F"):
            text = text[1:]
            if is_member:
                # The implicit 'this' and hidden arguments are not shown.
                if text.startswith("PCvPCv"):
                    const_member = True
                    text = text[6:]
                elif text.startswith("PCvPv"):
                    text = text[5:]
                else:
                    raise _fail()
            elif post.startswith("*"):
                post = post[1:].lstrip()
                pre = f"*{pre}"
            else:
                raise _fail()
            args, parameters, after = self.function_args(text)
            if not after.startswith("_"):
                raise _fail()
            ret_pre, ret_post, after, ret_type = self.arg(after[1:])
            const_text = " const" if const_member else ""
            function_type = chain.function(parameters).finish(ret_type or Named("void"))
            return (
                self.budget.check(f"{ret_pre} ({pre}{post}"),
                self.budget.check(f")({args}){const_text}{ret_post}"),
                after,
                function_type,
            )
        if text.startswith("A"):
            parsed = _parse_digits(text[1:])
            if parsed is None:
                raise _fail()
            count, after = parsed
            if not after.startswith("_"):
                raise _fail()
            arg_pre, arg_post, after, element = self.arg(after[1:])
            if post:
                post = f"({post})"
            array_type = chain.array(str(count)).finish(element) if element is not None else None
            return f"{pre}{arg_pre}{post}", f"[{count}]{arg_post}", after, array_type
        if not text:
            raise _fail()
        char = text[0]
        if char == "_":
            # cwdemangle returns the qualifier-free remainder unconsumed here.
            return result, "", rest, None
        basic = _BASIC.get(char)
        if basic is None and self.extensions:
            basic = _EXTENSIONS.get(char)
        if basic is None:
            raise _fail()
        return result + basic + post, "", text[1:], chain.finish(Named(_basic_type(basic, sign)))

    def function_args(self, text: str) -> Tuple[str, Tuple[Type, ...], str]:
        result = ""
        types: List[Type] = []
        while text:
            self.budget.tick()
            first = not types
            if result:
                result += ", "
            arg, arg_post, rest, type_ = self.arg(text)
            if type_ is None:
                # Only an empty list ("F_<return type>") has no type; a lone
                # qualifier or a missing argument after others is malformed
                # (cwdemangle prints it as an empty argument).
                if first and rest == text:
                    break
                raise _fail()
            text = rest
            types.append(type_)
            result = self.budget.check(result + arg + arg_post)
            if text.startswith("_") or text.startswith(","):
                break
        return result, tuple(types), text

    def special_function(self, text: str, class_name: str) -> str:
        if text.startswith("op"):
            arg_pre, arg_post, _, _ = self.arg(text[2:])
            return f"operator {arg_pre}{arg_post}"
        op, args = self.template_args(text)
        if op == "dt":
            return f"~{class_name}{args}"
        if op == "ct":
            return class_name + args
        known = _SPECIAL.get(op)
        if known is None:
            return f"__{op}{args}"
        return known + args

    def find_split(self, text: str, special: bool) -> int:
        start = 0
        if special and text.startswith("op"):
            _, _, rest, _ = self.arg(text[2:])
            start = len(text) - len(rest)
        depth = 0
        length = len(text)
        for index in range(start, length):
            char = text[index]
            if char == "<":
                depth += 1
            elif char == ">":
                depth -= 1
            elif char == "_" and depth == 0 and index + 1 < length and text[index + 1] == "_":
                return index
        raise _fail()

    # -- entry point -------------------------------------------------------------

    def demangle(self, text: str) -> Tuple[str, str, str, str, Optional[Signature]]:
        """``(full, short name, kind, parameters, signature)``."""
        special = False
        const = False
        return_pre = ""
        return_post = ""
        qualified = ""
        static_var = ""

        guard = text.startswith("@GUARD@")
        if guard or text.startswith("@LOCAL@"):
            text = text[7:]
            index = text.rfind("@")
            if index == -1:
                raise _fail()
            var = text[index + 1 :]
            static_var = f"{var} guard" if guard else var
            text = text[:index]

        if text.startswith("__thunk_") or text.startswith("_GLOBAL_") and _GNU_GLOBAL.match(text):
            raise _fail()  # GNU g++ 2.x forms

        if text.startswith("__"):
            special = True
            text = text[2:]
            if text.startswith("_"):
                # "___ct__3FooFv": an underscore-prefixed special name read
                # without removing the prefix; no compiler writes "___ct".
                raise _fail()

        index = self.find_split(text, special)
        while index + 2 < len(text) and text[index + 2] == "_":
            index += 1
        fn_name_out = text[:index]
        rest = text[index:]
        if "@" in fn_name_out or "." in fn_name_out:
            raise _fail()
        if special:
            if fn_name_out == "init":
                # "__init__<name>__<class>": the name itself contains "__".
                rest_index = rest[2:].find("__")
                if rest_index == -1:
                    raise _fail()
                fn_name = text[: rest_index + 6]
                rest = rest[rest_index + 2 :]
            else:
                fn_name = fn_name_out
        else:
            head, args = self.template_args(fn_name_out)
            fn_name = head + args

        first = fn_name.find("$")
        if first != -1:
            # Old-style function-local statics: "<var>$localstatic<n>$<function>".
            second = fn_name.find("$", first + 1)
            if second == -1:
                raise _fail()
            var = fn_name[:first]
            var_type = fn_name[first + 1 : second]
            if not var_type.startswith("localstatic"):
                raise _fail()
            static_var = f"{var_type} guard" if var == "init" else var
            fn_name = fn_name[second + 1 :]

        text = rest[2:]
        class_name = ""
        if not text.startswith("F"):
            class_name, qualified, text = self.qualified_name(text)
        operator = fn_name if special else ""
        if special:
            fn_name = self.special_function(fn_name, class_name)
        base_name = fn_name
        if text.startswith("C"):
            text = text[1:]
            const = True
        is_function = False
        parameters_text = ""
        parameter_types: Tuple[Type, ...] = ()
        return_type: Optional[Type] = None
        if text.startswith("F"):
            is_function = True
            args, parameter_types, text = self.function_args(text[1:])
            parameters_text = "()" if args == "void" else f"({args})"
            fn_name += parameters_text
        if text.startswith("_"):
            return_pre, return_post, text, return_type = self.arg(text[1:])
        if text:
            raise _fail()

        if const:
            fn_name += " const"
            parameters_text += " const"
        short = base_name
        if qualified:
            fn_name = f"{qualified}::{fn_name}"
            short = f"{qualified}::{short}"
        if return_pre:
            fn_name = f"{return_pre} {fn_name}{return_post}"
        signature: Optional[Signature] = None
        if static_var:
            fn_name = f"{fn_name}::{static_var}"
            short = f"{short}::{static_var}"
            is_function = False
            parameters_text = ""
            signature = Signature()
        elif is_function:
            signature = self.signature(parameter_types, return_type, operator, qualified, const)
        else:
            signature = Signature()
        kind = KIND_FUNCTION if is_function else KIND_DATA
        return self.budget.check(fn_name), short, kind, parameters_text, signature

    @staticmethod
    def signature(
        parameters: Tuple[Type, ...], result: Optional[Type], operator: str, owner: str, const: bool
    ) -> Signature:
        if len(parameters) == 1 and parameters[0] == Named("void"):
            parameters = ()
        code = operator.split("<", 1)[0]
        member: Optional[bool]
        if not owner or code in _STATIC_OPERATORS:
            member = False
        elif code in ("ct", "dt") or const or code.startswith("op"):
            member = True
        else:
            member = None  # a class-qualified function may be static
        return Signature(
            parameters=parameters,
            result=result,
            member=member,
            owner=owner if member else None,
            this_cv="const" if const and member else "",
            # Constructors and destructors take a hidden short (virtual-base or delete flags).
            hidden_arguments=code in ("ct", "dt"),
        )


def is_codewarrior_candidate(name: str) -> bool:
    """Cheap pre-check: could ``name`` be a CodeWarrior name at all?"""
    return "__" in name


def _thunk(text: str, budget: Budget, extensions: bool) -> Optional[Demangled]:
    match = _THUNK.match(text)
    if match is None:
        return None
    inner_text = text[match.end() :]
    if inner_text.startswith("@"):
        raise _fail()
    full, short, kind, parameters, signature = _Demangler(budget, extensions).demangle(inner_text)
    if kind != KIND_FUNCTION:
        raise _fail()
    offsets = f"offset {int(match.group(1))}"
    if match.group(2) is not None:
        offsets += f", virtual base offset {int(match.group(2))}"
    lead = f"virtual thunk ({offsets}) to "
    return Demangled(
        CODEWARRIOR,
        text,
        budget.check(lead + full),
        lead + short,
        KIND_SPECIAL,
        parameters=parameters,
        signature=signature,
    )


def _static_initializer(text: str) -> Optional[Demangled]:
    if not text.startswith("__sinit_") or len(text) <= 8 or "__" in text[8:]:
        return None
    full = "static initializer for " + _source_file(text[8:])
    # A static initializer is always "void __sinit_<file>(void)".
    return Demangled(CODEWARRIOR, text, full, full, KIND_SPECIAL, signature=Signature(result=Named("void"), member=False))


def parse_codewarrior(name: object, extensions: bool = False, *, max_steps: int = MAX_STEPS) -> Demangled:
    """Demangle a CodeWarrior name or raise :class:`~.errors.ParseError`.

    ``extensions`` enables the Metrowerks extension types (``__int128``,
    ``__vec2x32float__``); ``max_steps`` caps the parsing work
    (:class:`~.errors.LimitExceeded` past it).
    """
    original = check_symbol(name)
    text = original
    if text.startswith(".") and len(text) > 1 and text[1] != ".":
        text = text[1:]  # XCOFF/PEF code entry point
    budget = Budget(max_steps=max_steps)
    try:
        special = _static_initializer(text)
        if special is not None:
            return Demangled(special.scheme, original, special.full, special.name, special.kind, signature=special.signature)
        thunk = _thunk(text, budget, extensions)
        if thunk is not None:
            return Demangled(
                CODEWARRIOR, original, thunk.full, thunk.name, thunk.kind, parameters=thunk.parameters, signature=thunk.signature
            )
        if "__" not in text:
            raise ParseError("not a CodeWarrior name: no '__' separator")
        full, short, kind, parameters, signature = _Demangler(budget, extensions).demangle(text)
    except _Fail as exc:
        raise ParseError(exc.message) from None
    except (RecursionError, MemoryError):
        raise LimitExceeded("name is too complex to demangle") from None
    return Demangled(CODEWARRIOR, original, full, short, kind, parameters=parameters, signature=signature)


def demangle_codewarrior(name: str, extensions: bool = False) -> Optional[str]:
    """Return the demangled CodeWarrior name, or ``None`` if ``name`` is not one."""
    try:
        return parse_codewarrior(name, extensions).full
    except ParseError:
        return None

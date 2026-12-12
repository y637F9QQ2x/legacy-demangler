"""Borland C++ / C++Builder demangler.

Every mangled name in this file was written for these tests: it encodes a
declaration made up here, following the encoding described in Agner Fog's
"Calling conventions for different C++ compilers and operating systems"
(section 8.2).  None is copied from another collection of names.  There is
no public reference demangler for this scheme, so the expected strings are
this plugin's rendering of the documented encoding.
"""

from __future__ import annotations

import os
import time

import pytest

import legacy_demangler.core.borland as borland
from legacy_demangler.core import detector
from legacy_demangler.core.borland import (
    demangle_borland,
    is_borland_candidate,
    parse_borland,
    parse_borland_symbol,
    render_borland,
)
from legacy_demangler.core.declarator import Named, render
from legacy_demangler.core.errors import LimitExceeded, ParseError
from legacy_demangler.core.model import BORLAND, KIND_DATA, KIND_FUNCTION, KIND_SPECIAL
from legacy_demangler.core.reader import Budget

#: Wall-clock bounds are opt-in (``LEGACY_DEMANGLER_PERF=1``); the default gate only catches algorithmic blowups.
PERF = os.environ.get("LEGACY_DEMANGLER_PERF") == "1"
GATE_SECONDS = 30.0

#: The forms section 8.2 of Agner Fog's manual describes: free functions, ``t<n>``
#: repeats, template members and data.
ENCODING_EXAMPLES = [
    ("@Mix$qpcsst14Flagt5p4Flag", "Mix(char *, short, short, char *, Flag, Flag, Flag *)", "Mix"),
    (
        "@@%Holder$tf%@Store$qp11%Holder$tf%",
        "Holder<float>::Store(Holder<float> *)",
        "Holder<float>::Store",
    ),
    ("@Shape2@delta", "Shape2::delta", "Shape2::delta"),
    ("@k$qi", "k(int)", "k"),
    ("@k$qizc", "k(int, signed char)", "k"),
    ("@k$qv", "k()", "k"),
]

#: Names in the style of a C++ class library: constructors, operators, references and repeats.
LIBRARY_STYLE = [
    ("@panel@$bctr$qv", "panel::panel()"),
    ("@panel@resize$qi", "panel::resize(int)"),
    ("@buffer@$bctr$qrx6stringui", "buffer::buffer(const string &, unsigned int)"),
    ("@note@$bdtr$qv", "note::~note()"),
    ("@note@$basg$qrx4note", "note::operator=(const note &)"),
    (
        "@_Signal$qpvt1t1t1uiuiuipuc",
        "_Signal(void *, void *, void *, void *, unsigned int, unsigned int, unsigned int, unsigned char *)",
    ),
    ("@_Resignal$quipuc", "_Resignal(unsigned int, unsigned char *)"),
    ("@typedesc@$beql$xqrx8typedesc", "typedesc::operator==(const typedesc &) const"),
    ("@typedesc@name$xqv", "typedesc::name() const"),
    ("@__Convert$qpvt1t1t1i", "__Convert(void *, void *, void *, void *, int)"),
    ("@skip$qr6reader", "skip(reader &)"),
    ("@diskbuf@open$qpxcii", "diskbuf::open(const char *, int, int)"),
    ("@diskbuf@seek$ql13stream@origini", "diskbuf::seek(long, stream::origin, int)"),
    ("@reader@$brsh$qpqr4base$r4base", "reader::operator>>(base & (*)(base &))"),
    ("@reader@$brsh$qr4bool", "reader::operator>>(bool &)"),
    ("@reader@$brsh$qrg", "reader::operator>>(long double &)"),
    ("@reader@$brsh$qrzc", "reader::operator>>(signed char &)"),
    ("@reader@$brsh$qrus", "reader::operator>>(unsigned short &)"),
    ("@writer@$blsh$qul", "writer::operator<<(unsigned long)"),
    ("@membuf@$bctr$qpql$pvpqpv$v", "membuf::membuf(void * (*)(long), void (*)(void *))"),
    ("@membuf@$bctr$qpcit1", "membuf::membuf(char *, int, char *)"),
    ("@basebuf@setrange$qpct1t1", "basebuf::setrange(char *, char *, char *)"),
    ("@handlebuf@$bctr$qp6Handle", "handlebuf::handlebuf(Handle *)"),
    ("@$blsh$qr6writerr5money", "operator<<(writer &, money &)"),
    ("@base@setflags$qll", "base::setflags(long, long)"),
]

CONSTRUCTED = [
    ("@System@TObject@$bctr$qqrv", "__fastcall System::TObject::TObject()", "System::TObject::TObject"),
    ("@System@TObject@Free$qqrv", "__fastcall System::TObject::Free()", "System::TObject::Free"),
    (
        "@System@@LStrAsg$qqrpvpxv",
        "__fastcall System::__linkproc__ LStrAsg(void *, const void *)",
        "System::__linkproc__ LStrAsg",
    ),
    (
        "@Sysutils@Format$qqrx17System@AnsiStringpx14System@TVarRecxi",
        "__fastcall Sysutils::Format(const System::AnsiString, const System::TVarRec *, const int)",
        "Sysutils::Format",
    ),
    ("@Foo@bar$qqsi", "__stdcall Foo::bar(int)", "Foo::bar"),
    ("@Foo@bar$qqfi", "__fortran Foo::bar(int)", "Foo::bar"),
    ("@Foo@bar$qqmi", "__msfastcall Foo::bar(int)", "Foo::bar"),
    ("@Foo@bar$qqiv", "__interrupt Foo::bar()", "Foo::bar"),
    ("@Foo@bar$wqv", "Foo::bar() volatile", "Foo::bar"),
    ("@Foo@bar$xwqv", "Foo::bar() const volatile", "Foo::bar"),
    ("@Foo@$oi$xqv", "Foo::operator int() const", "Foo::operator int"),
    ("@Foo@$opxc$qv", "Foo::operator const char *()", "Foo::operator const char *"),
    ("@Foo@$bnew$qui", "Foo::operator new(unsigned int)", "Foo::operator new"),
    ("@Foo@$bnwa$qui", "Foo::operator new[](unsigned int)", "Foo::operator new[]"),
    ("@Foo@$bdele$qpv", "Foo::operator delete(void *)", "Foo::operator delete"),
    ("@Foo@$bdla$qpv", "Foo::operator delete[](void *)", "Foo::operator delete[]"),
    ("@Foo@$bsubs$qi", "Foo::operator[](int)", "Foo::operator[]"),
    ("@Foo@$bcall$qv", "Foo::operator()()", "Foo::operator()"),
    ("@Foo@$barow$qv", "Foo::operator->()", "Foo::operator->"),
    ("@Foo@$barwm$qi", "Foo::operator->*(int)", "Foo::operator->*"),
    ("@Foo@$bcoma$qi", "Foo::operator,(int)", "Foo::operator,"),
    ("@Foo@bar$qxpxc", "Foo::bar(const char * const)", "Foo::bar"),
    ("@Foo@bar$qrpc", "Foo::bar(char *&)", "Foo::bar"),
    ("@Foo@bar$qppc", "Foo::bar(char **)", "Foo::bar"),
    ("@Foo@bar$qpxwi", "Foo::bar(const volatile int *)", "Foo::bar"),
    ("@Foo@bar$qnc", "Foo::bar(char far *)", "Foo::bar"),
    ("@Foo@bar$qmc", "Foo::bar(char far &)", "Foo::bar"),
    ("@Foo@bar$qupc", "Foo::bar(char huge *)", "Foo::bar"),
    ("@Foo@bar$qurc", "Foo::bar(char _seg *)", "Foo::bar"),
    ("@Foo@bar$qumc", "Foo::bar(char huge &)", "Foo::bar"),
    ("@Foo@bar$qpa8$i", "Foo::bar(int (*)[8])", "Foo::bar"),
    ("@Foo@bar$qpa16$a5$d", "Foo::bar(double (*)[16][5])", "Foo::bar"),
    ("@Foo@bar$qa$i", "Foo::bar(int [])", "Foo::bar"),
    ("@Foo@bar$qM3Fooi", "Foo::bar(int Foo::*)", "Foo::bar"),
    ("@Foo@bar$qM3Fooqi$v", "Foo::bar(void (Foo::*)(int))", "Foo::bar"),
    ("@Foo@bar$qpqv$pqi$v", "Foo::bar(void (* (*)())(int))", "Foo::bar"),
    ("@Foo@bar$quj", "Foo::bar(unsigned __int64)", "Foo::bar"),
    ("@Foo@bar$qjfdbo", "Foo::bar(__int64, float, double, wchar_t, bool)", "Foo::bar"),
    ("@printf$qpxce", "printf(const char *, ...)", "printf"),
    ("@Foo@bar$q", "Foo::bar()", "Foo::bar"),
    ("@Outer@Inner@method$qv", "Outer::Inner::method()", "Outer::Inner::method"),
    ("@%Set$tc$iuc$0$iuc$255%@$bctr$qqrv", "__fastcall Set<char, 0, 255>::Set()", "Set<char, 0, 255>::Set"),
    ("@%Range$ii$-5$ii$5%@size$xqv", "Range<-5, 5>::size() const", "Range<-5, 5>::size"),
    ("@%vector$t9%list$ti%%@clear$qv", "vector<list<int>>::clear()", "vector<list<int>>::clear"),
    ("@@%vector$ti%@3", "vector<int> virtual table", "vector<int> virtual table"),
    ("@@Foo@3", "Foo virtual table", "Foo virtual table"),
    ("@@max$qii", "max(int, int)", "max"),
    ("@Foo@bar$qiiiiiiiiiitat9", "Foo::bar(int, int, int, int, int, int, int, int, int, int, int, int)", "Foo::bar"),
]


@pytest.mark.parametrize("mangled, expected, short", ENCODING_EXAMPLES, ids=[v[0] for v in ENCODING_EXAMPLES])
def test_encoding_examples(mangled, expected, short):
    result = parse_borland(mangled)
    assert result.full == expected
    assert result.name == short
    assert result.scheme == BORLAND
    assert demangle_borland(mangled) == expected


@pytest.mark.parametrize("mangled, expected", LIBRARY_STYLE, ids=[v[0] for v in LIBRARY_STYLE])
def test_library_style_names(mangled, expected):
    assert parse_borland(mangled).full == expected


@pytest.mark.parametrize("mangled, expected, short", CONSTRUCTED, ids=[v[0] for v in CONSTRUCTED])
def test_constructed_cases(mangled, expected, short):
    result = parse_borland(mangled)
    assert result.full == expected
    assert result.name == short


def test_all_operator_codes():
    expected = {
        "add": "+", "sub": "-", "mul": "*", "div": "/", "mod": "%", "asg": "=", "eql": "==",
        "neq": "!=", "lss": "<", "gtr": ">", "leq": "<=", "geq": ">=", "and": "&", "or": "|",
        "xor": "^", "not": "!", "cmp": "~", "inc": "++", "dec": "--", "lsh": "<<", "rsh": ">>",
        "land": "&&", "lor": "||", "ind": "*", "adr": "&", "rplu": "+=", "rmin": "-=", "rmul": "*=",
        "rdiv": "/=", "rmod": "%=", "rand": "&=", "ror": "|=", "rxor": "^=", "rlsh": "<<=", "rrsh": ">>=",
    }
    for code, operator in expected.items():
        assert parse_borland(f"@Foo@$b{code}$qi").full == f"Foo::operator{operator}(int)"


def test_kinds_and_structure():
    assert parse_borland("@Foo@bar$qi").kind == KIND_FUNCTION
    assert parse_borland("@Forms@Application").kind == KIND_DATA
    assert parse_borland("@@Foo@3").kind == KIND_SPECIAL
    text, symbol = parse_borland_symbol("@System@@LStrAsg$qqrpvpxv")
    assert text == "@System@@LStrAsg$qqrpvpxv"
    assert symbol.function and symbol.calling_convention == "__fastcall"
    assert [part.kind for part in symbol.components] == ["name", "linkproc"]


def test_components():
    assert parse_borland("@diskbuf@seek$ql13stream@origini").components == ("diskbuf", "seek")
    assert parse_borland("@%Set$tc$iuc$0$iuc$255%@$bctr$qqrv").components == ("Set<char, 0, 255>", "Set")


INVALID = [
    "@",
    "@@",
    "@1foo",
    "@foo@",
    "@foo$",
    "@foo$q?",
    "@foo$qt1",
    "@foo$qit2",
    "@foo$qit0",
    "@foo$qq",
    "@foo$qqx",
    "@foo$x",
    "@foo$xi",
    "@foo@$bxyz$qv",
    "@foo@$b$qv",
    "@$bctr$qv",
    "@$bdtr$qv",
    "@foo@$x$qv",
    "@foo$q99abc",
    "@foo$q0",
    "@foo$qM",
    "@foo$qp",
    "@foo$qu",
    "@foo$quq",
    "@foo$qz",
    "@foo$qzi",
    "@foo$qxa8$i",
    "@foo$qxqi$v",
    "@foo$qa8i",
    "@%foo%@bar$qv",
    "@%foo$x%@bar",
    "@%foo$ii$%@bar",
    "@%foo$ti@bar",
    "@foo@%bar$ti%baz",
    "@System@@LStrAsg@x",
    "@System@@$bctr$qv",
    "@System@@@x",
    "@Foo@$bctr@bar$qv",
    "@foo$qM3@abi",
    "@foo$q3a@1",
    "@foo$q2@a",
    "@foo$qpxwxv?",
    "@GUARD@foo__Fv@x",
    "@foo bar",
    "@@3",
]


@pytest.mark.parametrize("mangled", INVALID)
def test_invalid_names_are_rejected(mangled):
    assert demangle_borland(mangled) is None
    with pytest.raises(ParseError):
        parse_borland(mangled)


@pytest.mark.parametrize("value", [None, 5, "", "_textcolor", "foo", "@é", b"@foo$qv"])
def test_not_borland(value):
    if value == b"@foo$qv":
        assert demangle_borland(value) == "foo()"
    else:
        assert demangle_borland(value) is None


def test_candidate_screen():
    assert is_borland_candidate("@foo$qv")
    assert not is_borland_candidate("@")
    assert not is_borland_candidate("foo")
    assert not is_borland_candidate("@GUARD@x@y")
    assert not is_borland_candidate("@LOCAL@x@y")


def test_msvc_fastcall_decorations_are_not_borland():
    for name in ("@foo@8", "@InterlockedIncrement@4", "@foo@12"):
        assert demangle_borland(name) is None


def test_deep_pointer_nesting_is_bounded():
    with pytest.raises(LimitExceeded):
        parse_borland("@foo$q" + "p" * 100 + "i")


def test_too_many_parameters_are_bounded():
    with pytest.raises(LimitExceeded):
        parse_borland("@foo$q" + "i" * 300)


def test_exponential_back_references_are_bounded():
    level = "i"
    for _ in range(40):
        level = f"pq{level}t1$v"
    with pytest.raises(LimitExceeded):
        parse_borland(f"@foo$q{level}")


# ----------------------------------------------------------- calling conventions in types


@pytest.mark.parametrize(
    "mangled, expected",
    [
        ("@Foo@bar$qqrpqqrpv$v", "__fastcall Foo::bar(void (__fastcall *)(void *))"),
        ("@Foo@bar$qqrpqqrv$v", "__fastcall Foo::bar(void (__fastcall *)())"),
        ("@Foo@bar$qpqqsi$i", "Foo::bar(int (__stdcall *)(int))"),
        ("@Foo@bar$qrqqrv$v", "Foo::bar(void (__fastcall &)())"),
        ("@Foo@bar$qM3Fooqqrv$v", "Foo::bar(void (__fastcall Foo::*)())"),
        ("@Foo@bar$qiqqrv$v", "Foo::bar(int, void __fastcall())"),
    ],
)
def test_function_types_with_calling_conventions(mangled, expected):
    assert parse_borland(mangled).full == expected


def test_unknown_calling_convention_in_a_function_type_is_rejected():
    with pytest.raises(ParseError):
        parse_borland("@Foo@bar$qpqqzv$v")


# ------------------------------------------------------------------- RTTI names


def test_type_descriptors_and_typeinfo():
    descriptor = parse_borland("@$xt$4TFoo")
    assert descriptor.full == descriptor.name == "TFoo type descriptor"
    assert descriptor.kind == KIND_SPECIAL
    assert descriptor.evidence == "c++"
    assert parse_borland("@$xt$p4TFoo").full == "TFoo * type descriptor"
    typeinfo = parse_borland("@$xp$13Classes@TList")
    assert typeinfo.full == "TypeInfo(Classes::TList)"
    assert typeinfo.evidence == "delphi"
    assert typeinfo.signature is None


@pytest.mark.parametrize("mangled", ["@$xt$", "@$xp$4TFooX", "@$xz$i", "@$xt$q", "@$x"])
def test_bad_type_descriptors(mangled):
    assert demangle_borland(mangled) is None


# --------------------------------------------------------- template value arguments


@pytest.mark.parametrize(
    "mangled, expected",
    [
        ("@%Bar$io$1%@baz", "Bar<true>::baz"),
        ("@%Bar$io$0%@baz", "Bar<false>::baz"),
        ("@%Bar$io$7%@baz", "Bar<(bool)7>::baz"),
        ("@%Bar$ic$65%@baz", "Bar<'A'>::baz"),
        ("@%Bar$izc$39%@baz", r"Bar<'\''>::baz"),
        ("@%Bar$ic$92%@baz", r"Bar<'\\'>::baz"),
        ("@%Bar$ic$10%@baz", r"Bar<'\x0a'>::baz"),
        ("@%Bar$ic$-1%@baz", r"Bar<'\xffffffff'>::baz"),
        ("@%Bar$ib$66%@baz", "Bar<L'B'>::baz"),
        ("@%Bar$ib$300%@baz", r"Bar<L'\x12c'>::baz"),
        ("@%Bar$iuc$200%@baz", "Bar<200>::baz"),
        ("@%Bar$i5Color$2%@baz", "Bar<(Color)2>::baz"),
        ("@%Bar$i5Color$-1%@baz", "Bar<(Color)-1>::baz"),
        ("@%Bar$ipqv$v$@foo$qv%@baz", "Bar<&foo>::baz"),
        ("@%Bar$ir3Foo$@obj%@baz", "Bar<obj>::baz"),
        ("@%Bar$ip3Foo$@Ns@obj$ii$4%@baz", "Bar<&Ns::obj, 4>::baz"),
        ("@%Bar$ipqv$v$@%Tmpl$ti%@fn$qv%@baz", "Bar<&Tmpl<int>::fn>::baz"),
    ],
)
def test_template_value_formatting(mangled, expected):
    assert parse_borland(mangled).full == expected


@pytest.mark.parametrize(
    "mangled",
    ["@%Bar$ipv$@%", "@%Bar$ipv$@foo", "@%Bar$ipv$@@Foo@3%@baz", "@%Bar$ipv$@$xp$i%@baz", "@%Bar$ii$@x%@baz"],
)
def test_bad_template_entities(mangled):
    assert demangle_borland(mangled) is None


# ---------------------------------------------------------------------- signatures


def test_parameters_text():
    result = parse_borland("@Classes@TList@Add$qqrpv")
    assert result.parameters == "(void *)"
    assert result.name == "Classes::TList::Add"
    assert parse_borland("@typedesc@name$xqv").parameters == "() const"
    assert parse_borland("@Forms@Application").parameters == ""


def test_signatures():
    from legacy_demangler.core.declarator import Named, Pointer
    from legacy_demangler.core.model import CC_CDECL, CC_FASTCALL, CC_MSFASTCALL, CC_STDCALL

    sig = parse_borland("@Classes@TList@Add$qqrpv").signature
    assert sig.parameters == (Pointer(Named("void")),)
    assert sig.convention == CC_FASTCALL
    assert sig.member is None  # a class-qualified function may be static
    assert parse_borland("@k$qv").signature.parameters == ()
    assert parse_borland("@k$qv").signature.member is False
    assert parse_borland("@k$qv").signature.convention == CC_CDECL
    assert parse_borland("@Foo@bar$qqsi").signature.convention == CC_STDCALL
    assert parse_borland("@Foo@bar$qqmi").signature.convention == CC_MSFASTCALL
    ctor = parse_borland("@buffer@$bctr$qrx6stringui").signature
    assert ctor.member is True and ctor.owner == "buffer"
    const = parse_borland("@typedesc@name$xqv").signature
    assert const.member is True and const.this_cv == "const"
    assert parse_borland("@Foo@$bnew$qui").signature.member is False
    assert parse_borland("@Foo@$oi$xqv").signature.member is True
    assert parse_borland("@System@@LStrAsg$qqrpvpxv").signature.member is False
    assert parse_borland("@@Foo@3").signature is None
    assert parse_borland("@Forms@Application").signature.variable is None


@pytest.mark.parametrize(
    "mangled, evidence",
    [
        ("@System@@LStrAsg$qqrpvpxv", "delphi"),
        ("@$xp$i", "delphi"),
        ("@$xt$i", "c++"),
        ("@std@%vector$ti%@clear$qv", "c++"),
        ("@_STL@foo$qqrv", "c++"),
        ("@note@raise$qv", "c++"),
        ("@printf$qpxce", "c++"),
        ("@Classes@TList@Add$qqrpv", ""),
        ("@k$qv", ""),
        ("@Forms@Application", ""),
    ],
)
def test_evidence(mangled, evidence):
    assert parse_borland(mangled).evidence == evidence


# --------------------------------------------------------------- amplification


def amplifying_parameter(depth: int) -> str:
    """X(d): a function pointer whose parameter list holds X(d-1) four times (once, then ``t1`` three times).

    Each level is ten characters longer than the one below, but its rendering
    is about four times as long: ``t<n>`` repeats a parameter by reference.
    """
    text = "i"
    for _ in range(depth):
        text = "pq" + text + "t1" * 3 + "$v"
    return text


def amplified_name(depth: int) -> str:
    return "@f$q" + amplifying_parameter(depth) + "t1" * 3


def test_amplified_names_below_the_output_cap_still_render():
    name = amplified_name(5)
    assert len(name) == 61
    result = parse_borland(name)
    assert len(result.full) == 34121
    assert result.full.startswith("f(void (*)(void (*)(") and result.full.endswith(")")
    assert len(result.parameters) == len(result.full) - len("f")


@pytest.mark.parametrize("depth", [6, 12, 20])
def test_amplified_names_are_rejected_before_rendering(depth):
    name = amplified_name(depth)
    start = time.perf_counter()
    with pytest.raises(LimitExceeded):
        parse_borland(name)
    with pytest.raises(LimitExceeded):
        parse_borland_symbol(name)
    assert demangle_borland(name) is None
    assert detector.candidates(name) == []
    elapsed = time.perf_counter() - start
    assert elapsed < GATE_SECONDS
    if PERF:
        assert elapsed < 0.1


def test_amplified_template_arguments_are_rejected_before_rendering():
    template = "%A$tpq" + amplifying_parameter(10) + "t1t1t1$v%"
    name = "@" + template + "@f$qv"
    # Class names render their template arguments while the name is parsed.
    as_class = f"@f$q{len(template)}{template}"
    start = time.perf_counter()
    with pytest.raises(LimitExceeded):
        parse_borland(name)
    with pytest.raises(LimitExceeded):
        parse_borland(as_class)
    assert detector.candidates(name) == [] and detector.candidates(as_class) == []
    elapsed = time.perf_counter() - start
    assert elapsed < GATE_SECONDS
    if PERF:
        assert elapsed < 0.1


ALL_VECTORS = [entry[0] for entry in ENCODING_EXAMPLES + LIBRARY_STYLE + CONSTRUCTED] + [
    "@%Bar$io$1%@baz",
    "@%Bar$ic$65%@baz",
    "@%Bar$ic$-1%@baz",
    "@%Bar$ib$300%@baz",
    "@%Bar$i5Color$2%@baz",
    "@%Bar$ipqv$v$@foo$qv%@baz",
    "@%Bar$ip3Foo$@Ns@obj$ii$4%@baz",
    "@%Bar$ipqv$v$@%Tmpl$ti%@fn$qv%@baz",
    "@Foo@bar$qqrpqqrpv$v",
    "@Foo@bar$qM3Fooqqrv$v",
    "@Foo@bar$qiqqrv$v",
    "@$xt$p4TFoo",
]


@pytest.mark.parametrize("mangled", ALL_VECTORS)
def test_length_bounds_never_exceed_the_rendering(mangled):
    """The bounds that reject long names early are lower bounds of what render_borland writes."""
    _, symbol = parse_borland_symbol(mangled)
    parser = borland._Parser(Budget())
    for parameter in symbol.parameters:
        assert parser._min_length(parameter) <= len(render(parameter))
    if symbol.rtti_type is not None:
        assert parser._min_length(symbol.rtti_type) <= len(render(symbol.rtti_type))
    assert parser._components_min_length(symbol.components) <= len(borland._symbol_name(symbol))
    for component in symbol.components:
        for argument in component.arguments:
            assert parser._argument_min_length(argument) <= len(borland.cpp_argument(argument))
    if symbol.function and symbol.parameters != (Named("void"),):
        # Every parameter plus its separator, as parameters() counts them: "(a, b)" is 2 + a + 2 + b.
        bound = sum(parser._min_length(parameter) + 2 for parameter in symbol.parameters)
        assert bound <= len(parse_borland(mangled).parameters)


def test_character_values_are_bounded_by_their_literal():
    # 18 digits, but written as a 12-character literal.
    name = "@%Bar$ic$999999999999999999%@baz"
    result = parse_borland(name)
    _, symbol = parse_borland_symbol(name)
    (argument,) = symbol.components[0].arguments
    assert borland._Parser(Budget())._argument_min_length(argument) <= len(borland.cpp_argument(argument))
    assert result.full.startswith(r"Bar<'\x")


def test_embedded_name_scan_is_charged_to_the_budget():
    # Every '$t' restarts the parse of the embedded name: quadratic without charging the scan.
    name = "@%A$ipv$@" + "a" * 8000 + "$x" + "$t" * 4000
    start = time.perf_counter()
    with pytest.raises(LimitExceeded):
        parse_borland(name)
    elapsed = time.perf_counter() - start
    assert elapsed < GATE_SECONDS
    if PERF:
        assert elapsed < 0.2


def test_rendering_errors_become_limit_exceeded(monkeypatch):
    _, symbol = parse_borland_symbol("@k$qi")

    def deep(*args):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(borland, "_render_borland", deep)
    with pytest.raises(LimitExceeded):
        render_borland("@k$qi", symbol)

    def huge(*args):
        raise MemoryError()

    monkeypatch.setattr(borland, "_render_borland", huge)
    with pytest.raises(LimitExceeded):
        render_borland("@k$qi", symbol)

"""Borland C++ / C++Builder demangler.

Mangled names come from Agner Fog, "Calling conventions for different C++
compilers and operating systems" (section 8.2), the compiler comparison
table of Wikipedia's "Name mangling" article (Borland C++ v3.1 column) and
the export list of a Borland C++ 4.x runtime library (symbol list published
with https://github.com/earthsiege2/ghidra-borland-demangler).  There is no
public reference demangler for this scheme, so the expected strings are this
plugin's rendering of the documented encoding.
"""

from __future__ import annotations

import pytest

from legacy_demangler.core.borland import (
    demangle_borland,
    is_borland_candidate,
    parse_borland,
    parse_borland_symbol,
)
from legacy_demangler.core.errors import LimitExceeded, ParseError
from legacy_demangler.core.model import BORLAND, KIND_DATA, KIND_FUNCTION, KIND_SPECIAL

DOCUMENTED = [
    # Agner Fog, section 8.2.
    ("@ExampleFunction$qpiiit14boolt5p4bool", "ExampleFunction(int *, int, int, int *, bool, bool, bool *)", "ExampleFunction"),
    (
        "@@%TemplateClass$tf%@MemberFunction$qp18%TemplateClass$tf%",
        "TemplateClass<float>::MemberFunction(TemplateClass<float> *)",
        "TemplateClass<float>::MemberFunction",
    ),
    ("@Class1@gamma", "Class1::gamma", "Class1::gamma"),
    # Wikipedia, "Name mangling", Borland C++ v3.1.
    ("@h$qi", "h(int)", "h"),
    ("@h$qizc", "h(int, signed char)", "h"),
    ("@h$qv", "h()", "h"),
]

RUNTIME = [
    ("@conbuf@$bctr$qv", "conbuf::conbuf()"),
    ("@conbuf@overflow$qi", "conbuf::overflow(int)"),
    ("@xalloc@$bctr$qrx6stringui", "xalloc::xalloc(const string &, unsigned int)"),
    ("@xmsg@$bdtr$qv", "xmsg::~xmsg()"),
    ("@xmsg@$basg$qrx4xmsg", "xmsg::operator=(const xmsg &)"),
    (
        "@_ThrowException$qpvt1t1t1uiuiuipuc",
        "_ThrowException(void *, void *, void *, void *, unsigned int, unsigned int, unsigned int, unsigned char *)",
    ),
    ("@_ReThrowException$quipuc", "_ReThrowException(unsigned int, unsigned char *)"),
    ("@typeinfo@$beql$xqrx8typeinfo", "typeinfo::operator==(const typeinfo &) const"),
    ("@typeinfo@name$xqv", "typeinfo::name() const"),
    ("@__DynamicCast$qpvt1t1t1i", "__DynamicCast(void *, void *, void *, void *, int)"),
    ("@ws$qr7istream", "ws(istream &)"),
    ("@filebuf@open$qpxcii", "filebuf::open(const char *, int, int)"),
    ("@filebuf@seekoff$ql12ios@seek_diri", "filebuf::seekoff(long, ios::seek_dir, int)"),
    ("@istream@$brsh$qpqr3ios$r3ios", "istream::operator>>(ios & (*)(ios &))"),
    ("@istream@$brsh$qr4bool", "istream::operator>>(bool &)"),
    ("@istream@$brsh$qrg", "istream::operator>>(long double &)"),
    ("@istream@$brsh$qrzc", "istream::operator>>(signed char &)"),
    ("@istream@$brsh$qrus", "istream::operator>>(unsigned short &)"),
    ("@ostream@$blsh$qul", "ostream::operator<<(unsigned long)"),
    ("@strstreambuf@$bctr$qpql$pvpqpv$v", "strstreambuf::strstreambuf(void * (*)(long), void (*)(void *))"),
    ("@strstreambuf@$bctr$qpcit1", "strstreambuf::strstreambuf(char *, int, char *)"),
    ("@streambuf@setg$qpct1t1", "streambuf::setg(char *, char *, char *)"),
    ("@stdiobuf@$bctr$qp4FILE", "stdiobuf::stdiobuf(FILE *)"),
    ("@$blsh$qr7ostreamr3bcd", "operator<<(ostream &, bcd &)"),
    ("@ios@setf$qll", "ios::setf(long, long)"),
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


@pytest.mark.parametrize("mangled, expected, short", DOCUMENTED, ids=[v[0] for v in DOCUMENTED])
def test_documented_examples(mangled, expected, short):
    result = parse_borland(mangled)
    assert result.full == expected
    assert result.name == short
    assert result.scheme == BORLAND
    assert demangle_borland(mangled) == expected


@pytest.mark.parametrize("mangled, expected", RUNTIME, ids=[v[0] for v in RUNTIME])
def test_runtime_library_symbols(mangled, expected):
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
    assert parse_borland("@filebuf@seekoff$ql12ios@seek_diri").components == ("filebuf", "seekoff")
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
    assert parse_borland("@typeinfo@name$xqv").parameters == "() const"
    assert parse_borland("@Forms@Application").parameters == ""


def test_signatures():
    from legacy_demangler.core.declarator import Named, Pointer
    from legacy_demangler.core.model import CC_CDECL, CC_FASTCALL, CC_MSFASTCALL, CC_STDCALL

    sig = parse_borland("@Classes@TList@Add$qqrpv").signature
    assert sig.parameters == (Pointer(Named("void")),)
    assert sig.convention == CC_FASTCALL
    assert sig.member is None  # a class-qualified function may be static
    assert parse_borland("@h$qv").signature.parameters == ()
    assert parse_borland("@h$qv").signature.member is False
    assert parse_borland("@h$qv").signature.convention == CC_CDECL
    assert parse_borland("@Foo@bar$qqsi").signature.convention == CC_STDCALL
    assert parse_borland("@Foo@bar$qqmi").signature.convention == CC_MSFASTCALL
    ctor = parse_borland("@xalloc@$bctr$qrx6stringui").signature
    assert ctor.member is True and ctor.owner == "xalloc"
    const = parse_borland("@typeinfo@name$xqv").signature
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
        ("@xmsg@raise$qv", "c++"),
        ("@printf$qpxce", "c++"),
        ("@Classes@TList@Add$qqrpv", ""),
        ("@h$qv", ""),
        ("@Forms@Application", ""),
    ],
)
def test_evidence(mangled, evidence):
    assert parse_borland(mangled).evidence == evidence

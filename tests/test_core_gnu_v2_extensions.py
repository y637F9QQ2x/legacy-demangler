"""GNU v2: squangling, template template parameters, rejected foreign forms, signatures.

The expected strings of ``REFERENCE`` are the output of GNU libiberty's
``cplus-dem.c`` (GCC 8.1, ``--format=gnu``), built from source and run on each
name; libiberty's own test suite has no squangling cases.
"""

from __future__ import annotations

import pytest

from legacy_demangler.core.declarator import Function, MemberPointer, Named, Pointer
from legacy_demangler.core.detector import candidates
from legacy_demangler.core.errors import LimitExceeded, ParseError
from legacy_demangler.core.gnu_v2 import demangle_gnu_v2, parse_gnu_v2
from legacy_demangler.core.model import CODEWARRIOR, GNU_V2, KIND_DATA, KIND_SPECIAL

REFERENCE = [
    # -fsquangle: K<n> (remembered qualified names), B<n> (remembered types), n<count> (repeats).
    ("foo__3BarRCB0", "Bar::foo(Bar const &)"),
    ("foo__Q23std6vectorRCK0", "std::vector::foo(std const &)"),
    ("foo__Q23std6vectorRCK1", "std::vector::foo(std::vector const &)"),
    ("bar__Q23std6vectorK1", "std::vector::bar(std::vector)"),
    ("foo__FQ23abc3defK0", "foo(abc::def, abc)"),
    ("foo__Q23abc3defRCQ2K0K1", "abc::def::foo(abc::abc::def const &)"),
    ("foo__FQ23abc3defQ2K1K1", "foo(abc::def, abc::def::abc::def)"),
    ("_$_Q23std6vector", "std::vector::~vector(void)"),
    ("foo__3FooiB0", "Foo::foo(int, Foo)"),
    ("foo__1AB0", "A::foo(A)"),
    ("foo__Ft3Bar1Z3BazB0", "foo(Bar<Baz>, Baz)"),
    ("foo__Ft3Bar1Z3BazB1", "foo(Bar<Baz>, Bar<Baz>)"),
    ("_vt$Q23std6vectorK1", "std::vectorstd::vector virtual table"),
    ("foo__FiPcn2", "foo(int, char *, char *, char *)"),
    ("foo__Fin10_", "foo(int, int, int, int, int, int, int, int, int, int, int)"),
    ("foo__FiPiN31n2", "foo(int, int *, int *, int *, int *, int *, int *)"),
    ("foo__FPFin2_vn2", "foo(void (*)(int, int, int), void (*)(int, int, int), void (*)(int, int, int))"),
    ("foo__Fin2PFin3_v", "foo(int, int, int, void (*)(int, int, int, int))"),
    # Template template parameters (z).
    ("foo__Ft3Bar1z", "foo(Bar<template <> class>)"),
    ("foo__Ft3Bar1z1Z", "foo(Bar<template <class> class>)"),
    ("foo__Ft3Bar1z1Z6vector", "foo(Bar<template <class> class vector>)"),
    ("foo__Ft3Bar1z2ZZ6vector", "foo(Bar<template <class, class> class vector>)"),
    ("foo__Ft3Bar1z1z1Z4Tmpl", "foo(Bar<template <template <class> class> class Tmpl>)"),
    ("foo__Ft3Bar1z1i4Fixd", "foo(Bar<template <int> class Fixd>)"),
    ("foo__H1z1Z6vector_X00_v", "void foo<template <class> class vector>(vector)"),
]


@pytest.mark.parametrize("mangled, expected", REFERENCE, ids=[v[0] for v in REFERENCE])
def test_matches_libiberty(mangled, expected):
    assert parse_gnu_v2(mangled).full == expected


REFERENCE_REJECTS = [
    "foo__Fn2",  # repeat without a previous argument
    "foo__Fn2i",
    "foo__Fin0",  # repeat count of zero
    "foo__Fin12",  # more than nine repeats need a terminating underscore
    "foo__FiB5",  # unknown remembered type
    "get__B0",
    "foo__K0",
    "__K1",
    "__tfK0",
    "foo__FPCcRCB0",
    "foo__H1z1Z6vector_t1zX00_1Zi_v",
    "foo__H1Z6vector_tz1X00_1Zi_v",
]


@pytest.mark.parametrize("mangled", REFERENCE_REJECTS)
def test_rejected_like_libiberty(mangled):
    assert demangle_gnu_v2(mangled) is None


def test_template_name_from_template_template_parameter():
    # tz<x><index>_ names the template by an earlier template argument.
    assert demangle_gnu_v2("foo__H1z1Z6vector_tzX00_1Zi_v") is None  # matches libiberty
    with pytest.raises(ParseError):
        parse_gnu_v2("foo__Ft1z")


def test_repeats_are_bounded():
    with pytest.raises(LimitExceeded):
        parse_gnu_v2("f__Fin999999_")


def test_remembered_tables_are_bounded(monkeypatch):
    import legacy_demangler.core.gnu_v2 as gnu

    monkeypatch.setattr(gnu, "_MAX_SQUANGLED", 2)
    with pytest.raises(LimitExceeded):
        parse_gnu_v2("foo__F3Bar3Baz3Qux")


# Forms g++ never writes: other schemes' names that the reference grammar turns into garbage.
FOREIGN = [
    ("foo__3BarCFv", "Bar::foo( const(void))"),  # CodeWarrior const method
    ("foo__t3Bar1ZiFi", "Bar<int>::foo( (int))"),
    ("bar__Q2_3foo3bazFi", "foo::baz::bar( (int))"),
    ("foo__3BarFi", "Bar::foo(int)"),  # cfront/CodeWarrior "F" after the class
    ("__dt__6CActorFv", "CActor::__dt(void)"),
    ("__ct__6CStoneFv", "CStone::__ct(void)"),
    ("__vt__3Foo", "_3Foo virtual table"),
    ("__RTTI__3Foo", "Foo::__RTTI(void)"),
    ("tmp__l", "tmp(long)"),  # C identifiers that end in __<type code>
    ("flag__b", "flag(bool)"),
    ("a__e", "a(...)"),
    ("MAX__i", "MAX(int)"),
    ("@4@foo__3BarFv", "Bar::@4@foo(void)"),  # CodeWarrior thunks
    ("@12@__dt__3FooFv", "Foo::@12@__dt(void)"),
    ("foo__7Bar@BazFi", None),
    ("__thunk_4_foo__3Bar@1", None),
]


@pytest.mark.parametrize("mangled, garbage", FOREIGN, ids=[v[0] for v in FOREIGN])
def test_foreign_forms_are_rejected(mangled, garbage):
    assert demangle_gnu_v2(mangled) is None


def test_genuine_gnu_forms_still_work():
    assert parse_gnu_v2("__thunk_4_foo__3Bar").full == "virtual function thunk (delta:-4) for Bar::foo(void)"
    assert parse_gnu_v2("_GLOBAL_.I.foo__Fv").full == "global constructors keyed to foo(void)"
    assert parse_gnu_v2("__vt_3Foo").full == "Foo virtual table"
    assert parse_gnu_v2("a__b__Fi").full == "a__b(int)"
    assert parse_gnu_v2("xyz__1a").full == "a::xyz(void)"


# ------------------------------------------------------------- leading underscore


def test_leading_underscore_is_stripped_on_request():
    assert [r.full for r in candidates("_bar__3fooi", [GNU_V2])] == ["foo::_bar(int)"]
    stripped = candidates("_bar__3fooi", [GNU_V2], strip_underscore=True)
    assert [r.full for r in stripped] == ["foo::bar(int)"]
    assert stripped[0].mangled == "_bar__3fooi"
    assert candidates("__$_3foo", [GNU_V2]) == []
    assert candidates("__$_3foo", [GNU_V2], strip_underscore=True)[0].full == "foo::~foo(void)"
    assert candidates("__vt$3foo", [GNU_V2], strip_underscore=True)[0].full == "foo virtual table"
    # Names without an underscore are parsed as they are, and so are names that only
    # parse with it (export tables of these targets omit the underscore).
    assert candidates("bar__3fooi", [GNU_V2], strip_underscore=True)[0].full == "foo::bar(int)"
    assert candidates("_$_3foo", [GNU_V2], strip_underscore=True)[0].full == "foo::~foo(void)"
    assert candidates("__3fooi", [GNU_V2], strip_underscore=True)[0].full == "foo::foo(int)"
    assert candidates("___3fooi", [GNU_V2], strip_underscore=True)[0].full == "foo::foo(int)"
    # When the shorter name parses, the longer one is not tried.
    assert [r.scheme for r in candidates("_get__2T1", strip_underscore=True)] == [CODEWARRIOR, GNU_V2]
    assert [r.full for r in candidates("_get__2T1", strip_underscore=True)] == ["T1::get", "T1::get(void)"]
    # CodeWarrior on Mach-O.
    assert candidates("_foo__3BarCFv", [CODEWARRIOR], strip_underscore=True)[0].full == "Bar::foo() const"
    # Other schemes are unaffected.
    assert candidates("W?a$ni", strip_underscore=True)[0].full == "int __near a"


# ---------------------------------------------------------------- signatures


def test_parameters_and_names():
    result = parse_gnu_v2("bar__C3fooPv")
    assert result.name == "foo::bar"
    assert result.parameters == "(void *) const"
    assert parse_gnu_v2("foo__H1Zi_X01_v").parameters == "(int)"
    assert parse_gnu_v2("_GLOBAL_$I$foo__Fi").parameters == "(int)"
    assert parse_gnu_v2("_3foo$bar").parameters == ""
    assert parse_gnu_v2("_vt$foo").parameters == ""


def test_signatures():
    method = parse_gnu_v2("bar__3fooi").signature
    assert method.member is True and method.owner == "foo"
    assert method.parameters == (Named("int"),)
    assert method.result is None and method.convention is None
    const = parse_gnu_v2("bar__C3fooPv").signature
    assert const.this_cv == "const" and const.parameters == (Pointer(Named("void")),)
    assert parse_gnu_v2("bar__S3fooi").signature.member is False
    assert parse_gnu_v2("__nw__3fooi").signature.member is False
    assert parse_gnu_v2("__dl__3fooPv").signature.member is False
    assert parse_gnu_v2("foo__Fi").signature.member is False
    assert parse_gnu_v2("__3fooi").signature.owner == "foo"
    assert parse_gnu_v2("_$_3foo").signature.parameters == ()
    assert parse_gnu_v2("get__Q22T11a").signature.owner == "T1::a"
    assert parse_gnu_v2("elem__t6vector1Zdi").signature.owner == "vector<double>"
    assert parse_gnu_v2("foo__H1Zi_X01_v").signature.result == Named("void")
    assert parse_gnu_v2("foo__Fie").signature.parameters == (Named("int"), Named("..."))
    assert parse_gnu_v2("_GLOBAL_$I$foo__Fi").signature.parameters == ()
    assert parse_gnu_v2("_imp__foo__Fi").signature is None
    assert parse_gnu_v2("_vt$foo").signature is None
    assert parse_gnu_v2("_3foo$bar").kind == KIND_DATA
    assert parse_gnu_v2("__thunk_4__$_7ostream").kind == KIND_SPECIAL


@pytest.mark.parametrize(
    "mangled, expected",
    [
        ("f__FUcScSiUsUlx", ("unsigned char", "signed char", "int", "unsigned short", "unsigned long", "long long")),
        ("f__FbcwrdfJdI40", ("bool", "char", "wchar_t", "long double", "double", "float", "__complex double", "int64_t")),
        ("f__FUI20", ("uint32_t",)),
        ("f__F3Foo", ("Foo",)),
        ("f__Ft3Bar1Zi", ("Bar<int>",)),
        ("f__FQ21a1b", ("a::b",)),
    ],
)
def test_parameter_types(mangled, expected):
    parameters = parse_gnu_v2(mangled).signature.parameters
    assert tuple(parameter.name for parameter in parameters) == expected


def test_compound_parameter_types():
    (pointer,) = parse_gnu_v2("f__FPCPc").signature.parameters
    assert pointer == Pointer(Pointer(Named("char"), cv="const"))
    (reference,) = parse_gnu_v2("f__FRCi").signature.parameters
    assert reference == Pointer(Named("int", "const"), "&")
    (rvalue,) = parse_gnu_v2("f__FOi").signature.parameters
    assert rvalue == Pointer(Named("int"), "&&")
    (function,) = parse_gnu_v2("f__FPFPc_i").signature.parameters
    assert function == Pointer(Function((Pointer(Named("char")),), Named("int")))
    (member,) = parse_gnu_v2("foo__FPM3BarCFi_v").signature.parameters
    assert member == Pointer(MemberPointer("Bar", Function((Named("int"),), Named("void"))))
    (data_member,) = parse_gnu_v2("foo__FPO3Bar_i").signature.parameters
    assert data_member == MemberPointer("Bar", Named("int"))
    (array,) = parse_gnu_v2("foo__FPA10_i").signature.parameters
    assert array.target.size == "10"
    repeated = parse_gnu_v2("f__FiPcT1").signature.parameters
    assert repeated == (Named("int"), Pointer(Named("char")), Pointer(Named("char")))
    squangled = parse_gnu_v2("foo__FiPcn2").signature.parameters
    assert len(squangled) == 4 and squangled[-1] == Pointer(Named("char"))

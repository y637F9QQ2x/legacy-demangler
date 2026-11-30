"""GNU v2 (g++ 2.x) demangler."""

from __future__ import annotations

import pytest

import ld_vectors
from legacy_demangler.core.errors import LimitExceeded, ParseError
from legacy_demangler.core.gnu_v2 import demangle_gnu_v2, is_gnu_v2_candidate, parse_gnu_v2
from legacy_demangler.core.model import GNU_V2, KIND_DATA, KIND_FUNCTION, KIND_SPECIAL


@pytest.mark.parametrize("mangled, expected, short", ld_vectors.GNU_V2, ids=[v[0] for v in ld_vectors.GNU_V2])
def test_libiberty_vectors(mangled, expected, short):
    result = parse_gnu_v2(mangled)
    assert result.full == expected
    assert result.name == short
    assert result.scheme == GNU_V2
    assert result.mangled == mangled
    assert demangle_gnu_v2(mangled) == expected


# Constructed cases for code paths the reference selection does not exercise.
# Expected output follows the same rules (libiberty's GNU style).
CONSTRUCTED = [
    ("foo__FA10_i", "foo(int [10])"),
    ("foo__FPA10_i", "foo(int (*)[10])"),
    ("foo__FRA3_c", "foo(char (&)[3])"),
    ("foo__FPO3Bar_i", "foo(int (Bar::*))"),
    ("foo__FPM3BarCFi_v", "foo(void (Bar::*)(int) const)"),
    ("foo__FPM3BarVFi_v", "foo(void (Bar::*)(int) volatile)"),
    ("foo__FPMQ21a1bFi_v", "foo(void (a::b::*)(int))"),
    ("foo__FPMt3Bar1ZiFi_v", "foo(void (Bar<int>::*)(int))"),
    ("foo__Fie", "foo(int,...)"),
    ("foo__Fe", "foo(...)"),
    ("foo__F", "foo(void)"),
    ("foo__FI40", "foo(int64_t)"),
    ("foo__FI_100_", "foo(int256_t)"),
    ("foo__FVi", "foo(int volatile)"),
    ("foo__FuPi", "foo(int *__restrict)"),
    ("foo__FJd", "foo(__complex double)"),
    ("foo__FrwbxSs", "foo(long double, wchar_t, bool, long long, signed short)"),
    ("foo__FCUi", "foo(unsigned int const)"),
    ("bar__S3fooi", "foo::bar(int) static"),
    ("bar__V3foo", "foo::bar(void) volatile"),
    ("bar__CV3foo", "foo::bar(void) const volatile"),
    ("bar__Q_10_1a1b1c1d1e1f1g1h1i1j", "a::b::c::d::e::f::g::h::i::j::bar(void)"),
    ("_._3foo", "foo::~foo(void)"),
    ("__vt_3foo", "foo virtual table"),
    ("_vt$99foo", "foo virtual table"),
    ("__thunk_4__$_7ostream", "virtual function thunk (delta:-4) for ostream::~ostream(void)"),
    ("_GLOBAL_$I$foo__Fi", "global constructors keyed to foo(int)"),
    ("_GLOBAL_.D.bar", "global destructors keyed to bar"),
    ("_GLOBAL_$I$_vt$foo", "global constructors keyed to foo virtual table"),
    ("_imp__foo__Fi", "import stub for foo(int)"),
    ("__imp_foo__Fi", "import stub for foo(int)"),
    ("foo__Ft3Bar1Zc", "foo(Bar<char>)"),
    ("foo__Ft3Bar1b1", "foo(Bar<true>)"),
    ("foo__Ft3Bar1b0", "foo(Bar<false>)"),
    ("foo__Ft3Bar1c97", "foo(Bar<'a'>)"),
    ("foo__Ft3Bar1c10", "foo(Bar<'\\x0a'>)"),
    ("foo__Ft3Bar1cm97", "foo(Bar<-'a'>)"),
    ("foo__Ft3Bar1d1.5e3", "foo(Bar<1.5e3>)"),
    ("foo__Ft3Bar1dm2", "foo(Bar<-2>)"),
    ("foo__Ft3Bar1Pi3baz", "foo(Bar<&baz>)"),
    ("foo__Ft3Bar1Pi0", "foo(Bar<0>)"),
    ("foo__Ft3Bar1Ri7baz__Fi", "foo(Bar<baz(int)>)"),
    ("foo__Ft3Bar1PiQ21a1b", "foo(Bar<a::b>)"),
    ("foo__Ft3Bar1iE1pl2W", "foo(Bar<(1 + 2)>)"),
    ("foo__Ft3Bar1iQ21a1b", "foo(Bar<a::b>)"),
    ("foo__Ft3Bar1i_12_", "foo(Bar<12>)"),
    ("foo__H1Zi_X01_v", "void foo<int>(int)"),
    ("foo__H1Zi_t3Bar1iY01_v", "void Bar<int>::foo<int>()"),
    ("__H1Zi_3Fooi", "Foo::Foo<int>(int)"),
    ("op$plus__3fooRT0", "foo::operator+(foo &)"),
    ("op$assign_plus__3fooRT0", "foo::operator+=(foo &)"),
    ("type$i__3foo", "foo::operator int(void)"),
    ("__op__3foo", "foo::operator (void)"),
    ("__new__3foo", "foo::__new(void)"),
    ("_3foo$", "foo::"),
    ("_t3Foo1Zi$bar", "Foo<int>::bar"),
    ("a__b__Fi", "a__b(int)"),
    ("f__FiT0T1", "f(int, int, int)"),
    ("f__FPiPT0", "f(int *, int **)"),
    ("f__FiPT0PT1PT1", "f(int, int *, int **, int **)"),
    ("f__FiN90", "f(int, int, int, int, int, int, int, int, int, int)"),
    ("f__FiN12_0", "f(int, int, int, int, int, int, int, int, int, int, int, int, int)"),
    ("f__FiiiiiiiiiiiT10_", "f(int, int, int, int, int, int, int, int, int, int, int, int)"),
    # Accepted by the reference grammar as well, so accepted here too.
    ("foo__FA10i", "foo(int [10])"),
    ("foo__FX01", "foo(T0)"),
    ("foo__FFi", "foo( (int))"),
]


@pytest.mark.parametrize("mangled, expected", CONSTRUCTED, ids=[c[0] for c in CONSTRUCTED])
def test_constructed_cases(mangled, expected):
    assert parse_gnu_v2(mangled).full == expected


@pytest.mark.parametrize(
    "mangled, kind",
    [
        ("AddAlignment__9ivTSolverUiP12ivInteractorP7ivTGlue", KIND_FUNCTION),
        ("_3RNG$singleMantissa", KIND_DATA),
        ("_vt$foo", KIND_SPECIAL),
        ("__tfP8sockaddr", KIND_SPECIAL),
        ("__thunk_4__$_7ostream", KIND_SPECIAL),
        ("_GLOBAL_$I$set", KIND_SPECIAL),
        ("_imp__foo__Fi", KIND_SPECIAL),
    ],
)
def test_kinds(mangled, kind):
    assert parse_gnu_v2(mangled).kind == kind


def test_special_names_are_single_components():
    result = parse_gnu_v2("_vt$foo$bar")
    assert result.full == "foo::bar virtual table"
    assert result.components == ("foo::bar virtual table",)


def test_global_constructor_short_name_omits_parameters():
    result = parse_gnu_v2("_GLOBAL_$I$foo__Fi")
    assert result.name == "global constructors keyed to foo"


def test_template_function_short_name_omits_return_type():
    result = parse_gnu_v2("foo__H1Zi_X01_v")
    assert result.full == "void foo<int>(int)"
    assert result.name == "foo<int>"
    assert result.components == ("foo<int>",)


def test_operator_components_are_kept_whole():
    result = parse_gnu_v2("__lt__3fooRT0")
    assert result.components == ("foo", "operator<")
    assert parse_gnu_v2("__cm__3fooRT0").name == "foo::operator,"


INVALID = [
    "foo",
    "foo__",
    "__",
    "___",
    "_",
    "__foo",
    "__not_mangled_either__",
    "foo__Fq",
    "foo__FT5",
    "foo__F3ab",
    "foo__Q",
    "foo__Q0",
    "foo__Q2a",
    "foo__3abcd_",
    "foo__Ft3Bar0",
    "foo__Ft3Bar1zX",
    "foo__Ft3Bar1b2",
    "foo__Ft3Bar1c0",
    "foo__Ft0",
    "foo__FPMi",
    "foo__FM3BarFi",
    "foo__FPM3BarFi",
    "foo__FK0",
    "foo__FB0",
    "foo__FiN9_0",
    "foo__H1Zi",
    "foo__H0_v",
    "foo__FiN",
    "foo__FiT",
    "_vt$5",
    "_3foo",
    "__thunk_x",
    "__thunk_4_",
    "__thunk_4__",
    "__tiq",
    "__tii_",
    "_Q2$a",
    "_3abcd$x",
    ".__Fi",
    # An underscore-prefixed special or operator name read without removing
    # the prefix (libiberty would print "foo::_(int)", "Bar::___thunk_4_foo(void)").
    "___3fooi",
    "___thunk_4_foo__3Bar",
    "___vt__3Foo",
    "___ls__FR7ostreamPCc",
    "___foo__Fv",
    "__GLOBAL_$I$foo__Fv",
    "__GLOBAL_.D.foo__Fv",
    "___GLOBAL_$I$foo__Fv",
]


@pytest.mark.parametrize("mangled", INVALID)
def test_invalid_names_are_rejected(mangled):
    assert demangle_gnu_v2(mangled) is None
    with pytest.raises(ParseError):
        parse_gnu_v2(mangled)


@pytest.mark.parametrize("value", [None, 7, b"\xff", "", " foo__Fi", "foo__Fi\n", "fé__Fi"])
def test_non_string_and_unprintable_input(value):
    assert demangle_gnu_v2(value) is None


def test_bytes_input_is_accepted():
    assert parse_gnu_v2(b"foo__Fi").full == "foo(int)"


def test_candidate_screen():
    assert is_gnu_v2_candidate("foo__Fi")
    assert is_gnu_v2_candidate("_$_3foo")
    assert is_gnu_v2_candidate("_vt$foo")
    assert is_gnu_v2_candidate("_GLOBAL_$I$x")
    assert is_gnu_v2_candidate("_3foo$bar")
    assert not is_gnu_v2_candidate("foo")
    assert not is_gnu_v2_candidate("_3foo")
    assert not is_gnu_v2_candidate("ab")
    assert not is_gnu_v2_candidate("xvtfoo")


def test_deep_nesting_is_bounded():
    deep = "foo__F" + "PF" * 200 + "i" + "_i" * 200
    with pytest.raises(LimitExceeded):
        parse_gnu_v2(deep)


def test_exponential_back_references_are_bounded():
    # Each type repeats the previous one twice inside a function pointer, so the
    # text doubles with every argument; the output cap stops it.
    parts = ["i"]
    for index in range(40):
        ref = f"T{index}" if index < 10 else f"T{index}_"
        parts.append(f"PF{ref}{ref}_v")
    with pytest.raises(LimitExceeded):
        parse_gnu_v2("f__F" + "".join(parts))


def test_huge_repeat_count_is_bounded():
    with pytest.raises(LimitExceeded):
        parse_gnu_v2("f__FiN999999999_0")


def test_long_digit_runs_do_not_overflow():
    assert demangle_gnu_v2("f__F" + "9" * 400 + "abc") is None
    with pytest.raises(LimitExceeded):
        parse_gnu_v2("f__FiN" + "9" * 30 + "_0")


def test_many_separators_are_bounded():
    name = "a" + "__b" * 3000 + "__Fi"
    result = demangle_gnu_v2(name)
    assert result is None or result.endswith("(int)")


def test_identifiers_that_only_look_prefixed_are_kept():
    """Two leading underscores are an ordinary (reserved) identifier or a special name."""
    assert parse_gnu_v2("__foo__Fv").full == "__foo(void)"
    assert parse_gnu_v2("__foo__3Bari").full == "Bar::__foo(int)"
    assert parse_gnu_v2("__ls__FR7ostreamPCc").full == "operator<<(ostream &, char const *)"
    assert parse_gnu_v2("_GLOBAL_$I$foo__Fv").kind == KIND_SPECIAL
    assert parse_gnu_v2("GLOBAL_$I$foo__Fv").full == "GLOBAL_$I$foo(void)"

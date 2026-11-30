"""Metrowerks CodeWarrior demangler."""

from __future__ import annotations

import pytest

import ld_vectors
from legacy_demangler.core.codewarrior import demangle_codewarrior, is_codewarrior_candidate, parse_codewarrior
from legacy_demangler.core.errors import LimitExceeded, ParseError
from legacy_demangler.core.model import CODEWARRIOR, KIND_DATA, KIND_FUNCTION


@pytest.mark.parametrize("mangled, expected, short", ld_vectors.CODEWARRIOR, ids=[v[0][:60] for v in ld_vectors.CODEWARRIOR])
def test_cwdemangle_vectors(mangled, expected, short):
    result = parse_codewarrior(mangled)
    assert result.full == expected
    assert result.name == short
    assert result.scheme == CODEWARRIOR
    assert demangle_codewarrior(mangled) == expected


@pytest.mark.parametrize("mangled", ld_vectors.CODEWARRIOR_INVALID)
def test_cwdemangle_rejections(mangled):
    assert demangle_codewarrior(mangled) is None


# Constructed cases (output format of the reference demangler).
CONSTRUCTED = [
    ("__ct__6CStoneFv", "CStone::CStone()", "CStone::CStone"),
    ("__dt__Q34nw4r2ut7RomFontFv", "nw4r::ut::RomFont::~RomFont()", "nw4r::ut::RomFont::~RomFont"),
    ("__nw__FUl", "operator new(unsigned long)", "operator new"),
    ("__dla__FPv", "operator delete[](void*)", "operator delete[]"),
    ("__vc__5CListFi", "CList::operator[](int)", "CList::operator[]"),
    ("__cl__5CListCFv", "CList::operator()() const", "CList::operator()"),
    ("__as__9CVector3fFRC9CVector3f", "CVector3f::operator=(const CVector3f&)", "CVector3f::operator="),
    ("__opi__5CListCFv", "CList::operator int() const", "CList::operator int"),
    ("sInstance__8CManager", "CManager::sInstance", "CManager::sInstance"),
    ("Update__5CGameFfPCcPUcRVi", "CGame::Update(float, const char*, unsigned char*, volatile int&)", "CGame::Update"),
    ("foo__FSc", "foo(signed char)", "foo"),
    ("foo__Fx", "foo(long long)", "foo"),
    ("foo__FPA4_i", "foo(int(*)[4])", "foo"),
    ("foo__FPFv_v", "foo(void (*)(void))", "foo"),
    ("foo<i,-3>__Fv", "foo<int, -3>()", "foo<int, -3>"),
    ("__ct<i>__5CListFv", "CList::CList<int>()", "CList::CList<int>"),
    ("__unk__5CListFv", "CList::__unk()", "CList::__unk"),
    ("__unk<i>__5CListFv", "CList::__unk<int>()", "CList::__unk<int>"),
    ("foo__F_v", "void foo()", "foo"),
    ("foo__5CListFe", "CList::foo(...)", "CList::foo"),
]


@pytest.mark.parametrize("mangled, expected, short", CONSTRUCTED, ids=[c[0] for c in CONSTRUCTED])
def test_constructed_cases(mangled, expected, short):
    result = parse_codewarrior(mangled)
    assert result.full == expected
    assert result.name == short


def test_kinds():
    assert parse_codewarrior("__dt__6CActorFv").kind == KIND_FUNCTION
    assert parse_codewarrior("sInstance__8CManager").kind == KIND_DATA
    assert parse_codewarrior("__vt__40TObjOwnerDerivedFromIObj<12CStringTable>").kind == KIND_DATA


def test_local_static_short_names():
    result = parse_codewarrior("@LOCAL@GetAnmPlayPolicy__Q24nw4r3g3dFQ34nw4r3g3d9AnmPolicy@policyTable")
    assert result.name == "nw4r::g3d::GetAnmPlayPolicy::policyTable"
    assert result.components == ("nw4r", "g3d", "GetAnmPlayPolicy", "policyTable")


def test_template_components():
    result = parse_codewarrior(
        "mNull__Q24rstl66basic_string<w,Q24rstl14char_traits<w>,Q24rstl17rmemory_allocator>"
    )
    assert result.components == (
        "rstl",
        "basic_string<wchar_t, rstl::char_traits<wchar_t>, rstl::rmemory_allocator>",
        "mNull",
    )


INVALID = [
    "cfunction",
    "foo__",
    "foo__Q",
    "foo__Q9",
    "foo__Qx3abc",
    "foo__99abc",
    "foo__3abFv",
    "foo__Fq",
    "foo__FA4i",
    "foo__FAi",
    "foo__FPF",
    "foo__FFv_v",
    "foo__FMi",
    "foo__FUlFv",
    "foo__FM3BarFv_v",
    "foo__FM3BarFPCvPCvi",
    "foo__5CListX",
    "foo__Fi_",
    "foo__Fi_q",
    "foo<i__Fv",
    "foo>i<__Fv",
    "foo>__Fv",
    "foo$x__Fv",
    "foo$bar$baz__Fv",
    "@GUARD@noat",
    "__opq__3FooFv",
    "__dt__6CActorFv_",
    "foo__F-",
    "foo__F" + "9" * 30,
    "foo<-x>__Fv",
    # An underscore-prefixed special or operator name read without removing
    # the prefix ("Foo::___ct()", "Foo::___vt"): only valid once it is removed.
    "___ct__3FooFv",
    "___dt__3FooFv",
    "___vt__3Foo",
    "___opi__3FooFv",
    "___ls__FR7ostreamPCc",
    "___thunk_4_foo__3Bar",
    "___sinit_foo_cpp",
]


@pytest.mark.parametrize("mangled", INVALID)
def test_invalid_names_are_rejected(mangled):
    assert demangle_codewarrior(mangled) is None
    with pytest.raises(ParseError):
        parse_codewarrior(mangled)


@pytest.mark.parametrize("value", [None, 3.5, "", "foo__Fi\t", "föo__Fi", b"\x80__Fi"])
def test_bad_input_types(value):
    assert demangle_codewarrior(value) is None


def test_candidate_screen():
    assert is_codewarrior_candidate("__dt__6CActorFv")
    assert not is_codewarrior_candidate("cfunction")


def test_deep_template_nesting_is_bounded():
    inner = "i"
    for _ in range(80):
        inner = f"{len('T<' + inner + '>')}T<{inner}>"
    with pytest.raises(LimitExceeded):
        parse_codewarrior(f"foo__F{inner}")


def test_deep_pointer_chain_is_fine():
    # Qualifier chains are not recursive, so long ones are accepted.
    result = parse_codewarrior("foo__F" + "P" * 500 + "i")
    assert result.full == "foo(int" + "*" * 500 + ")"


def test_deep_function_pointer_nesting_is_bounded():
    with pytest.raises(LimitExceeded):
        parse_codewarrior("foo__F" + "PF" * 200 + "v" + "_v" * 200)

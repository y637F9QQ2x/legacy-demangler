"""Metrowerks CodeWarrior demangler."""

from __future__ import annotations

import os
import random
import time

import pytest

import ld_vectors
from legacy_demangler.core import codewarrior
from legacy_demangler.core.codewarrior import (
    MAX_QUALIFIERS,
    demangle_codewarrior,
    is_codewarrior_candidate,
    parse_codewarrior,
)
from legacy_demangler.core.declarator import Chain
from legacy_demangler.core.errors import LimitExceeded, ParseError
from legacy_demangler.core.model import CODEWARRIOR, KIND_DATA, KIND_FUNCTION

#: Wall-clock bounds are opt-in (``LEGACY_DEMANGLER_PERF=1``); the default gate only catches algorithmic blowups.
PERF = os.environ.get("LEGACY_DEMANGLER_PERF") == "1"
GATE_SECONDS = 30.0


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


def test_qualifier_runs_are_capped():
    assert MAX_QUALIFIERS == 1_024
    accepted = parse_codewarrior("foo__F" + "P" * MAX_QUALIFIERS + "i")
    assert accepted.full == "foo(int" + "*" * MAX_QUALIFIERS + ")"
    for run in ("P" * (MAX_QUALIFIERS + 1), "R" * (MAX_QUALIFIERS + 1), "C" * (MAX_QUALIFIERS + 1), "PC" * 513):
        with pytest.raises(LimitExceeded):
            parse_codewarrior("foo__F" + run + "i")
        assert demangle_codewarrior("foo__F" + run + "i") is None


def test_long_qualifier_runs_are_rejected_quickly():
    # 16 KiB of pointer codes: about a third of a second each before the cap (the text and chain were rebuilt per code).
    names = ["f__F" + "P" * 16_350 + "i_v", "f<" + "R" * 16_000 + "i>__Fv", "f__F" + ("P" * 1_024 + "i") * 15]
    start = time.perf_counter()
    for name in names[:2]:
        with pytest.raises(LimitExceeded):
            parse_codewarrior(name)
    assert parse_codewarrior(names[2]).full.count("*") == 15 * 1_024  # long but legal: built in linear time
    elapsed = time.perf_counter() - start
    if PERF:
        assert elapsed < 0.1


def _reference_qualifiers(text):
    """The qualifier reader as it was before the cap: one string and one chain rebuilt per code."""
    pre = ""
    post = ""
    index = 0
    chain = Chain()
    sign = ""
    for char in text:
        if char in "PR":
            token = "*" if char == "P" else "&"
            post = (token if not pre else token + " " + pre.rstrip()) + post
            pre = ""
            chain = chain.pointer(token)
        elif char in "CV":
            word = "const" if char == "C" else "volatile"
            pre += word + " "
            chain = chain.qualify(word)
        elif char in "US":
            sign = "unsigned" if char == "U" else "signed"
            pre += sign + " "
        else:
            break
        index += 1
    return pre, post.rstrip(), text[index:], chain, sign


def test_qualifier_reader_matches_the_reference():
    rng = random.Random(0x51D)
    samples = ["", "i", "Pi", "PCc", "CPc", "RCPVUi", "SCc", "PRPRi", "CVCVPi", "UUSc"]
    for _ in range(2_000):
        samples.append("".join(rng.choice("PRCVUSPPi9Q") for _ in range(rng.randrange(1, 60))))
    for text in samples:
        assert codewarrior._parse_qualifiers(text) == _reference_qualifiers(text), text


def test_malformed_parameter_and_template_lists_are_rejected():
    # cwdemangle prints these as empty arguments or drops characters; they are not valid names.
    for name in ("f__FiP_v", "f__FP_v", "f__FiC_v", "f__FiA3__v", "x__8Foo<iii>Fv", "x__11Foo<P_P_P_>Fv", "x__6Foo<_>Fv"):
        with pytest.raises(ParseError):
            parse_codewarrior(name)
        assert demangle_codewarrior(name) is None, name
    # Valid lists are unchanged.
    assert parse_codewarrior("f__F_v").full == "void f()"
    assert parse_codewarrior("f__FPCcPi_v").full == "void f(const char*, int*)"
    assert parse_codewarrior("x__8Foo<i,c>Fv").full == "Foo<int, char>::x()"
    assert parse_codewarrior("x__9Foo<3,-1>Fv").full == "Foo<3, -1>::x()"


@pytest.mark.parametrize(
    "name",
    [
        "foo__9Bar<i>xyzFv",  # text after the template argument list of a class name
        "foo__7Bar<i>xFv",
        "foo<i>x__3BarFv",  # ... of a function name
        "foo__3BarF9Baz<i>xyz",  # ... of a parameter's class name
    ],
)
def test_text_after_the_template_arguments_is_rejected(name):
    with pytest.raises(ParseError):
        parse_codewarrior(name)


def test_template_arguments_that_end_the_name_still_demangle():
    assert parse_codewarrior("foo<i>__3BarFv").full == "Bar::foo<int>()"
    assert parse_codewarrior("foo__24single_ptr<10CModelData>Fv").full == "single_ptr<CModelData>::foo()"


@pytest.mark.parametrize(
    "name",
    [
        "foo__0Fv",  # zero-length class name
        "foo__3BarFi0i",  # zero-length parameter type name
        "foo__Q03BarFv",  # Q0: a qualified name of no components
        "foo__Q20Q3BarFv",
    ],
)
def test_empty_names_are_rejected(name):
    with pytest.raises(ParseError):
        parse_codewarrior(name)


def test_one_component_qualified_names_still_demangle():
    assert parse_codewarrior("foo__Q13BarFv").full == "Bar::foo()"
    assert parse_codewarrior("foo__Q23Bar3BazFv").full == "Bar::Baz::foo()"

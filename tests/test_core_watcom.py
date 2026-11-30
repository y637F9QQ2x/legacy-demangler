"""Watcom C++ demangler."""

from __future__ import annotations

import pytest

import ld_vectors
from legacy_demangler.core.errors import LimitExceeded, ParseError
from legacy_demangler.core.model import KIND_DATA, KIND_FUNCTION, WATCOM
from legacy_demangler.core.watcom import demangle_watcom, is_watcom_candidate, parse_watcom


@pytest.mark.parametrize("mangled, expected, basename, short", ld_vectors.WATCOM, ids=[v[0][:60] for v in ld_vectors.WATCOM])
def test_open_watcom_vectors(mangled, expected, basename, short):
    result = parse_watcom(mangled)
    assert result.full == expected
    assert result.name == short
    # The short name is the qualified form of Watcom's own base name.
    assert result.name.endswith(basename)
    assert result.scheme == WATCOM
    assert demangle_watcom(mangled) == expected


CONSTRUCTED = [
    # Open Watcom 2 writes $W object lengths with three base-36 digits.
    ("W?$Wvm007:H$$:E$$nx[]ui", "int unsigned const __near __vmtbl[]", "__vmtbl"),
    ("W?$ct:Foo$n()_", "__near Foo::Foo()", "Foo::Foo"),
    ("W?$dt:Foo$f()_", "__far Foo::~Foo()", "Foo::~Foo"),
    ("W?foo$f(i)v", "void __far foo( int )", "foo"),
    ("W?x$hi", "int __huge x", "x"),
    ("W?x$gi", "int __far16 x", "x"),
    ("W?$RA:S$n(rn$S$$)q", "bool __near S::operator ==( S __near & )", "S::operator =="),
    ("W?$AA:S$n(rnx$S$$)rn$S$$", "S __near & __near S::operator =( S const __near & )", "S::operator ="),
    ("W?$OP:S$n()v", "void __near S::operator ()()", "S::operator ()"),
    ("W?x$n[10]i", "int __near x[10]", "x"),
    ("W?x$n[0]i", "int __near x[]", "x"),
    ("W?x$n[2][3]pnc", "char signed __near * __near x[2][3]", "x"),
    ("W?foo$:S$n.y()v", "void __near S::foo() volatile", "S::foo"),
    ("W?foo$:S$n.xy()v", "void __near S::foo() const volatile", "S::foo"),
    ("W?f$n(twq)v", "void __near f( long double, wchar_t, bool )", "f"),
    ("W?f$n(ie)v", "void __near f( int, ... )", "f"),
    ("W?f$n(uxa)v", "void __near f( char const unsigned )", "f"),
    ("W?f$n(xuc)v", "void __near f( char unsigned const )", "f"),
    ("T?abcdfoo$n()v", "void __near foo()", "foo"),
    (".PREFIX_DATA.W?a$ni", "int __near a", "a"),
    ("__IMP_W?a$ni", "int __near a", "a"),
    ("W?a$:B$:C$ni", "int __near C::B::a", "C::B::a"),
    ("W?a$:B$::0bzni", "int __near B<11>::a", "B<11>::a"),
    ("W?a$:B$::ni", "int __near B<>::a", "B<>::a"),
    ("W?a$n(m$S$$n(i)v)v", "void __near a( void (__near S::*)( int ))", "a"),
    ("W?a$n(pm$S$$n(i)v)v", "void __near a( void (__near S::* *)( int ))", "a"),
    ("W?$CV:S$n()pna", "__near S::operator char __near * ()", "S::operator char __near *"),
    ("W?f$n($$TE$$)v", "void __near f( __anonymous_enum )", "f"),
    ("W?x$:0ni", "int __near x::x", "x::x"),
]


@pytest.mark.parametrize("mangled, expected, short", CONSTRUCTED, ids=[c[0] for c in CONSTRUCTED])
def test_constructed_cases(mangled, expected, short):
    result = parse_watcom(mangled)
    assert result.full == expected
    assert result.name == short


def test_kinds():
    assert parse_watcom("W?foo$n(iuipua)v").kind == KIND_FUNCTION
    assert parse_watcom("W?foo$:S$n.x(ua)i").kind == KIND_FUNCTION
    assert parse_watcom("W?a$ni").kind == KIND_DATA
    assert parse_watcom("W?pff$npn(db)ua").kind == KIND_DATA  # a pointer to a function is data


def test_components():
    result = parse_watcom("W?dummy$:Stack$::1ni0az?ok$n()v:xyz$::1nin()v")
    assert result.components == ("xyz<int __near >", "Stack<int __near,10,void __near ok()>", "dummy")


INVALID = [
    "W?",
    "W?a",
    "W?a$",
    "W?a$n",
    "W?a$n(",
    "W?a$n(i",
    "W?a$nk",
    "W?a$n$Foo",
    "W?$XX$ni",
    "W?$C",
    "W?$CXn()v",
    "W?$DXn()v",
    "W?$NXn()v",
    "W?$OZn()v",
    "W?$RGn()v",
    "W?$ALn()v",
    "W?$TXn()v",
    "W?$TEabc",
    "W?$Wvm",
    "W?$WvmZZZ$ni",
    "W?9$ni",
    "W?$CT$n()_",
    "W?a$:$Wvm99$ni",
    "W?a$n0",
    "W?a$nj",
    "W?a$njx",
    "W?a$njlzz",
    "W?a$njf",
    "W?a$n.j()v",
    "W?a$n.x",
    "W?a$n[1i",
    "W?x$ni$",
    "w?a$ni",
    "X?a$ni",
    "T?ab",
    "W?a$:?b$n()v::1ni$ni",
    "W?a$:B$::0Zni",
    "W?a$:B$::0bni",
    "W?a$n(i]v",
    "W?a$nm$S",
    "W?a$nm$S$",
    "W?a$n$S$:",
]


@pytest.mark.parametrize("mangled", INVALID)
def test_invalid_names_are_rejected(mangled):
    assert demangle_watcom(mangled) is None
    with pytest.raises(ParseError):
        parse_watcom(mangled)


@pytest.mark.parametrize("value", [None, 1, "", "W?a$n i", "W?ä$ni"])
def test_bad_input(value):
    assert demangle_watcom(value) is None


def test_candidate_screen():
    assert is_watcom_candidate("W?a$ni")
    assert is_watcom_candidate("__imp_W?a$ni")
    assert is_watcom_candidate("T?abcdfoo$n()v")
    assert not is_watcom_candidate("W?")
    assert not is_watcom_candidate("foo")
    assert not is_watcom_candidate("T?abc")


def test_two_digit_lengths_take_precedence():
    # "01" (two digits) skips one character; three digits would read "012".
    assert parse_watcom("W?$Wqq012$i").full == "int __internal"


def test_deep_pointer_nesting_is_bounded():
    with pytest.raises(LimitExceeded):
        parse_watcom("W?a$n" + "pn" * 200 + "i")


def test_deep_embedded_names_are_bounded():
    with pytest.raises(LimitExceeded):
        parse_watcom("W?a$" + ":?b$" * 100 + "ni" + "n()v" * 100)


def test_long_template_values_are_bounded():
    with pytest.raises(LimitExceeded):
        parse_watcom("W?a$:B$::0" + "v" * 40 + "z$ni")


def test_replicated_names_are_capped_at_ten():
    names = "".join(f":n{index}$" for index in range(12))
    result = parse_watcom(f"W?a${names}n(${'9'}$)v")
    assert result.full.endswith("( n8 )")

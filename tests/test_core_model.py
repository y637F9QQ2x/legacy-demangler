"""Result model and qualified-name splitting."""

from __future__ import annotations

import dataclasses

import pytest

from legacy_demangler.core.model import (
    KIND_DATA,
    KIND_SPECIAL,
    SCHEME_TITLES,
    SCHEMES,
    Demangled,
    split_qualified,
)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("foo", ("foo",)),
        ("a::b::c", ("a", "b", "c")),
        ("vector<std::pair<int, int>>::size", ("vector<std::pair<int, int>>", "size")),
        ("foo::operator<", ("foo", "operator<")),
        ("foo::operator<<=", ("foo", "operator<<=")),
        ("foo::operator()", ("foo", "operator()")),
        ("foo::operator>", ("foo", "operator>")),
        ("foo::operator, ", ("foo", "operator, ")),
        ("T<a>::operator->*", ("T<a>", "operator->*")),
        ("operator new", ("operator new",)),
        ("foo::operatorX::bar", ("foo", "operatorX", "bar")),
        ("void __near foo()::.1::a", ("void __near foo()", ".1", "a")),
        ("{anonymous}::app_instance", ("{anonymous}", "app_instance")),
        ("a::::b", ("a", "b")),
        ("x>::y", ("x>", "y")),
        ("", ()),
    ],
)
def test_split_qualified(name, expected):
    assert split_qualified(name) == expected


def test_split_with_other_separator():
    assert split_qualified("System.TObject.Free", ".") == ("System", "TObject", "Free")
    assert split_qualified("System.TObject.Free", "") == ("System.TObject.Free",)
    assert split_qualified("::", "::") == ("::",)


def test_demangled_properties():
    result = Demangled("codewarrior", "bar__3fooFv", "foo::bar()", "foo::bar")
    assert result.components == ("foo", "bar")
    assert result.title == "CodeWarrior"
    special = Demangled("codewarrior", "__vt__Q21a1b", "a::b virtual table", "a::b virtual table", KIND_SPECIAL)
    assert special.components == ("a::b virtual table",)
    delphi = Demangled("delphi", "@A@b", "A.b", "A.b", KIND_DATA, ".")
    assert delphi.components == ("A", "b")
    assert Demangled("other", "x", "x", "x").title == "other"
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.full = "x"  # type: ignore[misc]


def test_scheme_titles_cover_all_schemes():
    assert set(SCHEME_TITLES) == set(SCHEMES)
    assert SCHEMES == ("codewarrior", "borland", "delphi")


def test_retired_schemes_are_only_known_to_old_records():
    from legacy_demangler.core.model import RETIRED_SCHEMES

    assert RETIRED_SCHEMES == ("watcom", "gnu_v2")
    assert not set(RETIRED_SCHEMES) & set(SCHEMES)
    assert not set(RETIRED_SCHEMES) & set(SCHEME_TITLES)

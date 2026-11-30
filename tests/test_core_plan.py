"""Whole-binary resolution of ambiguous names."""

from __future__ import annotations

import pytest

from legacy_demangler.core.errors import Cancelled
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI, GNU_V2, WATCOM
from legacy_demangler.core.options import Options
from legacy_demangler.core.plan import demangle_one, resolve

GNU_BINARY = ["bar__3fooi", "_$_3foo", "__3fooi", "get__2T1", "foo__Fi", "main", "foo__Fi"]
CW_BINARY = ["__vt__40TObjOwnerDerivedFromIObj<12CStringTable>", "get__2T1", "__dt__6CActorFv", "printf"]


def test_gnu_binary_votes_for_gnu_v2():
    plan = resolve(GNU_BINARY)
    assert plan.examined == 6
    assert plan.preferences["cfront"] == GNU_V2
    assert plan.results["get__2T1"].full == "T1::get(void)"
    assert plan.results["foo__Fi"].scheme == GNU_V2
    assert "main" not in plan.results
    assert len(plan) == 5


def test_codewarrior_binary_votes_for_codewarrior():
    plan = resolve(CW_BINARY)
    assert plan.preferences["cfront"] == CODEWARRIOR
    assert plan.results["get__2T1"].full == "T1::get"
    assert plan.results["__dt__6CActorFv"].full == "CActor::~CActor()"


def test_borland_style_choice():
    names = ["@Classes@TList@Add$qqrpv", "@System@@LStrAsg$qqrpvpxv", "@Forms@Application"]
    plan = resolve(names)
    assert plan.preferences["borland"] == DELPHI
    assert plan.results["@Forms@Application"].full == "Forms.Application"
    assert plan.results["@Classes@TList@Add$qqrpv"].full == "Classes.TList.Add(Pointer)"
    plan = resolve(names, Options(borland_style=BORLAND))
    assert plan.results["@Classes@TList@Add$qqrpv"].full == "__fastcall Classes::TList::Add(void *)"


def test_cpp_builder_binaries_get_cpp_signatures():
    # C++Builder programs link Delphi-compiled units (linker procedures), but their own
    # C++ names (__cdecl methods, type descriptors) decide.
    names = ["@Classes@TList@Add$qqrpv", "@System@@LStrAsg$qqrpvpxv", "@xmsg@raise$qv", "@$xt$4TFoo"]
    plan = resolve(names)
    assert plan.preferences["borland"] == BORLAND
    plan = resolve(["@Unit1@TForm1@Button1Click$qqrp14System@TObject", "@System@@LStrAsg$qqrpvpxv", "___CPPdebugHook"])
    assert plan.preferences["borland"] == BORLAND
    assert plan.results["@Unit1@TForm1@Button1Click$qqrp14System@TObject"].full == (
        "__fastcall Unit1::TForm1::Button1Click(System::TObject *)"
    )
    # Without the C++Builder runtime the same names are read as Delphi code.
    plan = resolve(["@Unit1@TForm1@Button1Click$qqrp14System@TObject", "@System@@LStrAsg$qqrpvpxv"])
    assert plan.preferences["borland"] == DELPHI


def test_parsing_flags_reach_the_parsers():
    plan = resolve(["_bar__3fooi", "_get__2T1"], Options(leading_underscore="strip").for_platform(None))
    assert plan.results["_bar__3fooi"].full == "foo::bar(int)"
    assert plan.results["_get__2T1"].full == "T1::get(void)"
    plan = resolve(["fn__F2"], Options(mw_extensions=True))
    assert plan.results["fn__F2"].full == "fn(__vec2x32float__)"


def test_disabled_schemes_are_ignored():
    plan = resolve(GNU_BINARY + ["W?a$ni"], Options(schemes=(WATCOM,)))
    assert set(plan.results) == {"W?a$ni"}


def test_progress_and_cancellation():
    calls = []
    resolve(["foo__Fi"] * 3 + ["x"], progress=lambda done, total: calls.append((done, total)))
    assert calls[0] == (0, 2) and calls[-1] == (2, 2)
    with pytest.raises(Cancelled):
        resolve(["foo__Fi"], cancelled=lambda: True)
    assert resolve([], progress=lambda done, total: calls.append((done, total))).results == {}


def test_non_strings_are_skipped():
    assert resolve([None, 5, "foo__Fi"]).examined == 1  # type: ignore[list-item]


def test_demangle_one():
    assert demangle_one("get__2T1").scheme == CODEWARRIOR
    assert demangle_one("get__2T1", Options(cfront_preference=GNU_V2)).full == "T1::get(void)"
    assert demangle_one("main") is None


# ------------------------------------------------------- classes and surveys

DELPHI_XE2 = [
    "@System@Classes@TList@$bctr$qqrv",
    "@System@Classes@TList@Add$qqrpv",
    "@System@Sysutils@IntToStr$qqri",
    "@System@@LStrAsg$qqrpvpxv",
]


def test_methods_of_proven_classes_get_self_and_unit_routines_do_not():
    plan = resolve(DELPHI_XE2)
    assert plan.classes == {"System::Classes::TList"}
    assert plan.voted == {"borland": DELPHI}
    method = plan.results["@System@Classes@TList@Add$qqrpv"].signature
    assert method.member is True and method.owner == "System::Classes::TList"
    routine = plan.results["@System@Sysutils@IntToStr$qqri"].signature
    assert routine.member is None and routine.owner is None
    # Without the constructor nothing proves TList is a class.
    alone = resolve(DELPHI_XE2[1:])
    assert alone.classes == frozenset()
    assert alone.results["@System@Classes@TList@Add$qqrpv"].signature.member is None


def test_survey_matches_resolve():
    from legacy_demangler.core.plan import survey

    names = GNU_BINARY + DELPHI_XE2 + ["___CPPdebugHook"]
    found = survey(names)
    plan = resolve(names)
    assert dict(found.voted) == dict(plan.voted) == {"cfront": GNU_V2, "borland": BORLAND}  # the runtime name
    assert found.classes == plan.classes == {"System::Classes::TList"}
    assert found.examined == plan.examined
    with pytest.raises(Cancelled):
        survey(names, cancelled=lambda: True)
    assert survey([]).voted == {}

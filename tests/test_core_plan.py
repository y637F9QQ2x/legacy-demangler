"""Whole-binary resolution of names (Borland C++ or Delphi renderings, proven classes)."""

from __future__ import annotations

import pytest

from legacy_demangler.core.errors import Cancelled
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI
from legacy_demangler.core.options import Options
from legacy_demangler.core.plan import demangle_one, resolve

CW_BINARY = ["__vt__40TObjOwnerDerivedFromIObj<12CStringTable>", "get__2T1", "__dt__6CActorFv", "printf", "bar__3fooFi",
             "foo__Fi", "foo__Fi"]


def test_codewarrior_binary():
    plan = resolve(CW_BINARY)
    assert plan.examined == 6
    assert plan.preferences == {} and plan.voted == {}  # nothing to choose between
    assert plan.results["get__2T1"].full == "T1::get"
    assert plan.results["__dt__6CActorFv"].full == "CActor::~CActor()"
    assert plan.results["foo__Fi"].scheme == CODEWARRIOR
    assert "printf" not in plan.results
    assert len(plan) == 5


def test_names_of_the_removed_schemes_are_left_alone():
    plan = resolve(["bar__3fooi", "_$_3foo", "W?a$ni", "foo__Fi"])
    assert set(plan.results) == {"foo__Fi"}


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
    names = ["@Classes@TList@Add$qqrpv", "@System@@LStrAsg$qqrpvpxv", "@note@raise$qv", "@$xt$4TFoo"]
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
    plan = resolve(["_bar__3fooFi", "_get__2T1"], Options(leading_underscore="strip").for_platform(None))
    assert plan.results["_bar__3fooFi"].full == "foo::bar(int)"
    assert plan.results["_get__2T1"].full == "T1::get"
    plan = resolve(["fn__F2"], Options(mw_extensions=True))
    assert plan.results["fn__F2"].full == "fn(__vec2x32float__)"


def test_disabled_schemes_are_ignored():
    plan = resolve(CW_BINARY + ["@Forms@Application"], Options(schemes=(DELPHI,)))
    assert set(plan.results) == {"@Forms@Application"}
    assert resolve(CW_BINARY, Options(schemes=())).results == {}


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
    assert demangle_one("@Classes@TList@Add$qqrpv").scheme == DELPHI
    assert demangle_one("@Classes@TList@Add$qqrpv", Options(borland_style=BORLAND)).scheme == BORLAND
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

    names = CW_BINARY + DELPHI_XE2 + ["___CPPdebugHook"]
    found = survey(names)
    plan = resolve(names)
    assert dict(found.voted) == dict(plan.voted) == {"borland": BORLAND}  # the runtime name
    assert found.classes == plan.classes == {"System::Classes::TList"}
    assert found.examined == plan.examined
    with pytest.raises(Cancelled):
        survey(names, cancelled=lambda: True)
    assert survey([]).voted == {}


# ------------------------------------------------------- names no rendering can write


def test_a_name_too_long_to_render_does_not_stop_the_others():
    amplified = "@f$q" + "pqpqpqpqpqpqit1t1t1$vt1t1t1$vt1t1t1$vt1t1t1$vt1t1t1$vt1t1t1$v" + "t1" * 3
    plan = resolve(["bar__3fooFi", amplified])
    assert list(plan.results) == ["bar__3fooFi"]
    assert plan.examined == 2


def test_parse_errors_of_one_name_are_contained(monkeypatch):
    import legacy_demangler.core.plan as plan_module
    from legacy_demangler.core.errors import LimitExceeded

    real = plan_module.candidates_for

    def failing(name, options):
        if name == "boom__Fi":
            raise LimitExceeded("demangled name is too long")
        return real(name, options)

    monkeypatch.setattr(plan_module, "candidates_for", failing)
    plan = resolve(["bar__3fooFi", "boom__Fi", "__dt__3fooFv"])
    assert set(plan.results) == {"bar__3fooFi", "__dt__3fooFv"}

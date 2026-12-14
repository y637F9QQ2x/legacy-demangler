"""The type builder, signatures, votes and the type record in the stored state."""

from __future__ import annotations

import json

import pytest

from legacy_demangler.core.declarator import (
    Array,
    Chain,
    Function,
    MemberPointer,
    Named,
    Pointer,
    join_cv,
    render,
)
from legacy_demangler.core.detector import VoteTally, candidates, plausible_for_automatic
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI, Demangled, Signature
from legacy_demangler.core.state import AppliedName, dumps, loads

INT = Named("int")


# ------------------------------------------------------------------- the builder


def test_chain_reads_prefix_codes():
    # PCc: pointer to const char; CPc: const pointer to char.
    assert Chain().pointer().qualify("const").finish(Named("char")) == Pointer(Named("char", "const"))
    assert Chain().qualify("const").pointer().finish(Named("char")) == Pointer(Named("char"), cv="const")
    assert Chain().pointer("&").array("4").finish(INT) == Pointer(Array(INT, "4"), "&")
    assert Chain().qualify("const").array("4").finish(INT) == Array(Named("int", "const"), "4")
    assert Chain().pointer().function((INT,)).finish(Named("void")) == Pointer(Function((INT,), Named("void")))
    assert Chain().member_pointer("Foo").function(()).finish(INT) == MemberPointer("Foo", Function((), INT))
    assert Chain().finish(INT) == INT
    assert not Chain() and Chain().qualify("const") and Chain().pointer()


def test_chain_of_pointers_is_the_chain_of_pointer_calls():
    step_by_step = Chain().qualify("const").pointer().pointer("&").qualify("volatile")
    assert Chain.of_pointers([("*", "const"), ("&", "")], "volatile") == step_by_step
    assert Chain.of_pointers([]) == Chain()
    assert Chain.of_pointers([("*", "")]).finish(INT) == Pointer(INT)


def test_chain_qualifies_any_base():
    assert Chain().qualify("volatile").finish(Pointer(INT)) == Pointer(INT, cv="volatile")
    assert Chain().qualify("const").finish(MemberPointer("A", INT)) == MemberPointer("A", INT, "const")
    assert Chain().qualify("const").finish(Array(INT, "2")) == Array(Named("int", "const"), "2")
    function = Function((), INT)
    assert Chain().qualify("const").finish(function) == function
    assert Chain().qualify("const").finish(Named("Foo", "volatile", ("x",))) == Named("Foo", "const volatile", ("x",))


def test_pop_pointer():
    assert Chain().pointer().pop_pointer() == Chain()
    assert Chain().pointer("&").pop_pointer() is None
    assert Chain().pop_pointer() is None
    assert Chain().pointer().qualify("const").pop_pointer() is None


def test_join_cv():
    assert join_cv("volatile", "const") == "const volatile"
    assert join_cv("const", "const", "") == "const"
    assert join_cv("__restrict", "zzz const") == "const __restrict zzz"


def test_render_function_conventions():
    fastcall = Function((Pointer(Named("void")),), Named("void"), "__fastcall")
    assert render(Pointer(fastcall)) == "void (__fastcall *)(void *)"
    assert render(MemberPointer("Foo", fastcall)) == "void (__fastcall Foo::*)(void *)"
    assert render(fastcall) == "void __fastcall(void *)"
    assert render(Function((), None, "__stdcall")) == "__stdcall()"
    assert render(Pointer(Pointer(fastcall))) == "void (__fastcall **)(void *)"


# ------------------------------------------------------------------- signatures


def test_signature_defaults_and_equality():
    signature = Signature()
    assert signature.parameters == () and signature.member is False and signature.variable is None
    # The signature does not take part in comparisons of results.
    a = Demangled(CODEWARRIOR, "x", "x", "x", signature=Signature(parameters=(INT,)))
    b = Demangled(CODEWARRIOR, "x", "x", "x", signature=None)
    assert a == b


def test_every_scheme_describes_its_types():
    for name in ("bar__3fooCFi", "foo<i>__Fi_v", "@Foo@bar$qi", "foo__3BarFi"):
        for result in candidates(name):
            assert result.signature is not None, (name, result.scheme)
            assert INT in result.signature.parameters


# ------------------------------------------------------------------------ votes


def test_vote_tally_grows_name_by_name():
    tally = VoteTally()
    assert tally.preferences() == {}
    # CodeWarrior names have nothing to choose between: they never vote.
    tally.add(candidates("foo__Fi"))
    tally.add(candidates("GetSfxHandle__6CActorCFv"))
    tally.add(candidates("__dt__6CActorFv"))
    assert tally.preferences() == {}
    tally.add([])
    tally.add(candidates("@System@@LStrAsg$qqrpvpxv"))
    assert tally.preferences()["borland"] == DELPHI
    tally.add_name("printf")
    assert tally.preferences()["borland"] == DELPHI
    tally.add_name("___CPPdebugHook")
    assert tally.preferences()["borland"] == BORLAND


def test_cpp_evidence_needs_a_fifth_of_the_evidence():
    tally = VoteTally()
    for _ in range(5):
        tally.add(candidates("@System@@LStrAsg$qqrpvpxv"))
    tally.add(candidates("@note@raise$qv"))
    assert tally.preferences()["borland"] == DELPHI
    tally.add(candidates("@$xt$4TFoo"))
    assert tally.preferences()["borland"] == BORLAND


@pytest.mark.parametrize(
    "name, expected",
    [
        ("bar__3fooFi", True),
        ("get__2T1", True),
        ("foo__Fi", True),
        ("__ct__3FooFv", True),
        ("__vt__3Foo", True),
        ("@4@foo__3BarFv", True),
        ("xyz__1a", False),
        ("x__1y", False),
        ("@Foo@bar$qv", True),
    ],
)
def test_plausible_for_automatic(name, expected):
    found = candidates(name)
    assert found
    assert all(plausible_for_automatic(result) is expected for result in found)


def test_single_component_cfront_names_need_a_function_marker():
    result = Demangled(CODEWARRIOR, "x__y", "x", "x")
    assert plausible_for_automatic(result) is False


# ---------------------------------------------------------------- state record


def test_applied_types_round_trip():
    entry = AppliedName(0x1000, "bar__3fooCFi", "foo::bar", "foo::bar(int) const", "codewarrior", None, ("function", "void (int)"))
    text = dumps([entry])
    assert json.loads(text)["applied"][0][6] == ["function", "void (int)"]
    assert loads(text) == [entry]


@pytest.mark.parametrize(
    "extra",
    [["function"], ["code", "x"], ["data", ""], ["data", 5], "data", ["data", "x" * 70000]],
)
def test_malformed_applied_types_drop_the_entry(extra):
    value = [0x1000, "a", "b", "c", "codewarrior", None, extra]
    text = json.dumps({"version": 1, "applied": [value, [0x2000, "a", "b", "c", "codewarrior", None]]})
    assert [entry.address for entry in loads(text)] == [0x2000]


@pytest.mark.parametrize(
    "name, scheme",
    [
        ("@note@$bctr$qv", BORLAND),
        ("@note@$bdtr$qv", BORLAND),
        ("@System@TObject@$bctr$qqrv", DELPHI),
        ("__ct__6CStoneFv", CODEWARRIOR),
        ("__dt__6CActorFv", CODEWARRIOR),
        ("__ct__Q23foo3barFv", CODEWARRIOR),
    ],
)
def test_constructors_and_destructors_have_hidden_arguments(name, scheme):
    (result,) = [result for result in candidates(name) if result.scheme == scheme]
    assert result.signature.hidden_arguments is True
    assert result.signature.member is True


def test_ordinary_functions_have_no_hidden_arguments():
    for name in ("bar__3fooFi", "foo<i>__Fi_v", "GetSfxHandle__6CActorCFv", "@Classes@TList@Add$qqrpv"):
        assert all(not result.signature.hidden_arguments for result in candidates(name))

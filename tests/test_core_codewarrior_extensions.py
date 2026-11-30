"""CodeWarrior: thunks, extension types, special names, rejected foreign forms, signatures."""

from __future__ import annotations

import pytest

from legacy_demangler.core.codewarrior import demangle_codewarrior, parse_codewarrior
from legacy_demangler.core.declarator import Array, Function, MemberPointer, Named, Pointer
from legacy_demangler.core.detector import candidates
from legacy_demangler.core.errors import ParseError
from legacy_demangler.core.model import CODEWARRIOR, KIND_DATA, KIND_FUNCTION, KIND_SPECIAL

UNNAMED = "@unnamed@CScriptMgr_cpp@"
SCOPE = f"{len(UNNAMED)}{UNNAMED}"


# ---------------------------------------------------------------------- thunks


@pytest.mark.parametrize(
    "mangled, expected, name",
    [
        ("@4@foo__3BarFv", "virtual thunk (offset 4) to Bar::foo()", "virtual thunk (offset 4) to Bar::foo"),
        ("@12@__dt__3FooFv", "virtual thunk (offset 12) to Foo::~Foo()", "virtual thunk (offset 12) to Foo::~Foo"),
        (
            "@4@8@foo__3BarCFi",
            "virtual thunk (offset 4, virtual base offset 8) to Bar::foo(int) const",
            "virtual thunk (offset 4, virtual base offset 8) to Bar::foo",
        ),
    ],
)
def test_thunks(mangled, expected, name):
    result = parse_codewarrior(mangled)
    assert result.full == expected
    assert result.name == name
    assert result.kind == KIND_SPECIAL
    assert result.components == (name,)
    assert result.mangled == mangled


def test_thunk_signature_is_the_target_signature():
    thunk = parse_codewarrior("@4@8@foo__3BarCFi")
    assert thunk.parameters == "(int) const"
    assert thunk.signature == parse_codewarrior("foo__3BarCFi").signature


@pytest.mark.parametrize("mangled", ["@4@", "@4@@foo__3BarFv", "@4@sInstance__8CManager", "@x@foo__3BarFv", "@4@foo"])
def test_bad_thunks(mangled):
    assert demangle_codewarrior(mangled) is None


# ------------------------------------------------------------- extension types


def test_metrowerks_extension_types():
    # The reference's own test cases (cwdemangle, mw_extensions: true).
    assert demangle_codewarrior("fn<3,PV2>__FPC2", extensions=True) == "fn<3, volatile __vec2x32float__*>(const __vec2x32float__*)"
    assert demangle_codewarrior(
        "__opPCQ23std15__locale_imp<1>__Q23std80_RefCountedPtr<Q23std15__locale_imp<1>,Q23std32_Single<Q23std15__locale_imp<1>>>CFv",
        extensions=True,
    ) == (
        "std::_RefCountedPtr<std::__locale_imp<__int128>, std::_Single<std::__locale_imp<__int128>>>"
        "::operator const std::__locale_imp<__int128>*() const"
    )
    # Without the option the codes are template literals (or invalid as parameters).
    assert demangle_codewarrior("fn<3,PV2>__FPC2") is None
    assert demangle_codewarrior("fn__FU1", extensions=True) == "fn(unsigned __int128)"
    assert parse_codewarrior("fn__FU1", extensions=True).signature.parameters == (Named("unsigned __int128"),)
    assert parse_codewarrior("fn__F2", extensions=True).signature.parameters == (Named("__vec2x32float__"),)
    assert candidates("fn__FPC2", extensions=True)[0].full == "fn(const __vec2x32float__*)"
    assert candidates("fn__FPC2") == []


# ------------------------------------------------------------- special names


def test_anonymous_namespaces():
    assert parse_codewarrior(f"sMgr__Q2{SCOPE}3Bar").full == "(anonymous namespace)::Bar::sMgr"
    assert parse_codewarrior(f"Update__{SCOPE}Fv").full == "(anonymous namespace)::Update()"
    assert parse_codewarrior(f"__ct__Q2{SCOPE}3BarFv").full == "(anonymous namespace)::Bar::Bar()"


def test_code_entry_prefix_is_dropped():
    result = parse_codewarrior(".__dt__3FooFv")
    assert result.full == "Foo::~Foo()"
    assert result.mangled == ".__dt__3FooFv"
    assert demangle_codewarrior("..foo__3BarFv") is None


def test_static_initializers():
    result = parse_codewarrior("__sinit_CMain_cpp")
    assert result.full == result.name == "static initializer for CMain.cpp"
    assert result.kind == KIND_SPECIAL
    assert parse_codewarrior("__sinit_gx_c").full == "static initializer for gx.c"
    assert parse_codewarrior("__sinit_Thing").full == "static initializer for Thing"
    assert parse_codewarrior(".__sinit_x_cp").full == "static initializer for x.cp"


@pytest.mark.parametrize(
    "mangled",
    [
        "__sinit_",
        "__sinit_a__b",
        "foo__7Bar@BazFv",  # '@' outside the forms that allow it
        "foo@x__3BarFv",
        "foo__Q2_7@unnamed3BarFv",
        "__thunk_4_foo__3Bar",  # GNU g++ 2.x forms
        "_GLOBAL_.I.foo__Fv",
        "_GLOBAL_$D$foo__Fv",
    ],
)
def test_foreign_and_malformed_names(mangled):
    assert demangle_codewarrior(mangled) is None
    with pytest.raises(ParseError):
        parse_codewarrior(mangled)


def test_global_prefix_that_is_not_gnu_is_accepted():
    assert demangle_codewarrior("_GLOBAL_x__3FooFv") == "Foo::_GLOBAL_x()"


# ---------------------------------------------------------------- signatures


def test_parameters_text():
    assert parse_codewarrior("GetSfxHandle__6CActorCFv").parameters == "() const"
    assert parse_codewarrior("foo__FPFv_v").parameters == "(void (*)(void))"
    assert parse_codewarrior("BareFn__FPFPCcPv_v_v").parameters == "(void (*)(const char*, void*))"
    assert parse_codewarrior("sInstance__8CManager").parameters == ""
    local = parse_codewarrior("@LOCAL@GetAnmPlayPolicy__Q24nw4r3g3dFQ34nw4r3g3d9AnmPolicy@policyTable")
    assert local.parameters == "" and local.kind == KIND_DATA


def test_membership():
    assert parse_codewarrior("GetSfxHandle__6CActorCFv").signature.member is True
    assert parse_codewarrior("GetSfxHandle__6CActorCFv").signature.this_cv == "const"
    assert parse_codewarrior("__ct__6CStoneFv").signature.member is True
    assert parse_codewarrior("__dt__6CActorFv").signature.owner == "CActor"
    assert parse_codewarrior("__opi__5CListCFv").signature.member is True
    assert parse_codewarrior("__opb__33TFunctor2<CP15CGuiSliderGroup,Cf>CFv").signature.member is True
    assert parse_codewarrior("Update__5CGameFfPCcPUcRVi").signature.member is None  # may be static
    assert parse_codewarrior("__nw__5CListFUl").signature.member is False
    assert parse_codewarrior("__dla__5CListFPv").signature.member is False
    assert parse_codewarrior("__pl__FRC9CRelAngleRC9CRelAngle").signature.member is False
    assert parse_codewarrior("foo__FSc").signature.owner is None
    assert parse_codewarrior("sInstance__8CManager").signature.variable is None


def test_parameter_types():
    sig = parse_codewarrior("Update__5CGameFfPCcPUcRVi").signature
    assert sig.parameters == (
        Named("float"),
        Pointer(Named("char", "const")),
        Pointer(Named("unsigned char")),
        Pointer(Named("int", "volatile"), "&"),
    )
    assert parse_codewarrior("foo__FPCPCi").signature.parameters == (Pointer(Pointer(Named("int", "const"), cv="const")),)
    assert parse_codewarrior("foo__FCPi").signature.parameters == (Pointer(Named("int"), cv="const"),)
    assert parse_codewarrior("foo__FScUsUlx").signature.parameters == (
        Named("signed char"),
        Named("unsigned short"),
        Named("unsigned long"),
        Named("long long"),
    )
    (array,) = parse_codewarrior("CalculateFluidTextureOffset__14CFluidUVMotionCFfPA2_f").signature.parameters[1:]
    assert array == Pointer(Array(Named("float"), "2"))
    (function,) = parse_codewarrior("BareFn__FPFPCcPv_v_v").signature.parameters
    assert function == Pointer(Function((Pointer(Named("char", "const")), Pointer(Named("void"))), Named("void")))
    member = parse_codewarrior(
        "execCommand__12JASSeqParserFP8JASTrackM12JASSeqParserFPCvPvP8JASTrackPUl_lUlPUl"
    ).signature.parameters[1]
    assert isinstance(member, MemberPointer) and member.owner == "JASSeqParser"
    returns = parse_codewarrior("BareFn__FPFPCcPv_v_PFPCvPv_v").signature.result
    assert isinstance(returns, Pointer) and isinstance(returns.target, Function)
    assert parse_codewarrior("foo__Fv").signature.parameters == ()
    assert parse_codewarrior("foo__F_v").signature.result == Named("void")
    assert parse_codewarrior("foo__5CListFe").signature.parameters == (Named("..."),)


def test_scheme_and_kinds():
    assert parse_codewarrior("@4@foo__3BarFv").scheme == CODEWARRIOR
    assert parse_codewarrior("foo__3BarFv").kind == KIND_FUNCTION

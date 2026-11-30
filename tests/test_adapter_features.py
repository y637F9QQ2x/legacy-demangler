"""Adapter features: automatic names and votes, re-demangling, types, references, previews."""

from __future__ import annotations

import json

import pytest

from legacy_demangler import bn_adapter as adapter
from legacy_demangler.core.detector import candidates
from legacy_demangler.core.errors import Cancelled
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI, GNU_V2, WATCOM
from legacy_demangler.core.options import (
    KEY_APPLY_TYPES,
    KEY_AUTOMATIC,
    KEY_AUTOMATIC_PARAMETERS,
    KEY_GUESS_PROTOTYPES,
    KEY_LEADING_UNDERSCORE,
    SCHEME_KEYS,
    SETTINGS,
    Options,
)
from legacy_demangler.core.plan import demangle_one, resolve


def _register_settings(bn):
    settings = bn.Settings()
    settings.register_group("legacy_demangler", "Legacy Demangler")
    for key, properties in SETTINGS:
        assert settings.register_setting(key, json.dumps(properties)), key
    return settings


def _view(bn, names, *, platform="windows-x86", start=0x1000, step=0x10, sym_type=None, functions=False):
    bv = bn.FakeBinaryView(b"\0" * 0x1000, start=start)
    bv.platform = bn.make_platform(platform) if isinstance(platform, str) else platform
    sym_type = bn.SymbolType.FunctionSymbol if sym_type is None else sym_type
    for index, name in enumerate(names):
        address = start + index * step
        bv.define_auto_symbol(bn.Symbol(sym_type, address, name))
        if functions:
            bv.add_function(address)
    return bv


def _automatic_symbol(bn, bv, address, raw, options=Options(), sym_type=None):
    """An auto symbol named the way the automatic demangler names it (BN joins the components)."""
    result = demangle_one(raw, options)
    name = result.separator.join(adapter.automatic_name(result, True))
    sym_type = bn.SymbolType.FunctionSymbol if sym_type is None else sym_type
    bv.define_auto_symbol(bn.Symbol(sym_type, address, name, name, raw))
    return name


def _by_raw(bv):
    return {sym.raw_name: sym for sym in bv.get_symbols()}


# ------------------------------------------------------------- automatic names


@pytest.mark.parametrize(
    "raw, options, expected",
    [
        ("@Classes@TList@Add$qqrpv", Options(borland_style=BORLAND), ["Classes", "TList", "Add(void *)"]),
        ("@Classes@TList@Add$qqrpv", Options(), ["Classes", "TList", "Add(Pointer)"]),
        ("@Foo@bar$qqsi", Options(), ["Foo", "bar(int)"]),
        ("W?foo$:Bar$n(ii)v", Options(), ["Bar", "foo( int, int )"]),
        ("W?foo$:S$n.x(ua)i", Options(), ["S", "foo( char ) const"]),
        ("W?a$ni", Options(), ["a"]),
        ("foo__Fi_i", Options(), ["foo(int)"]),
        ("foo__H1Zi_X01_v", Options(), ["foo<int>(int)"]),
        ("BareFn__FPFPCcPv_v_PFPCvPv_v", Options(), ["BareFn(void (*)(const char*, void*))"]),
        ("GetSfxHandle__6CActorCFv", Options(), ["CActor", "GetSfxHandle() const"]),
        ("_vt$foo$bar", Options(), ["foo::bar virtual table"]),
        ("_GLOBAL_$I$foo__Fi", Options(), ["global constructors keyed to foo(int)"]),
    ],
)
def test_automatic_names_keep_the_structure(raw, options, expected):
    result = demangle_one(raw, options)
    assert adapter.automatic_name(result, True) == expected
    assert adapter.automatic_name(result, False)[: len(expected) - 1] == expected[:-1]
    assert not any(part.startswith(("__fastcall", "void ", "int ")) for part in adapter.automatic_name(result, True))


# ------------------------------------------------- re-demangling automatic names


def test_automatically_demangled_symbols_are_re_demangled_with_binary_votes(bn):
    # A g++ 2.x binary: the automatic demangler chose CodeWarrior's rendering for the
    # ambiguous names before it had seen the binary's GNU-only names.
    bv = _view(bn, ["bar__3fooi", "_$_3foo"], platform="linux-x86")
    _automatic_symbol(bn, bv, 0x1100, "get__2T1")
    _automatic_symbol(bn, bv, 0x1110, "foo__Fi")
    assert _by_raw(bv)["get__2T1"].short_name == "T1::get"
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.preferences["cfront"] == GNU_V2
    assert summary.replaced_automatic == 1  # get__2T1; foo__Fi already had the GNU v2 name "foo(int)"
    assert summary.unchanged == 1
    assert summary.renamed == 3
    symbols = _by_raw(bv)
    assert symbols["get__2T1"].short_name == "T1::get"
    assert symbols["get__2T1"].full_name == "T1::get(void)"
    assert symbols["get__2T1"].auto is False
    # Revert goes back to the automatic name.
    adapter.revert(bv)
    assert _by_raw(bv)["get__2T1"].full_name == "T1::get"


def test_borland_names_become_consistent(bn):
    bv = _view(bn, ["@System@@LStrAsg$qqrpvpxv", "@Forms@Application"])
    # Automatic demangling rendered this one as C++ (no Delphi signal in the name itself).
    _automatic_symbol(bn, bv, 0x1100, "@Unit1@TForm1@Button1Click$qqrp14System@TObject", Options(borland_style=BORLAND))
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.preferences["borland"] == DELPHI
    assert _by_raw(bv)["@Unit1@TForm1@Button1Click$qqrp14System@TObject"].full_name == "Unit1.TForm1.Button1Click(TObject)"


def test_changed_settings_apply_to_names_the_plugin_renamed(bn):
    bv = _view(bn, ["@Classes@TList@Add$qqrpv", "@System@@LStrAsg$qqrpvpxv"])
    adapter.demangle_symbols(bv, Options())
    assert _by_raw(bv)["@Classes@TList@Add$qqrpv"].short_name == "Classes.TList.Add"
    summary = adapter.demangle_symbols(bv, Options(borland_style=BORLAND))
    assert summary.renamed == 2
    assert _by_raw(bv)["@Classes@TList@Add$qqrpv"].full_name == "__fastcall Classes::TList::Add(void *)"
    # Running again changes nothing.
    again = adapter.demangle_symbols(bv, Options(borland_style=BORLAND))
    assert (again.renamed, again.unchanged) == (0, 2)
    # Names the user changed are not touched.
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1000, "mine", "mine", "@Classes@TList@Add$qqrpv"))
    third = adapter.demangle_symbols(bv, Options())
    assert third.skipped_user == 1
    assert _by_raw(bv)["@Classes@TList@Add$qqrpv"].short_name == "mine"
    # Revert restores the raw names (the record keeps the first original).
    adapter.revert(bv)
    assert _by_raw(bv)["@System@@LStrAsg$qqrpvpxv"].short_name == "@System@@LStrAsg$qqrpvpxv"


def test_skip_reasons_are_counted(bn):
    bv = _view(bn, ["bar__3fooi"], platform="linux-x86")
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, "user_name", "user_name", "_$_3foo"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1110, "from_pdb", "from_pdb", "__3fooi"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1120, "plain_c", "plain_c", "plain_c"))
    summary = adapter.demangle_symbols(bv, Options())
    assert (summary.renamed, summary.skipped_user, summary.skipped_other) == (1, 1, 1)
    assert _by_raw(bv)["__3fooi"].short_name == "from_pdb"


def test_disabled_schemes_are_reported(bn):
    bv = _view(bn, ["bar__3fooi"])
    summary = adapter.demangle_symbols(bv, Options(schemes=()))
    assert summary.schemes_enabled is False and summary.renamed == 0


def test_comments_written_earlier_are_updated(bn):
    bv = _view(bn, ["@Classes@TList@Add$qqrpv"])
    adapter.demangle_symbols(bv, Options(add_comments=True))
    assert bv.get_comment_at(0x1000) == "Classes.TList.Add(Pointer)"
    adapter.demangle_symbols(bv, Options(add_comments=True, borland_style=BORLAND))
    assert bv.get_comment_at(0x1000) == "__fastcall Classes::TList::Add(void *)"
    # Without the option the old comment stays, still owned by the plugin.
    adapter.demangle_symbols(bv, Options())
    assert adapter.revert(bv).comments == 1
    assert bv.get_comment_at(0x1000) == ""


def test_symbol_cap_is_logged(bn, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_SYMBOLS", 1)
    bv = _view(bn, ["bar__3fooi", "_$_3foo"])
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.examined == 1
    assert bn.log.find("warn", "only the first 1 are examined")


# ----------------------------------------------------------------------- types


@pytest.mark.parametrize(
    "raw, scheme, platform, guessed, strict",
    [
        # The return type is not encoded: IntToStr returns a string through a hidden
        # argument (EDX), which no prototype built from the name can show.
        ("@Sysutils@IntToStr$qqri", DELPHI, "windows-x86", 'void __convention("regparm") (int32_t)', None),
        # Without other names TList might be a unit namespace (see test_delphi_methods_of_proven_classes).
        ("@Classes@TList@Add$qqrpv", DELPHI, "windows-x86", None, None),
        ("@System@Sysutils@IntToStr$qqri", DELPHI, "windows-x86", None, None),  # no fake "this"
        ("@Foo@bar$qqsi", DELPHI, "windows-x86", 'void __convention("stdcall") (int32_t)', None),
        ("@Foo@bar$qqmi", DELPHI, "windows-x86", 'void __convention("fastcall") (int32_t)', None),
        ("@h$qpxce", BORLAND, "windows-x86", 'void __convention("cdecl") (const char*, ...)', None),
        ("@typeinfo@name$xqv", BORLAND, "windows-x86", 'void __convention("cdecl") (const class typeinfo* this)', None),
        ("@xmsg@$bctr$qrx4xmsg", BORLAND, "windows-x86", None, None),  # constructors take hidden flags
        ("@System@TObject@$bdtr$qqrv", DELPHI, "windows-x86", None, None),
        ("__ct__6CStoneFv", CODEWARRIOR, ("linux-ppc32", 4), None, None),
        ("__dt__6CActorFv", CODEWARRIOR, ("linux-ppc32", 4), None, None),
        ("_$_3foo", GNU_V2, "linux-x86", None, None),
        ("__3fooi", GNU_V2, "linux-x86", None, None),
        ("W?$CT:S$n()_", WATCOM, "windows-x86", None, None),
        ("@xmsg@$basg$qrx4xmsg", BORLAND, "windows-x86", None, None),  # an operator may be static
        ("@typeinfo@$beql$xqrx8typeinfo", BORLAND, "windows-x86", 'void __convention("cdecl") (const class typeinfo* this, const class typeinfo&)', None),
        ("W?a$ni", WATCOM, "windows-x86", "int32_t", "int32_t"),
        ("W?foo$n()v", WATCOM, "windows-x86", "void ()", "void ()"),
        ("W?x$n[2][3]pnc", WATCOM, "windows-x86", "int8_t*[3][2]", "int8_t*[3][2]"),
        ("W?foo$:S$n.x(ua)i", WATCOM, "windows-x86", None, None),  # Watcom's register convention is unknown here
        ("bar__3fooi", GNU_V2, "linux-x86", "void (class foo* this, int32_t)", None),
        ("bar__C3fooPv", GNU_V2, "linux-x86", "void (const class foo* this, void*)", None),
        ("foo__H1Zi_X01_v", GNU_V2, "linux-x86", "void (int32_t)", "void (int32_t)"),
        ("f__FRCiOcPA3_s", GNU_V2, "linux-x86", "void (const int32_t&, char&&, int16_t[3]*)", None),
        ("f__FwlUx", GNU_V2, "linux-x86", "void (wchar32, int32_t, uint64_t)", None),
        ("f__FwlUx", GNU_V2, "windows-x86", "void (wchar16, int32_t, uint64_t)", None),
        ("f__Fl", GNU_V2, ("linux-x86_64", 8), "void (int64_t)", None),
        ("f__Fl", GNU_V2, ("windows-x86_64", 8), "void (int32_t)", None),
        ("f__FI40", GNU_V2, "linux-x86", "void (int64_t)", None),
        ("f__FUI20", GNU_V2, "linux-x86", "void (uint32_t)", None),
        ("f__FbdfA3_i", GNU_V2, "linux-x86", "void (bool, double, float, int32_t*)", None),
        ("GetSfxHandle__6CActorCFv", CODEWARRIOR, ("linux-ppc32", 4), "void (const class CActor* this)", None),
        ("BareFn__FPFPCcPv_v_v", CODEWARRIOR, ("linux-ppc32", 4), "void (void (const char*, void*)*)", "void (void (const char*, void*)*)"),
        ("foo__FPA4_i", CODEWARRIOR, ("linux-ppc32", 4), "void (int32_t[4]*)", None),
        ("foo__FUxe", CODEWARRIOR, ("linux-ppc32", 4), "void (uint64_t, ...)", None),
        ("foo__Fr", GNU_V2, ("linux-ppc32", 4), "void (double)", None),
        ("foo__Fr", GNU_V2, "linux-x86", None, None),  # x87 long double: size differs per ABI
        ("foo__FJd", GNU_V2, "linux-x86", None, None),  # __complex has no Binary Ninja type
        ("foo__FPM3BarCFi_v", GNU_V2, "linux-x86", None, None),  # pointers to members
        ("Update__5CGameFfPCcPUcRVi", CODEWARRIOR, ("linux-ppc32", 4), None, None),  # may be static
        ("W?foo$f(pfi)v", WATCOM, "windows-x86", None, None),  # far pointer
        ("@Unit@F$qqriiii", DELPHI, "windows-x86", None, None),  # register convention, stack arguments
        ("@Unit@F$qqrd", DELPHI, "windows-x86", None, None),  # register convention, a double
        ("@Foo@bar$qqrqqrv$v", DELPHI, "windows-x86", None, None),
        ("@Foo@bar$qqfi", DELPHI, "windows-x86", None, None),  # __fortran
        ("@Foo@bar$qqsi", DELPHI, ("linux-ppc32", 4), None, None),  # Borland conventions only exist on x86
        ("@h$qi", BORLAND, ("linux-ppc32", 4), "void (int32_t)", None),
        ("_vt$foo", GNU_V2, "linux-x86", None, None),
        ("_3foo$bar", GNU_V2, "linux-x86", None, None),
        ("_GLOBAL_$I$foo__Fi", GNU_V2, "linux-x86", "void ()", "void ()"),
        ("__sinit_foo_cpp", CODEWARRIOR, ("linux-ppc32", 4), "void ()", "void ()"),
        ("foo__H1Zi_i_Pv", GNU_V2, "linux-x86", "void* (int32_t)", "void* (int32_t)"),
        # A class returned by value comes back through a hidden pointer (sret).
        ("foo__H1Zi_i_3Bar", GNU_V2, "linux-x86", None, None),
        ("W?f$n()$Foo$$", WATCOM, "windows-x86", None, None),
        # A class passed by value hides where the later parameters are.
        ("W?f$n($Foo$$i)v", WATCOM, ("windows-x86", 4, ("cdecl", "watcall")), None, None),
        ("W?f$n(i$Foo$$)v", WATCOM, ("windows-x86", 4, ("cdecl", "watcall")),
         'void __convention("watcall") (int32_t, class Foo)', 'void __convention("watcall") (int32_t, class Foo)'),
    ],
)
def test_types(bn, raw, scheme, platform, guessed, strict):
    if isinstance(platform, tuple):
        name, size, *rest = platform
        arch = "x86_64" if "x86_64" in name else ("x86" if "x86" in name else "ppc")
        conventions = rest[0] if rest else (bn.X86_CONVENTIONS if "x86" in name else ("cdecl",))
        platform = bn.make_platform(name, arch, size, conventions)
    else:
        platform = bn.make_platform(platform)
    (result,) = [result for result in candidates(raw) if result.scheme == scheme]
    # By default only names that encode the whole calling interface get a type...
    type_ = adapter.to_bn_type(result, platform)
    assert (None if type_ is None else str(type_)) == strict
    # ...with Guess Prototypes Without Return Types the parameter list is used anyway.
    type_ = adapter.to_bn_type(result, platform, guess_prototypes=True)
    assert (None if type_ is None else str(type_)) == guessed


def test_delphi_methods_of_proven_classes(bn):
    """Only a class proven by other names (here its constructor) gives a Delphi routine a Self."""
    platform = bn.make_platform("windows-x86")
    names = ["@System@Classes@TList@$bctr$qqrv", "@System@Classes@TList@Add$qqrpv", "@System@Sysutils@IntToStr$qqri"]
    plan = resolve(names, Options())
    method = plan.results["@System@Classes@TList@Add$qqrpv"]
    assert adapter.to_bn_type(method, platform) is None  # the return type is still unknown
    assert str(adapter.to_bn_type(method, platform, guess_prototypes=True)) == (
        'void __convention("regparm") (class System::Classes::TList* this, void*)'
    )
    routine = plan.results["@System@Sysutils@IntToStr$qqri"]
    assert adapter.to_bn_type(routine, platform, guess_prototypes=True) is None


def test_type_details(bn):
    platform = bn.make_platform("windows-x86")
    names = ["@Classes@TList@$bctr$qqrv", "@Classes@TList@Add$qqrpv"]
    borland = resolve(names, Options()).results["@Classes@TList@Add$qqrpv"]
    assert borland.scheme == DELPHI
    type_ = adapter.to_bn_type(borland, platform, guess_prototypes=True)
    assert type_.return_value.confidence == 0  # Borland names do not encode the return type
    assert [param.name for param in type_.parameters] == ["this", ""]
    assert adapter.to_bn_type(borland, platform) is None
    assert adapter.to_bn_type(borland, None, guess_prototypes=True) is None
    no_regparm = bn.make_platform("windows-x86", conventions=("cdecl", "stdcall", "fastcall"))
    assert adapter.to_bn_type(borland, no_regparm, guess_prototypes=True) is None
    register = bn.make_platform("windows-x86", conventions=("cdecl", "register"))
    assert 'convention("register")' in str(adapter.to_bn_type(borland, register, guess_prototypes=True))
    watcall = bn.make_platform("windows-x86", conventions=("cdecl", "watcall"))
    watcom = demangle_one("W?foo$:S$n.x(ua)i")
    assert str(adapter.to_bn_type(watcom, watcall)) == 'int32_t __convention("watcall") (const class S* this, char)'
    assert adapter.to_bn_type(watcom, watcall).return_value.confidence != 0  # encoded, so certain
    gnu = demangle_one("bar__3fooi", Options(schemes=(GNU_V2,)))
    assert adapter.to_bn_type(gnu, bn.make_platform("linux-x86"), guess_prototypes=True).return_value.confidence == 0
    no_stdcall = bn.make_platform("windows-x86", conventions=("cdecl",))
    delphi = Options(borland_style=DELPHI)
    assert adapter.to_bn_type(demangle_one("@Foo@bar$qqsi", delphi), no_stdcall, guess_prototypes=True) is None
    assert adapter.to_bn_type(demangle_one("@Foo@bar$qqmi", delphi), no_stdcall, guess_prototypes=True) is None


def _typed_view(bn):
    # A template function (its name encodes the return type) and a member
    # function (it does not: it might return a structure through a hidden pointer).
    bv = _view(bn, ["foo__H1Zi_X01_v", "bar__3fooi"], platform="linux-x86", functions=True)
    bv.add_function(0x1100).set_user_type(bn.Type.function(bn.Type.void(), []))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, "baz__H1Zc_X01_v"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1200, "W?a$ni"))
    bv.define_data_var(0x1200, bn.Type.int(1))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1210, "W?b$ni"))
    bv.define_user_data_var(0x1210, bn.Type.int(2))
    raw = "qux__H1Zi_X01_v"
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.ImportAddressSymbol, 0x1220, raw + "@IAT", raw + "@IAT", raw))
    return bv


def test_demangle_symbols_applies_types(bn):
    bv = _typed_view(bn)
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.types == 3
    assert str(bv.get_function_at(0x1000).type) == "void (int32_t)"
    assert bv.get_function_at(0x1000).has_user_type
    assert not bv.get_function_at(0x1010).has_user_type  # the return type is unknown
    assert str(bv.get_function_at(0x1100).type) == "void ()"  # the user's prototype is kept
    assert str(bv.get_data_var_at(0x1200).type) == "int32_t"
    assert str(bv.get_data_var_at(0x1210).type) == "int16_t"  # the user's type is kept
    assert str(bv.get_data_var_at(0x1220).type) == "void (int32_t)*"
    entries = {entry.raw_name: entry for entry in adapter.load_state(bv)[0]}
    assert entries["foo__H1Zi_X01_v"].applied_type == ("function", "void (int32_t)")
    assert entries["bar__3fooi"].applied_type is None
    assert entries["W?a$ni"].applied_type == ("data", "int32_t")
    assert entries["W?b$ni"].applied_type is None
    # One undo step covers names and types.
    assert len(bv.undo_stack) == 1
    bv.undo()
    assert not bv.get_function_at(0x1000).has_user_type
    assert str(bv.get_data_var_at(0x1200).type) == "int8_t"


def test_guessed_prototypes_are_opt_in(bn):
    bv = _typed_view(bn)
    summary = adapter.demangle_symbols(bv, Options(guess_prototypes=True))
    assert summary.types == 4
    assert str(bv.get_function_at(0x1010).type) == "void (class foo* this, int32_t)"
    assert bv.get_function_at(0x1010).type.return_value.confidence == 0  # left to analysis
    # Running again with the same settings applies nothing new.
    again = adapter.demangle_symbols(bv, Options(guess_prototypes=True))
    assert (again.renamed, again.types) == (0, 0)


def test_types_can_be_turned_off(bn):
    bv = _view(bn, ["bar__3fooi"], platform="linux-x86", functions=True)
    summary = adapter.demangle_symbols(bv, Options(apply_types=False))
    assert summary.types == 0 and not bv.get_function_at(0x1000).has_user_type


def test_types_the_plugin_set_are_updated_and_reverted(bn):
    names = ["@Classes@TList@Add$qqrpv", "@System@@LStrAsg$qqrpvpxv", "@Classes@TList@$bctr$qqrv"]
    bv = _view(bn, names, functions=True)
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1200, "W?a$ni"))
    adapter.demangle_symbols(bv, Options(guess_prototypes=True))
    first = str(bv.get_function_at(0x1000).type)
    assert first == 'void __convention("regparm") (class Classes::TList* this, void*)'  # the constructor proves TList
    adapter.demangle_symbols(bv, Options(borland_style=BORLAND, guess_prototypes=True))
    # The C++ rendering cannot tell whether TList::Add has a this pointer, so the type stays.
    assert str(bv.get_function_at(0x1000).type) == first
    summary = adapter.revert(bv)
    assert summary.types_removed == 1  # the variable type
    assert summary.types_kept == 2  # Binary Ninja cannot remove a user prototype
    assert bv.get_data_var_at(0x1200) is None


def test_reverted_types_changed_by_the_user_are_left_alone(bn):
    bv = _view(bn, ["foo__H1Zi_X01_v"], platform="linux-x86", functions=True)
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1200, "W?a$ni"))
    assert adapter.demangle_symbols(bv, Options()).types == 2
    bv.define_user_data_var(0x1200, bn.Type.int(8))
    bv.get_function_at(0x1000).set_user_type(bn.Type.function(bn.Type.int(4), []))
    summary = adapter.revert(bv)
    assert (summary.types_removed, summary.types_kept) == (0, 0)
    assert str(bv.get_data_var_at(0x1200).type) == "int64_t"


# ---------------------------------------------------------- symbol here, references


def test_demangle_symbol_here_follows_references(bn):
    bv = _view(bn, ["main", "bar__3fooi"], platform="linux-x86", functions=True)
    bv.add_code_ref(0x1004, 0x1010)  # a call in main
    assert adapter.has_mangled_symbol_at(bv, 0x1004)
    assert adapter.mangled_name_at(bv, 0x1004) == "bar__3fooi"
    outcome = adapter.demangle_symbol_at(bv, 0x1004, Options(add_comments=True))
    assert [result.full for _, result in outcome.renamed] == ["foo::bar(int)"]
    assert outcome.comments == 1 and outcome.types == 0  # foo::bar's return type is not encoded
    assert bv.get_comment_at(0x1010) == "foo::bar(int)"
    assert _by_raw(bv)["bar__3fooi"].short_name == "foo::bar"


def test_demangle_symbol_here_through_data_references_and_reasons(bn):
    bv = _view(bn, ["main"])
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1100, "mine", "mine", "W?a$ni"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1110, "from_pdb", "from_pdb", "W?b$ni"))
    bv.add_data_ref(0x1000, 0x1100)
    bv.add_data_ref(0x1000, 0x1110)
    bv.add_data_ref(0x1000, 0x1000)  # a reference to itself is ignored
    outcome = adapter.demangle_symbol_at(bv, 0x1000)
    assert outcome.renamed == []
    assert outcome.skipped == [
        ("W?a$ni", "it was named by the user"),
        ("W?b$ni", "its name comes from another source (debug information or another demangler)"),
    ]
    assert adapter.mangled_name_at(bv, 0x1200) is None


def test_demangle_symbol_here_replaces_an_automatic_name(bn):
    bv = _view(bn, [])
    _automatic_symbol(bn, bv, 0x1000, "@Classes@TList@Add$qqrpv")
    outcome = adapter.demangle_symbol_at(bv, 0x1000, Options(borland_style=BORLAND))
    assert outcome.renamed and _by_raw(bv)["@Classes@TList@Add$qqrpv"].short_name == "Classes::TList::Add"


# --------------------------------------------------------------------- preview


def test_preview_statuses(bn):
    bv = _view(bn, ["bar__3fooi", "plain"], platform="linux-x86")
    _automatic_symbol(bn, bv, 0x1100, "get__2T1")
    _automatic_symbol(bn, bv, 0x1110, "foo__Fi")
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1120, "pdb", "pdb", "__3fooi"))
    markdown, plain, count = adapter.collect_report(bv, Options())
    assert count == 4
    assert "4 mangled symbols: 1 will be renamed, 1 will be renamed (replaces the automatic name), " in markdown
    assert "1 already demangled this way, 1 named by another source, skipped." in markdown
    assert "| `T1::get` | will be renamed (replaces the automatic name) |" in markdown
    assert "(current name pdb; named by another source, skipped)" in plain


def test_describe_name_uses_the_binary_preferences(bn):
    bv = _view(bn, ["bar__3fooi", "get__2T1"], platform="linux-x86")
    # Before any command ran, the binary's own names decide (bar__3fooi is GNU-only)...
    _, plain, found = adapter.describe_name("get__2T1", bv=bv)
    assert found[0].scheme == GNU_V2 and "(chosen for this binary)" in plain
    # ...without a view, or in a binary whose names do not decide, the fallback does.
    _, plain, found = adapter.describe_name("get__2T1", Options())
    assert found[0].scheme == CODEWARRIOR and "(chosen by default)" in plain
    neutral = _view(bn, ["get__2T1"], platform="linux-x86")
    _, plain, found = adapter.describe_name("get__2T1", bv=neutral)
    assert found[0].scheme == CODEWARRIOR and "(chosen by default)" in plain
    _, plain, _ = adapter.describe_name("@Classes@TList@Add$qqrpv", Options(borland_style=BORLAND), bv=bv)
    assert "Borland C++ (chosen by the Borland Name Style setting)" in plain
    adapter.demangle_symbols(bv, Options())
    markdown, plain, found = adapter.describe_name("get__2T1", bv=bv)
    assert found[0].scheme == GNU_V2
    assert "GNU v2 (chosen for this binary): T1::get(void)" in plain
    assert "(chosen for this binary)" in markdown


def test_options_for_view(bn):
    _register_settings(bn)
    bv = _view(bn, [], platform="windows-x86")
    assert adapter.options_for_view(bv).strip_underscore is True
    linux = _view(bn, [], platform="linux-x86")
    assert adapter.options_for_view(linux).strip_underscore is False
    bn.Settings().set_string(KEY_LEADING_UNDERSCORE, "keep", resource=bv)
    assert adapter.options_for_view(bv).strip_underscore is False
    assert adapter.options_for_view(_view(bn, [], platform=None)).strip_underscore is False
    # MinGW / Cygwin g++ 2.95 names on 32-bit Windows.
    mingw = _view(bn, ["_bar__3fooi"], platform="windows-x86")
    adapter.demangle_symbols(mingw)
    assert _by_raw(mingw)["_bar__3fooi"].full_name == "foo::bar(int)"


def test_read_options_honours_file_settings(bn):
    _register_settings(bn)
    bv = _view(bn, [])
    bn.Settings().set_bool(SCHEME_KEYS[GNU_V2], False, resource=bv)
    assert GNU_V2 not in adapter.read_options(bv).schemes
    assert GNU_V2 in adapter.read_options().schemes


# ------------------------------------------------------------- automatic mode


def _config(bn, bv=None, platform=None):
    return bn.DemanglerConfig(platform or (bv.platform if bv is not None else None), bv)


def test_automatic_demangler_votes_per_file(bn, monkeypatch):
    cls = adapter.demangler_class(Options())
    cls.register()
    gcc = _view(bn, [], platform="linux-x86")
    config = _config(bn, gcc)
    # Before any vote the fallback (CodeWarrior) applies...
    assert str(bn.demangle_any("get__2T1", config).name) == "T1::get"
    # ...after GNU-only names the file's ambiguous names follow GNU v2.
    for name in ("bar__3fooi", "_$_3foo", "__3fooi"):
        bn.demangle_any(name, config)
    assert str(bn.demangle_any("get__2T2", config).name) == "T2::get(void)"
    # Another file keeps its own votes.
    other = _view(bn, [], platform="linux-ppc32")
    assert str(bn.demangle_any("get__2T3", _config(bn, other)).name) == "T3::get"
    # Without a view only the fallback settings apply.
    assert str(bn.demangle_any("get__2T4").name) == "T4::get"


def test_automatic_demangler_uses_recorded_preferences(bn):
    bv = _view(bn, ["bar__3fooi", "get__2T1"], platform="linux-x86")
    adapter.demangle_symbols(bv, Options())
    cls = adapter.demangler_class(Options())
    cls.register()
    assert str(bn.demangle_any("get__2T9", _config(bn, bv)).name) == "T9::get(void)"


def test_automatic_demangler_reads_settings_while_loading(bn, monkeypatch):
    settings = _register_settings(bn)
    monkeypatch.setattr(adapter, "OPTIONS_TTL", -1.0)
    cls = adapter.demangler_class()
    cls.register()
    bv = _view(bn, [], platform="linux-x86")
    config = _config(bn, bv)
    assert str(bn.demangle_any("bar__3fooi", config).name) == "foo::bar(int)"
    settings.set_bool(KEY_AUTOMATIC_PARAMETERS, False)
    assert str(bn.demangle_any("bar__3fooi", config).name) == "foo::bar"
    settings.set_bool(SCHEME_KEYS[GNU_V2], False)
    assert bn.demangle_any("bar__3fooi", config) is None
    settings.set_bool(SCHEME_KEYS[GNU_V2], True)
    # Opt one file out of automatic demangling (Open with Options).
    other = _view(bn, [], platform="linux-x86")
    settings.set_bool(KEY_AUTOMATIC, False, resource=other)
    assert bn.demangle_any("bar__3fooi", _config(bn, other)) is None
    assert bn.demangle_any("bar__3fooi", config) is not None
    settings.set_bool(KEY_AUTOMATIC, False)
    assert bn.demangle_any("bar__3fooi", config) is None
    demangler = bn.Demangler._registered_demanglers[-1]
    assert not demangler.is_mangled_string("bar__3fooi")


def test_automatic_demangler_types_and_underscores(bn, monkeypatch):
    _register_settings(bn)
    monkeypatch.setattr(adapter, "OPTIONS_TTL", -1.0)
    cls = adapter.demangler_class()
    cls.register()
    windows = _view(bn, [], platform="windows-x86")
    result = bn.demangle_any("_bar__3fooi", _config(bn, windows))
    assert str(result.name) == "foo::bar(int)"
    assert result.type is None  # the return type is not encoded
    assert str(bn.demangle_any("_foo__H1Zi_X01_v", _config(bn, windows)).type) == "void (int32_t)"
    bn.Settings().set_bool(KEY_GUESS_PROTOTYPES, True)
    assert str(bn.demangle_any("_bar__3fooi", _config(bn, windows)).type) == "void (class foo* this, int32_t)"
    linux = _view(bn, [], platform="linux-x86")
    assert str(bn.demangle_any("_bar__3fooi", _config(bn, linux)).name) == "foo::_bar(int)"
    bn.Settings().set_bool(KEY_APPLY_TYPES, False)
    assert bn.demangle_any("bar__3fooi", _config(bn, linux)).type is None
    demangler = bn.Demangler._registered_demanglers[-1]
    assert demangler.is_mangled_string("__$_3foo")  # valid once the underscore is stripped
    bn.Settings().set_string(KEY_LEADING_UNDERSCORE, "keep")


def test_automatic_demangler_does_not_claim_c_identifiers(bn):
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]
    for name in ("tmp__l", "flag__b", "a__e", "MAX__i", "xyz__1a", "x__1y"):
        assert not demangler.is_mangled_string(name), name
        assert bn.demangle_any(name) is None
    assert demangler.is_mangled_string("get__2T1")
    assert demangler.is_mangled_string("foo__Fi")


def test_automatic_demangler_keeps_few_sessions(bn, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_SESSIONS", 2)
    cls = adapter.demangler_class(Options())
    cls.register()
    views = [_view(bn, [], platform="linux-x86") for _ in range(4)]
    for bv in views:
        assert bn.demangle_any("bar__3fooi", _config(bn, bv)) is not None


def test_automatic_demangler_never_raises(bn, monkeypatch):
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(adapter, "to_bn_type", boom)
    assert demangler.demangle("bar__3fooi", None) is None
    monkeypatch.setattr(adapter, "read_options", boom)
    fresh = adapter.demangler_class()
    assert fresh().is_mangled_string("bar__3fooi") is False


def test_menu_checks_reuse_recent_settings(bn, monkeypatch):
    settings = _register_settings(bn)
    bv = _view(bn, ["bar__3fooi"], platform="linux-x86")
    assert adapter.has_mangled_symbol_at(bv, 0x1000)
    settings.set_bool(SCHEME_KEYS[GNU_V2], False)
    settings.set_bool(SCHEME_KEYS[CODEWARRIOR], False)
    assert adapter.has_mangled_symbol_at(bv, 0x1000)  # still the settings read a moment ago
    monkeypatch.setattr(adapter, "OPTIONS_TTL", -1.0)
    assert not adapter.has_mangled_symbol_at(bv, 0x1000)

    class NoFile:
        platform = None

        def get_symbols(self, *args):
            return []

    assert not adapter.has_mangled_symbol_at(NoFile(), 0x1000)


# ------------------------------------------- symbols already demangled correctly


def test_comments_and_types_reach_automatically_demangled_symbols(bn):
    """The default workflow: automatic demangling named the symbols, then Demangle All Symbols."""
    bv = _view(bn, [], platform="linux-x86")
    _automatic_symbol(bn, bv, 0x1000, "foo__H1Zi_X01_v")
    _automatic_symbol(bn, bv, 0x1010, "bar__3fooi", Options(schemes=(GNU_V2,)))
    bv.add_function(0x1000)
    bv.add_function(0x1010)
    summary = adapter.demangle_symbols(bv, Options(add_comments=True))
    assert (summary.renamed, summary.unchanged) == (0, 2)
    assert (summary.comments, summary.types) == (2, 1)
    assert bv.get_comment_at(0x1000) == "void foo<int>(int)"
    assert bv.get_comment_at(0x1010) == "foo::bar(int)"
    assert str(bv.get_function_at(0x1000).type) == "void (int32_t)"
    # The automatic names stay (auto symbols, not renamed), and it is one undo step.
    assert all(sym.auto for sym in bv.get_symbols())
    assert len(bv.undo_stack) == 1
    entries = {entry.raw_name: entry for entry in adapter.load_state(bv)[0]}
    assert entries["foo__H1Zi_X01_v"].renamed is False
    assert entries["foo__H1Zi_X01_v"].applied_type == ("function", "void (int32_t)")
    assert entries["bar__3fooi"].comment == "foo::bar(int)"
    # Running again adds nothing; Revert removes the comments and keeps the names.
    again = adapter.demangle_symbols(bv, Options(add_comments=True))
    assert (again.renamed, again.comments, again.types) == (0, 0, 0)
    reverted = adapter.revert(bv)
    assert (reverted.restored, reverted.changed_since, reverted.comments, reverted.types_kept) == (0, 0, 2, 1)
    assert bv.get_comment_at(0x1000) == "" and bv.get_comment_at(0x1010) == ""
    assert _by_raw(bv)["foo__H1Zi_X01_v"].short_name == "foo<int>(int)"
    assert not adapter.has_state(bv)


def test_types_turned_on_later_reach_symbols_renamed_earlier(bn):
    bv = _view(bn, ["foo__H1Zi_X01_v"], platform="linux-x86", functions=True)
    first = adapter.demangle_symbols(bv, Options(apply_types=False))
    assert (first.renamed, first.types) == (1, 0)
    second = adapter.demangle_symbols(bv, Options())
    assert (second.renamed, second.unchanged, second.types) == (0, 1, 1)
    assert str(bv.get_function_at(0x1000).type) == "void (int32_t)"
    (entry,) = adapter.load_state(bv)[0]
    # Still recorded as a rename (with the type), so Revert restores the raw name.
    assert entry.renamed is True and entry.applied_type == ("function", "void (int32_t)")
    adapter.revert(bv)
    assert _by_raw(bv)["foo__H1Zi_X01_v"].short_name == "foo__H1Zi_X01_v"


def test_nothing_to_annotate_changes_nothing(bn):
    bv = _view(bn, [], platform="linux-x86")
    _automatic_symbol(bn, bv, 0x1000, "bar__3fooi", Options(schemes=(GNU_V2,)))
    summary = adapter.demangle_symbols(bv, Options())  # no comments; no type for foo::bar
    assert (summary.renamed, summary.unchanged, summary.comments, summary.types) == (0, 1, 0, 0)
    assert bv.undo_stack == [] and not adapter.has_state(bv)
    off = adapter.demangle_symbols(bv, Options(apply_types=False))
    assert off.unchanged == 1 and bv.undo_stack == []


def test_demangle_symbol_here_annotates_an_already_demangled_symbol(bn):
    bv = _view(bn, [], platform="linux-x86")
    _automatic_symbol(bn, bv, 0x1000, "foo__H1Zi_X01_v")
    bv.add_function(0x1000)
    outcome = adapter.demangle_symbol_at(bv, 0x1000, Options(add_comments=True))
    assert outcome.renamed == [] and [result.full for _, result in outcome.annotated] == ["void foo<int>(int)"]
    assert (outcome.comments, outcome.types) == (1, 1)
    assert bv.get_comment_at(0x1000) == "void foo<int>(int)"
    # Nothing left to do: the reason is given.
    again = adapter.demangle_symbol_at(bv, 0x1000, Options(add_comments=True))
    assert again.annotated == [] and again.skipped == [("foo__H1Zi_X01_v", "it is already demangled this way")]
    assert adapter.revert(bv).comments == 1


# ----------------------------------------------------- the binary decides first


def test_demangle_symbol_here_uses_the_votes_of_the_whole_binary(bn):
    # A g++ 2.x binary; automatic demangling chose CodeWarrior for get__2T1 early on.
    bv = _view(bn, ["bar__3fooi", "_$_3foo"], platform="linux-x86")
    _automatic_symbol(bn, bv, 0x1100, "get__2T1")
    outcome = adapter.demangle_symbol_at(bv, 0x1100, Options())
    assert [result.full for _, result in outcome.renamed] == ["T1::get(void)"]
    assert adapter.load_state(bv)[1]["cfront"] == GNU_V2  # recorded like Demangle All Symbols does
    # A Delphi package: the linker procedure votes for Delphi paths.
    delphi = _view(bn, ["@System@@LStrAsg$qqrpvpxv"])
    raw = "@Unit1@TForm1@Button1Click$qqrp14System@TObject"
    _automatic_symbol(bn, delphi, 0x1100, raw, Options(borland_style=BORLAND))
    outcome = adapter.demangle_symbol_at(delphi, 0x1100, Options())
    assert [result.full for _, result in outcome.renamed] == ["Unit1.TForm1.Button1Click(TObject)"]


def test_binary_context_is_cached_until_the_symbols_change(bn, monkeypatch):
    bv = _view(bn, ["bar__3fooi", "get__2T1"], platform="linux-x86")
    calls = []
    real = adapter.survey

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(adapter, "survey", counting)
    first = adapter.binary_context(bv, Options())
    assert first.voted == {"cfront": GNU_V2}
    assert adapter.binary_context(bv, Options()) is first and len(calls) == 1
    adapter.binary_context(bv, Options(cfront_preference=GNU_V2))  # other options
    assert len(calls) == 2
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, "@System@TObject@$bctr$qqrv"))
    assert adapter.binary_context(bv, Options()).classes == {"System::TObject"}
    assert len(calls) == 3

    class NoFile:
        platform = None

        def get_symbols(self, *args):
            return []

    assert adapter.binary_context(NoFile(), Options()).voted == {}


def test_binary_contexts_are_bounded(bn, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_SESSIONS", 2)
    views = [_view(bn, ["bar__3fooi"], platform="linux-x86") for _ in range(4)]
    for bv in views:
        assert adapter.binary_context(bv, Options()).voted == {"cfront": GNU_V2}
    assert len(adapter._contexts) <= 2


def test_progress_and_cancellation_of_the_binary_scan(bn):
    bv = _view(bn, ["bar__3fooi"], platform="linux-x86")
    seen = []
    adapter.demangle_symbol_at(bv, 0x1000, Options(), progress=seen.append)
    assert "Legacy Demangler: reading names (100%)" in seen
    other = _view(bn, ["bar__3fooi"], platform="linux-x86")
    with pytest.raises(Cancelled):
        adapter.describe_name("get__2T1", Options(), bv=other, is_cancelled=lambda: True)


# --------------------------------------------------------------- preview dry run


def test_preview_shows_types_and_comments_it_would_add(bn):
    bv = _view(bn, ["foo__H1Zi_X01_v", "bar__3fooi"], platform="linux-x86", functions=True)
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1200, "W?a$ni"))
    bv.set_comment_at(0x1010, "mine")
    markdown, plain, count = adapter.collect_report(bv, Options(add_comments=True))
    assert count == 3
    assert (
        "3 mangled symbols: 3 will be renamed. 2 types would be applied. 2 signature comments would be added."
        in markdown
    )
    assert "| will be renamed | `void (int32_t)` |" in markdown
    assert "| will be renamed | `int32_t` |" in markdown
    assert "    type to apply: void (int32_t)" in plain
    # The preview is exact: the command then does what it listed.
    summary = adapter.demangle_symbols(bv, Options(add_comments=True))
    assert (summary.renamed, summary.types, summary.comments) == (3, 2, 2)
    markdown, _, _ = adapter.collect_report(bv, Options(add_comments=True))
    assert "3 mangled symbols: 3 already demangled this way." in markdown
    assert "Type to apply" not in markdown
    # Types are only listed when the setting applies them.
    fresh = _view(bn, ["foo__H1Zi_X01_v"], platform="linux-x86", functions=True)
    assert "Type to apply" not in adapter.collect_report(fresh, Options(apply_types=False))[0]


# ---------------------------------------------- automatic mode: runtime, classes


def test_automatic_demangler_notes_cpp_builder_runtime_names(bn):
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]
    bv = _view(bn, [], platform="windows-x86")
    config = _config(bn, bv)
    name = "@Unit1@TForm1@Button1Click$qqrp14System@TObject"
    # Without evidence the Delphi-looking first rendering wins...
    other = _view(bn, [], platform="windows-x86")
    assert str(bn.demangle_any(name, _config(bn, other)).name) == "Unit1.TForm1.Button1Click(TObject)"
    # ...the C++Builder runtime is claimed only to be noted, then declined.
    assert demangler.is_mangled_string("___CPPdebugHook")
    assert bn.demangle_any("___CPPdebugHook", config) is None
    assert str(bn.demangle_any(name, config).name) == "Unit1::TForm1::Button1Click(System::TObject *)"
    # Not claimed when no Borland scheme is demangled automatically.
    assert adapter.demangler_class(Options(schemes=(GNU_V2,)))().is_mangled_string("___CPPdebugHook") is False
    assert adapter.demangler_class(Options(automatic=False))().is_mangled_string("__CPPdebugHook") is False
    # Without a view there is no file to note it for.
    assert bn.demangle_any("___CPPdebugHook") is None


def test_automatic_demangler_gives_methods_of_proven_classes_a_self(bn):
    cls = adapter.demangler_class(Options(guess_prototypes=True))
    cls.register()
    bv = _view(bn, [], platform="windows-x86")
    config = _config(bn, bv)
    assert bn.demangle_any("@System@Classes@TList@Add$qqrpv", config).type is None  # TList might be a unit
    bn.demangle_any("@System@Classes@TList@$bctr$qqrv", config)
    assert str(bn.demangle_any("@System@Classes@TList@Get$qqri", config).type) == (
        'void __convention("regparm") (class System::Classes::TList* this, int32_t)'
    )
    # Unit routines never get one.
    assert bn.demangle_any("@System@Sysutils@IntToStr$qqri", config).type is None


def test_automatic_demangler_claims_gnu_template_functions(bn):
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]
    for name in ("foo__H1Zi_X01_v", "foo__H1Zt3Baz1Zi_X01_v"):
        assert demangler.is_mangled_string(name), name
    result = bn.demangle_any("foo__H1Zi_X01_v", _config(bn, _view(bn, [], platform="linux-x86")))
    assert str(result.name) == "foo<int>(int)" and str(result.type) == "void (int32_t)"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("__ct__3FooFv", "Foo::Foo()"),
        ("__ls__FR7ostreamPCc", "operator<<(ostream&, const char*)"),
        ("___ct__3FooFv", "Foo::Foo()"),
        ("__thunk_4_foo__3Bar", "virtual function thunk (delta:-4) for Bar::foo(void)"),
    ],
)
def test_export_table_names_on_prefixing_targets(bn, raw, expected):
    bv = _view(bn, [raw], platform="windows-x86")
    adapter.demangle_symbols(bv)
    assert _by_raw(bv)[raw].full_name == expected


def test_recorded_choices_spare_the_binary_scan(bn, monkeypatch):
    names = ["@System@Classes@TList@$bctr$qqrv", "@System@Classes@TList@Add$qqrpv", "@System@@LStrAsg$qqrpvpxv"]
    bv = _view(bn, names, functions=True)
    adapter.demangle_symbols(bv, Options(apply_types=False))  # records the choices
    calls = []
    real = adapter.survey

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(adapter, "survey", counting)
    _, plain, _ = adapter.describe_name("@System@Classes@TList@Get$qqri", Options(), bv=bv)
    assert "Delphi (chosen for this binary)" in plain and calls == []
    adapter.demangle_symbol_at(bv, 0x1010, Options())
    assert calls == []
    # Guessed prototypes need the classes the binary's names prove, so the names are read.
    outcome = adapter.demangle_symbol_at(bv, 0x1010, Options(guess_prototypes=True))
    assert calls == [1] and outcome.types == 1
    assert str(bv.get_function_at(0x1010).type) == (
        'void __convention("regparm") (class System::Classes::TList* this, void*)'
    )

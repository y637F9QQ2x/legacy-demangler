"""Adapter features: automatic names and votes, re-demangling, types, references, previews."""

from __future__ import annotations

import json
import os
import time

import pytest

from legacy_demangler import bn_adapter as adapter
from legacy_demangler.core import borland, codewarrior, delphi, reader
from legacy_demangler.core.declarator import Array, Named
from legacy_demangler.core.detector import candidates, plausible_for_automatic
from legacy_demangler.core.errors import Cancelled
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI, KIND_DATA, Demangled, Signature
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
from legacy_demangler.core.reader import MAX_SYMBOL_LENGTH, automatic_steps

#: Wall-clock bounds are opt-in (``LEGACY_DEMANGLER_PERF=1``); the default gate only catches algorithmic blowups.
PERF = os.environ.get("LEGACY_DEMANGLER_PERF") == "1"
GATE_SECONDS = 30.0
#: A Borland name that looks like Delphi code (written as a Delphi path unless the binary says otherwise).
BUTTON_CLICK = "@Unit1@TForm1@Button1Click$qqrp14System@TObject"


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


def _import_symbol(bn, bv, address, raw):
    """An import address table entry (Binary Ninja appends ``@IAT`` to the raw name)."""
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.ImportAddressSymbol, address, raw + "@IAT", raw + "@IAT", raw))


def _by_raw(bv):
    return {sym.raw_name: sym for sym in bv.get_symbols()}


# ------------------------------------------------------------- automatic names


@pytest.mark.parametrize(
    "raw, options, expected",
    [
        ("@Classes@TList@Add$qqrpv", Options(borland_style=BORLAND), ["Classes", "TList", "Add(void *)"]),
        ("@Classes@TList@Add$qqrpv", Options(), ["Classes", "TList", "Add(Pointer)"]),
        ("@Foo@bar$qqsi", Options(), ["Foo", "bar(int)"]),
        ("foo__Fi_i", Options(), ["foo(int)"]),
        ("foo<i>__Fi_v", Options(), ["foo<int>(int)"]),
        ("BareFn__FPFPCcPv_v_PFPCvPv_v", Options(), ["BareFn(void (*)(const char*, void*))"]),
        ("GetSfxHandle__6CActorCFv", Options(), ["CActor", "GetSfxHandle() const"]),
        ("__vt__Q23foo3bar", Options(), ["foo", "bar", "__vtable"]),
        ("__sinit_foo_cpp", Options(), ["static initializer for foo.cpp"]),
    ],
)
def test_automatic_names_keep_the_structure(raw, options, expected):
    result = demangle_one(raw, options)
    assert adapter.automatic_name(result, True) == expected
    assert adapter.automatic_name(result, False)[: len(expected) - 1] == expected[:-1]
    assert not any(part.startswith(("__fastcall", "void ", "int ")) for part in adapter.automatic_name(result, True))


# ------------------------------------------------- re-demangling automatic names


def test_automatically_demangled_symbols_are_re_demangled_with_binary_votes(bn):
    # A C++Builder program: automatic demangling wrote a Delphi-looking name as a
    # Delphi path before it had seen the binary's C++Builder runtime.
    bv = _view(bn, ["___CPPdebugHook", "@note@raise$qv"])
    _automatic_symbol(bn, bv, 0x1100, BUTTON_CLICK)
    _automatic_symbol(bn, bv, 0x1110, "@Forms@Application", Options(borland_style=BORLAND))
    assert _by_raw(bv)[BUTTON_CLICK].short_name == "Unit1.TForm1.Button1Click(TObject)"
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.preferences["borland"] == BORLAND
    assert summary.replaced_automatic == 1  # Button1Click; Forms::Application already had the C++ name
    assert summary.unchanged == 1
    assert summary.renamed == 2
    symbols = _by_raw(bv)
    assert symbols[BUTTON_CLICK].short_name == "Unit1::TForm1::Button1Click"
    assert symbols[BUTTON_CLICK].full_name == "__fastcall Unit1::TForm1::Button1Click(System::TObject *)"
    assert symbols[BUTTON_CLICK].auto is False
    # Revert goes back to the automatic name.
    adapter.revert(bv)
    assert _by_raw(bv)[BUTTON_CLICK].full_name == "Unit1.TForm1.Button1Click(TObject)"


def test_borland_names_become_consistent(bn):
    bv = _view(bn, ["@System@@LStrAsg$qqrpvpxv", "@Forms@Application"])
    # Automatic demangling rendered this one as C++ (no Delphi signal in the name itself).
    _automatic_symbol(bn, bv, 0x1100, BUTTON_CLICK, Options(borland_style=BORLAND))
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.preferences["borland"] == DELPHI
    assert _by_raw(bv)[BUTTON_CLICK].full_name == "Unit1.TForm1.Button1Click(TObject)"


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
    bv = _view(bn, ["bar__3fooFi"], platform="linux-x86")
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, "user_name", "user_name", "__dt__3fooFv"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1110, "from_pdb", "from_pdb", "__ct__3fooFi"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1120, "plain_c", "plain_c", "plain_c"))
    summary = adapter.demangle_symbols(bv, Options())
    assert (summary.renamed, summary.skipped_user, summary.skipped_other) == (1, 1, 1)
    assert _by_raw(bv)["__ct__3fooFi"].short_name == "from_pdb"


def test_disabled_schemes_are_reported(bn):
    bv = _view(bn, ["bar__3fooFi"])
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
    bv = _view(bn, ["bar__3fooFi", "__dt__3fooFv"])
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
        ("@k$qpxce", BORLAND, "windows-x86", 'void __convention("cdecl") (const char*, ...)', None),
        ("@typedesc@name$xqv", BORLAND, "windows-x86", 'void __convention("cdecl") (const class typedesc* this)', None),
        ("@note@$bctr$qrx4note", BORLAND, "windows-x86", None, None),  # constructors take hidden flags
        ("@System@TObject@$bdtr$qqrv", DELPHI, "windows-x86", None, None),
        ("__ct__6CStoneFv", CODEWARRIOR, ("linux-ppc32", 4), None, None),
        ("__dt__6CActorFv", CODEWARRIOR, ("linux-ppc32", 4), None, None),
        ("__dt__3fooFv", CODEWARRIOR, "linux-x86", None, None),
        ("__ct__3fooFi", CODEWARRIOR, "linux-x86", None, None),
        ("@note@$basg$qrx4note", BORLAND, "windows-x86", None, None),  # an operator may be static
        ("@typedesc@$beql$xqrx8typedesc", BORLAND, "windows-x86",
         'void __convention("cdecl") (const class typedesc* this, const class typedesc&)', None),
        ("foo__Fv_v", CODEWARRIOR, ("linux-ppc32", 4), "void ()", "void ()"),
        ("foo__FPA2_A3_c_v", CODEWARRIOR, ("linux-ppc32", 4), "void (char[3][2]*)", "void (char[3][2]*)"),
        ("bar__3fooFi", CODEWARRIOR, "linux-x86", None, None),  # may be static
        ("bar__3fooCFi", CODEWARRIOR, "linux-x86", "void (const class foo* this, int32_t)", None),
        ("bar__3fooCFPv", CODEWARRIOR, "linux-x86", "void (const class foo* this, void*)", None),
        ("foo<i>__Fi_v", CODEWARRIOR, "linux-x86", "void (int32_t)", "void (int32_t)"),
        ("f__FRCiPA3_s", CODEWARRIOR, "linux-x86", "void (const int32_t&, int16_t[3]*)", None),
        ("f__FwlUx", CODEWARRIOR, "linux-x86", "void (wchar16, int32_t, uint64_t)", None),
        ("f__Fl", CODEWARRIOR, ("linux-x86_64", 8), "void (int64_t)", None),
        ("f__Fl", CODEWARRIOR, ("windows-x86_64", 8), "void (int32_t)", None),
        ("f__FbdfA3_i", CODEWARRIOR, "linux-x86", "void (bool, double, float, int32_t*)", None),
        ("GetSfxHandle__6CActorCFv", CODEWARRIOR, ("linux-ppc32", 4), "void (const class CActor* this)", None),
        ("BareFn__FPFPCcPv_v_v", CODEWARRIOR, ("linux-ppc32", 4), "void (void (const char*, void*)*)", "void (void (const char*, void*)*)"),
        ("foo__FPA4_i", CODEWARRIOR, ("linux-ppc32", 4), "void (int32_t[4]*)", None),
        ("foo__FUxe", CODEWARRIOR, ("linux-ppc32", 4), "void (uint64_t, ...)", None),
        ("@k$qg", BORLAND, ("linux-ppc32", 4), "void (double)", None),
        ("@k$qg", BORLAND, "windows-x86", None, None),  # x87 long double: size differs per ABI
        ("foo__FM3BarFPCvPvi_v_v", CODEWARRIOR, "linux-x86", None, None),  # pointers to members
        ("Update__5CGameFfPCcPUcRVi", CODEWARRIOR, ("linux-ppc32", 4), None, None),  # may be static
        ("@k$qnc", BORLAND, "windows-x86", None, None),  # far pointer
        ("@Unit@F$qqriiii", DELPHI, "windows-x86", None, None),  # register convention, stack arguments
        ("@Unit@F$qqrd", DELPHI, "windows-x86", None, None),  # register convention, a double
        ("@Foo@bar$qqrqqrv$v", DELPHI, "windows-x86", None, None),
        ("@Foo@bar$qqfi", DELPHI, "windows-x86", None, None),  # __fortran
        ("@Foo@bar$qqsi", DELPHI, ("linux-ppc32", 4), None, None),  # Borland conventions only exist on x86
        ("@k$qi", BORLAND, ("linux-ppc32", 4), "void (int32_t)", None),
        ("__vt__3foo", CODEWARRIOR, "linux-x86", None, None),
        ("mNull__3foo", CODEWARRIOR, "linux-x86", None, None),  # data symbols: the name gives no type
        ("__sinit_foo_cpp", CODEWARRIOR, ("linux-ppc32", 4), "void ()", "void ()"),
        ("foo<i>__Fi_Pv", CODEWARRIOR, "linux-x86", "void* (int32_t)", "void* (int32_t)"),
        # A class returned by value comes back through a hidden pointer (sret).
        ("foo<i>__Fi_3Bar", CODEWARRIOR, "linux-x86", None, None),
        # A class passed by value hides where the later parameters are.
        ("f__F3Fooi_v", CODEWARRIOR, "linux-x86", None, None),
        ("f__Fi3Foo_v", CODEWARRIOR, "linux-x86", "void (int32_t, class Foo)", "void (int32_t, class Foo)"),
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


@pytest.mark.parametrize(
    "raw, platform, guessed",
    [
        # Delphi's Win64 compiler keeps the Borland mangling; register, stdcall and
        # fastcall all are the one Microsoft x64 convention, the platform default.
        ("@Sysutils@IntToStr$qqri", "windows-x86_64", "void (int32_t)"),
        ("@Foo@bar$qqsi", "windows-x86_64", "void (int32_t)"),
        ("@Foo@bar$qqmi", "windows-x86_64", "void (int32_t)"),
        ("@Unit@F$qqriiii", "windows-x86_64", "void (int32_t, int32_t, int32_t, int32_t)"),
        ("@Unit@F$qqrd", "windows-x86_64", "void (double)"),
        ("@k$qpxce", "windows-x86_64", "void (const char*, ...)"),
        ("@Foo@bar$qqfi", "windows-x86_64", None),  # __fortran
        ("@k$qg", "windows-x86_64", None),  # x87 long double
        # Outside 64-bit Windows the Borland conventions stay unsupported.
        ("@Foo@bar$qqsi", "linux-x86_64", None),
        ("@Sysutils@IntToStr$qqri", "linux-x86_64", None),
        ("@Foo@bar$qqmi", "mac-x86_64", None),
    ],
)
def test_win64_borland_conventions(bn, raw, platform, guessed):
    platform = bn.make_platform(platform, "x86_64", 8, bn.X86_CONVENTIONS)
    scheme = BORLAND if raw.startswith("@k$") else DELPHI
    (result,) = [result for result in candidates(raw) if result.scheme == scheme]
    assert adapter.to_bn_type(result, platform) is None  # the return type is not encoded
    type_ = adapter.to_bn_type(result, platform, guess_prototypes=True)
    assert (None if type_ is None else str(type_)) == guessed
    if type_ is not None:
        assert type_.calling_convention is None  # the platform default


def test_win64_delphi_method_gets_self(bn):
    platform = bn.make_platform("windows-x86_64", "x86_64", 8, bn.X86_CONVENTIONS)
    names = ["@System@Classes@TList@$bctr$qqrv", "@System@Classes@TList@Add$qqrpv"]
    method = resolve(names, Options()).results["@System@Classes@TList@Add$qqrpv"]
    assert str(adapter.to_bn_type(method, platform, guess_prototypes=True)) == (
        "void (class System::Classes::TList* this, void*)"
    )
    efi = bn.make_platform("efi-x86_64", "x86_64", 8, bn.X86_CONVENTIONS)
    assert str(adapter.to_bn_type(method, efi, guess_prototypes=True)) == (
        "void (class System::Classes::TList* this, void*)"
    )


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
    linux = bn.make_platform("linux-x86")
    template = demangle_one("foo<i>__Fi_v")
    assert adapter.to_bn_type(template, linux).return_value.confidence != 0  # encoded, so certain
    method = demangle_one("bar__3fooCFi")
    assert adapter.to_bn_type(method, linux, guess_prototypes=True).return_value.confidence == 0
    no_stdcall = bn.make_platform("windows-x86", conventions=("cdecl",))
    delphi = Options(borland_style=DELPHI)
    assert adapter.to_bn_type(demangle_one("@Foo@bar$qqsi", delphi), no_stdcall, guess_prototypes=True) is None
    assert adapter.to_bn_type(demangle_one("@Foo@bar$qqmi", delphi), no_stdcall, guess_prototypes=True) is None


def _typed_view(bn):
    # A template function (its name encodes the return type) and a const member
    # function (it does not: it might return a structure through a hidden pointer).
    bv = _view(bn, ["foo<i>__Fi_v", "bar__3fooCFi"], platform="linux-x86", functions=True)
    bv.add_function(0x1100).set_user_type(bn.Type.function(bn.Type.void(), []))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, "baz<c>__Fc_v"))
    _import_symbol(bn, bv, 0x1220, "qux<i>__Fi_v")
    return bv


def test_demangle_symbols_applies_types(bn):
    bv = _typed_view(bn)
    summary = adapter.demangle_symbols(bv, Options())
    assert summary.types == 2
    assert str(bv.get_function_at(0x1000).type) == "void (int32_t)"
    assert bv.get_function_at(0x1000).has_user_type
    assert not bv.get_function_at(0x1010).has_user_type  # the return type is unknown
    assert str(bv.get_function_at(0x1100).type) == "void ()"  # the user's prototype is kept
    assert str(bv.get_data_var_at(0x1220).type) == "void (int32_t)*"
    entries = {entry.raw_name: entry for entry in adapter.load_state(bv)[0]}
    assert entries["foo<i>__Fi_v"].applied_type == ("function", "void (int32_t)")
    assert entries["bar__3fooCFi"].applied_type is None
    assert entries["qux<i>__Fi_v"].applied_type == ("data", "void (int32_t)*")
    assert entries["baz<c>__Fc_v"].applied_type is None
    # One undo step covers names and types.
    assert len(bv.undo_stack) == 1
    bv.undo()
    assert not bv.get_function_at(0x1000).has_user_type
    assert bv.get_data_var_at(0x1220) is None


def test_guessed_prototypes_are_opt_in(bn):
    bv = _typed_view(bn)
    summary = adapter.demangle_symbols(bv, Options(guess_prototypes=True))
    assert summary.types == 3
    assert str(bv.get_function_at(0x1010).type) == "void (const class foo* this, int32_t)"
    assert bv.get_function_at(0x1010).type.return_value.confidence == 0  # left to analysis
    # Running again with the same settings applies nothing new.
    again = adapter.demangle_symbols(bv, Options(guess_prototypes=True))
    assert (again.renamed, again.types) == (0, 0)


def test_types_can_be_turned_off(bn):
    bv = _view(bn, ["foo<i>__Fi_v"], platform="linux-x86", functions=True)
    summary = adapter.demangle_symbols(bv, Options(apply_types=False))
    assert summary.types == 0 and not bv.get_function_at(0x1000).has_user_type


def test_types_the_plugin_set_are_updated_and_reverted(bn):
    names = ["@Classes@TList@Add$qqrpv", "@System@@LStrAsg$qqrpvpxv", "@Classes@TList@$bctr$qqrv"]
    bv = _view(bn, names, functions=True)
    _import_symbol(bn, bv, 0x1200, "qux<i>__Fi_v")
    adapter.demangle_symbols(bv, Options(guess_prototypes=True))
    first = str(bv.get_function_at(0x1000).type)
    assert first == 'void __convention("regparm") (class Classes::TList* this, void*)'  # the constructor proves TList
    adapter.demangle_symbols(bv, Options(borland_style=BORLAND, guess_prototypes=True))
    # The C++ rendering cannot tell whether TList::Add has a this pointer, so the type stays.
    assert str(bv.get_function_at(0x1000).type) == first
    summary = adapter.revert(bv)
    assert summary.types_removed == 1  # the type of the import table entry
    assert summary.types_kept == 2  # Binary Ninja cannot remove a user prototype
    assert bv.get_data_var_at(0x1200) is None


def test_reverted_types_changed_by_the_user_are_left_alone(bn):
    bv = _view(bn, ["foo<i>__Fi_v"], platform="linux-x86", functions=True)
    _import_symbol(bn, bv, 0x1200, "qux<i>__Fi_v")
    assert adapter.demangle_symbols(bv, Options()).types == 2
    bv.define_user_data_var(0x1200, bn.Type.int(8))
    bv.get_function_at(0x1000).set_user_type(bn.Type.function(bn.Type.int(4), []))
    summary = adapter.revert(bv)
    assert (summary.types_removed, summary.types_kept) == (0, 0)
    assert str(bv.get_data_var_at(0x1200).type) == "int64_t"


def test_variable_types_are_built_when_a_name_describes_one(bn):
    """No current scheme encodes a variable's type, but the adapter still maps one faithfully."""
    platform = bn.make_platform("windows-x86")

    def variable(type_):
        return Demangled(CODEWARRIOR, "x", "x", "x", KIND_DATA, signature=Signature(variable=type_))

    assert str(adapter.to_bn_type(variable(Named("int")), platform)) == "int32_t"
    assert str(adapter.to_bn_type(variable(Array(Named("int"), "4")), platform)) == "int32_t[4]"
    assert adapter.to_bn_type(variable(None), platform) is None


# ---------------------------------------------------------- symbol here, references


def test_demangle_symbol_here_follows_references(bn):
    bv = _view(bn, ["main", "bar__3fooFi"], platform="linux-x86", functions=True)
    bv.add_code_ref(0x1004, 0x1010)  # a call in main
    assert adapter.has_mangled_symbol_at(bv, 0x1004)
    assert adapter.mangled_name_at(bv, 0x1004) == "bar__3fooFi"
    outcome = adapter.demangle_symbol_at(bv, 0x1004, Options(add_comments=True))
    assert [result.full for _, result in outcome.renamed] == ["foo::bar(int)"]
    assert outcome.comments == 1 and outcome.types == 0  # foo::bar's return type is not encoded
    assert bv.get_comment_at(0x1010) == "foo::bar(int)"
    assert _by_raw(bv)["bar__3fooFi"].short_name == "foo::bar"


def test_demangle_symbol_here_through_data_references_and_reasons(bn):
    bv = _view(bn, ["main"])
    bv.define_user_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1100, "mine", "mine", "mA__3Foo"))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.DataSymbol, 0x1110, "from_pdb", "from_pdb", "mB__3Foo"))
    bv.add_data_ref(0x1000, 0x1100)
    bv.add_data_ref(0x1000, 0x1110)
    bv.add_data_ref(0x1000, 0x1000)  # a reference to itself is ignored
    outcome = adapter.demangle_symbol_at(bv, 0x1000)
    assert outcome.renamed == []
    assert outcome.skipped == [
        ("mA__3Foo", "it was named by the user"),
        ("mB__3Foo", "its name comes from another source (debug information or another demangler)"),
    ]
    assert adapter.mangled_name_at(bv, 0x1200) is None


def test_demangle_symbol_here_replaces_an_automatic_name(bn):
    bv = _view(bn, [])
    _automatic_symbol(bn, bv, 0x1000, "@Classes@TList@Add$qqrpv")
    outcome = adapter.demangle_symbol_at(bv, 0x1000, Options(borland_style=BORLAND))
    assert outcome.renamed and _by_raw(bv)["@Classes@TList@Add$qqrpv"].short_name == "Classes::TList::Add"


# --------------------------------------------------------------------- preview


def test_preview_statuses(bn):
    bv = _view(bn, ["@System@@LStrAsg$qqrpvpxv", "plain"])
    _automatic_symbol(bn, bv, 0x1100, BUTTON_CLICK, Options(borland_style=BORLAND))
    _automatic_symbol(bn, bv, 0x1110, "@Forms@Application", Options(borland_style=DELPHI))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1120, "pdb", "pdb", "@Classes@TList@Add$qqrpv"))
    markdown, plain, count = adapter.collect_report(bv, Options())
    assert count == 4
    assert "4 mangled symbols: 1 will be renamed, 1 will be renamed (replaces the automatic name), " in markdown
    assert "1 already demangled this way, 1 named by another source, skipped." in markdown
    assert (
        "| `Unit1::TForm1::Button1Click(System::TObject *)` | will be renamed (replaces the automatic name) |"
        in markdown
    )
    assert "(current name pdb; named by another source, skipped)" in plain


def test_describe_name_uses_the_binary_preferences(bn):
    bv = _view(bn, ["@System@@LStrAsg$qqrpvpxv", "@Forms@Application"])
    # Before any command ran, the binary's own names decide (a Delphi linker procedure)...
    _, plain, found = adapter.describe_name("@note@raise$qv", bv=bv)
    assert found[0].scheme == DELPHI and "(chosen for this binary)" in plain
    # ...without a view, or in a binary whose names do not decide, the first rendering is used.
    _, plain, found = adapter.describe_name("@note@raise$qv", Options())
    assert found[0].scheme == BORLAND and "(chosen by default)" in plain
    neutral = _view(bn, ["foo__Fi"])
    _, plain, found = adapter.describe_name("@note@raise$qv", bv=neutral)
    assert found[0].scheme == BORLAND and "(chosen by default)" in plain
    _, plain, _ = adapter.describe_name("@Classes@TList@Add$qqrpv", Options(borland_style=BORLAND), bv=bv)
    assert "Borland C++ (chosen by the Borland Name Style setting)" in plain
    adapter.demangle_symbols(bv, Options())
    markdown, plain, found = adapter.describe_name("@note@raise$qv", bv=bv)
    assert found[0].scheme == DELPHI
    assert "Delphi (chosen for this binary): note.raise(); cdecl" in plain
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
    # CodeWarrior names on 32-bit Windows carry the C compiler's leading underscore.
    windows = _view(bn, ["_bar__3fooFi"], platform="windows-x86")
    adapter.demangle_symbols(windows)
    assert _by_raw(windows)["_bar__3fooFi"].full_name == "foo::bar(int)"


def test_read_options_honours_file_settings(bn):
    _register_settings(bn)
    bv = _view(bn, [])
    bn.Settings().set_bool(SCHEME_KEYS[CODEWARRIOR], False, resource=bv)
    assert CODEWARRIOR not in adapter.read_options(bv).schemes
    assert CODEWARRIOR in adapter.read_options().schemes


# ------------------------------------------------------------- automatic mode


def _config(bn, bv=None, platform=None):
    return bn.DemanglerConfig(platform or (bv.platform if bv is not None else None), bv)


def test_automatic_demangler_votes_per_file(bn):
    cls = adapter.demangler_class(Options())
    cls.register()
    cpp = _view(bn, [], platform="windows-x86")
    config = _config(bn, cpp)
    # Before any vote a Delphi-looking name is written as a Delphi path...
    assert str(bn.demangle_any(BUTTON_CLICK, config).name) == "Unit1.TForm1.Button1Click(TObject)"
    # ...after names only C++Builder writes, the file's Borland names follow C++.
    for name in ("@$xt$4TFoo", "@note@raise$qv"):
        bn.demangle_any(name, config)
    second = "@Unit1@TForm1@Button2Click$qqrp14System@TObject"
    assert str(bn.demangle_any(second, config).name) == "Unit1::TForm1::Button2Click(System::TObject *)"
    # Another file keeps its own votes.
    other = _view(bn, [], platform="windows-x86")
    assert str(bn.demangle_any(second, _config(bn, other)).name) == "Unit1.TForm1.Button2Click(TObject)"
    # Without a view only the fallback settings apply.
    assert str(bn.demangle_any(second).name) == "Unit1.TForm1.Button2Click(TObject)"


def test_automatic_demangler_uses_recorded_preferences(bn):
    bv = _view(bn, ["@System@@LStrAsg$qqrpvpxv", "@Forms@Application"])
    adapter.demangle_symbols(bv, Options())  # records Delphi paths for this file
    cls = adapter.demangler_class(Options())
    cls.register()
    config = _config(bn, bv)
    for name in ("@$xt$4TFoo", "@note@raise$qv"):  # C++ names would otherwise vote for C++ signatures
        bn.demangle_any(name, config)
    assert str(bn.demangle_any("@note@close$qv", config).name) == "note.close(); cdecl"


def test_automatic_demangler_reads_settings_while_loading(bn, monkeypatch):
    settings = _register_settings(bn)
    monkeypatch.setattr(adapter, "OPTIONS_TTL", -1.0)
    cls = adapter.demangler_class()
    cls.register()
    bv = _view(bn, [], platform="linux-x86")
    config = _config(bn, bv)
    assert str(bn.demangle_any("bar__3fooFi", config).name) == "foo::bar(int)"
    settings.set_bool(KEY_AUTOMATIC_PARAMETERS, False)
    assert str(bn.demangle_any("bar__3fooFi", config).name) == "foo::bar"
    settings.set_bool(SCHEME_KEYS[CODEWARRIOR], False)
    assert bn.demangle_any("bar__3fooFi", config) is None
    settings.set_bool(SCHEME_KEYS[CODEWARRIOR], True)
    # Opt one file out of automatic demangling (Open with Options).
    other = _view(bn, [], platform="linux-x86")
    settings.set_bool(KEY_AUTOMATIC, False, resource=other)
    assert bn.demangle_any("bar__3fooFi", _config(bn, other)) is None
    assert bn.demangle_any("bar__3fooFi", config) is not None
    settings.set_bool(KEY_AUTOMATIC, False)
    assert bn.demangle_any("bar__3fooFi", config) is None
    demangler = bn.Demangler._registered_demanglers[-1]
    assert not demangler.is_mangled_string("bar__3fooFi")


def test_automatic_demangler_types_and_underscores(bn, monkeypatch):
    _register_settings(bn)
    monkeypatch.setattr(adapter, "OPTIONS_TTL", -1.0)
    cls = adapter.demangler_class()
    cls.register()
    windows = _view(bn, [], platform="windows-x86")
    result = bn.demangle_any("_bar__3fooCFi", _config(bn, windows))
    assert str(result.name) == "foo::bar(int) const"
    assert result.type is None  # the return type is not encoded
    assert str(bn.demangle_any("_foo<i>__Fi_v", _config(bn, windows)).type) == "void (int32_t)"
    bn.Settings().set_bool(KEY_GUESS_PROTOTYPES, True)
    assert str(bn.demangle_any("_bar__3fooCFi", _config(bn, windows)).type) == "void (const class foo* this, int32_t)"
    linux = _view(bn, [], platform="linux-x86")
    assert str(bn.demangle_any("_bar__3fooFi", _config(bn, linux)).name) == "foo::_bar(int)"
    bn.Settings().set_bool(KEY_APPLY_TYPES, False)
    assert bn.demangle_any("foo<i>__Fi_v", _config(bn, linux)).type is None
    demangler = bn.Demangler._registered_demanglers[-1]
    assert demangler.is_mangled_string("___ct__3FooFv")  # valid once the underscore is stripped
    bn.Settings().set_string(KEY_LEADING_UNDERSCORE, "keep")
    assert not demangler.is_mangled_string("___ct__3FooFv")


def test_automatic_demangler_does_not_claim_c_identifiers(bn):
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]
    for name in ("tmp__l", "flag__b", "a__e", "MAX__i", "xyz__1a", "x__1y"):
        assert not demangler.is_mangled_string(name), name
        assert bn.demangle_any(name) is None
    assert demangler.is_mangled_string("get__2T1")
    assert demangler.is_mangled_string("foo__Fi")


def test_automatic_demangler_leaves_names_of_the_removed_schemes_alone(bn):
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]
    for name in ("W?a$ni", "bar__3fooi", "_$_3foo", "foo__H1Zi_X01_v"):
        assert not demangler.is_mangled_string(name), name
        assert bn.demangle_any(name) is None


def test_automatic_demangler_keeps_few_sessions(bn, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_SESSIONS", 2)
    cls = adapter.demangler_class(Options())
    cls.register()
    views = [_view(bn, [], platform="linux-x86") for _ in range(4)]
    for bv in views:
        assert bn.demangle_any("bar__3fooFi", _config(bn, bv)) is not None


def test_automatic_demangler_never_raises(bn, monkeypatch):
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(adapter, "to_bn_type", boom)
    assert demangler.demangle("bar__3fooFi", None) is None
    monkeypatch.setattr(adapter, "read_options", boom)
    fresh = adapter.demangler_class()
    assert fresh().is_mangled_string("bar__3fooFi") is False


def test_menu_checks_reuse_recent_settings(bn, monkeypatch):
    settings = _register_settings(bn)
    bv = _view(bn, ["bar__3fooFi"], platform="linux-x86")
    assert adapter.has_mangled_symbol_at(bv, 0x1000)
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
    _automatic_symbol(bn, bv, 0x1000, "foo<i>__Fi_v")
    _automatic_symbol(bn, bv, 0x1010, "bar__3fooFi")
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
    assert entries["foo<i>__Fi_v"].renamed is False
    assert entries["foo<i>__Fi_v"].applied_type == ("function", "void (int32_t)")
    assert entries["bar__3fooFi"].comment == "foo::bar(int)"
    # Running again adds nothing; Revert removes the comments and keeps the names.
    again = adapter.demangle_symbols(bv, Options(add_comments=True))
    assert (again.renamed, again.comments, again.types) == (0, 0, 0)
    reverted = adapter.revert(bv)
    assert (reverted.restored, reverted.changed_since, reverted.comments, reverted.types_kept) == (0, 0, 2, 1)
    assert bv.get_comment_at(0x1000) == "" and bv.get_comment_at(0x1010) == ""
    assert _by_raw(bv)["foo<i>__Fi_v"].short_name == "foo<int>(int)"
    assert not adapter.has_state(bv)


def test_types_turned_on_later_reach_symbols_renamed_earlier(bn):
    bv = _view(bn, ["foo<i>__Fi_v"], platform="linux-x86", functions=True)
    first = adapter.demangle_symbols(bv, Options(apply_types=False))
    assert (first.renamed, first.types) == (1, 0)
    second = adapter.demangle_symbols(bv, Options())
    assert (second.renamed, second.unchanged, second.types) == (0, 1, 1)
    assert str(bv.get_function_at(0x1000).type) == "void (int32_t)"
    (entry,) = adapter.load_state(bv)[0]
    # Still recorded as a rename (with the type), so Revert restores the raw name.
    assert entry.renamed is True and entry.applied_type == ("function", "void (int32_t)")
    adapter.revert(bv)
    assert _by_raw(bv)["foo<i>__Fi_v"].short_name == "foo<i>__Fi_v"


def test_nothing_to_annotate_changes_nothing(bn):
    bv = _view(bn, [], platform="linux-x86")
    _automatic_symbol(bn, bv, 0x1000, "bar__3fooFi")
    summary = adapter.demangle_symbols(bv, Options())  # no comments; no type for foo::bar
    assert (summary.renamed, summary.unchanged, summary.comments, summary.types) == (0, 1, 0, 0)
    assert bv.undo_stack == [] and not adapter.has_state(bv)
    off = adapter.demangle_symbols(bv, Options(apply_types=False))
    assert off.unchanged == 1 and bv.undo_stack == []


def test_demangle_symbol_here_annotates_an_already_demangled_symbol(bn):
    bv = _view(bn, [], platform="linux-x86")
    _automatic_symbol(bn, bv, 0x1000, "foo<i>__Fi_v")
    bv.add_function(0x1000)
    outcome = adapter.demangle_symbol_at(bv, 0x1000, Options(add_comments=True))
    assert outcome.renamed == [] and [result.full for _, result in outcome.annotated] == ["void foo<int>(int)"]
    assert (outcome.comments, outcome.types) == (1, 1)
    assert bv.get_comment_at(0x1000) == "void foo<int>(int)"
    # Nothing left to do: the reason is given.
    again = adapter.demangle_symbol_at(bv, 0x1000, Options(add_comments=True))
    assert again.annotated == [] and again.skipped == [("foo<i>__Fi_v", "it is already demangled this way")]
    assert adapter.revert(bv).comments == 1


# ----------------------------------------------------- the binary decides first


def test_demangle_symbol_here_uses_the_votes_of_the_whole_binary(bn):
    # A C++Builder program; automatic demangling wrote Button1Click as a Delphi path early on.
    bv = _view(bn, ["___CPPdebugHook", "@note@raise$qv"])
    _automatic_symbol(bn, bv, 0x1100, BUTTON_CLICK)
    outcome = adapter.demangle_symbol_at(bv, 0x1100, Options())
    assert [result.full for _, result in outcome.renamed] == ["__fastcall Unit1::TForm1::Button1Click(System::TObject *)"]
    assert adapter.load_state(bv)[1]["borland"] == BORLAND  # recorded like Demangle All Symbols does
    # A Delphi package: the linker procedure votes for Delphi paths.
    delphi = _view(bn, ["@System@@LStrAsg$qqrpvpxv"])
    _automatic_symbol(bn, delphi, 0x1100, BUTTON_CLICK, Options(borland_style=BORLAND))
    outcome = adapter.demangle_symbol_at(delphi, 0x1100, Options())
    assert [result.full for _, result in outcome.renamed] == ["Unit1.TForm1.Button1Click(TObject)"]


def test_binary_context_is_cached_until_the_symbols_change(bn, monkeypatch):
    bv = _view(bn, ["@System@@LStrAsg$qqrpvpxv", "get__2T1"])
    calls = []
    real = adapter.survey

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(adapter, "survey", counting)
    first = adapter.binary_context(bv, Options())
    assert first.voted == {"borland": DELPHI}
    assert adapter.binary_context(bv, Options()) is first and len(calls) == 1
    adapter.binary_context(bv, Options(borland_style=BORLAND))  # other options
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
    views = [_view(bn, ["@System@@LStrAsg$qqrpvpxv"]) for _ in range(4)]
    for bv in views:
        assert adapter.binary_context(bv, Options()).voted == {"borland": DELPHI}
    assert len(adapter._contexts) <= 2


def test_progress_and_cancellation_of_the_binary_scan(bn):
    bv = _view(bn, ["bar__3fooFi"], platform="linux-x86")
    seen = []
    adapter.demangle_symbol_at(bv, 0x1000, Options(), progress=seen.append)
    assert "Legacy Demangler: reading names (100%)" in seen
    other = _view(bn, ["bar__3fooFi"], platform="linux-x86")
    with pytest.raises(Cancelled):
        adapter.describe_name("get__2T1", Options(), bv=other, is_cancelled=lambda: True)


# --------------------------------------------------------------- preview dry run


def test_preview_shows_types_and_comments_it_would_add(bn):
    bv = _view(bn, ["foo<i>__Fi_v", "bar__3fooFi"], platform="linux-x86", functions=True)
    _import_symbol(bn, bv, 0x1200, "qux<i>__Fi_v")
    bv.set_comment_at(0x1010, "mine")
    markdown, plain, count = adapter.collect_report(bv, Options(add_comments=True))
    assert count == 3
    assert (
        "3 mangled symbols: 3 will be renamed. 2 types would be applied. 2 signature comments would be added."
        in markdown
    )
    assert "| will be renamed | `void (int32_t)` |" in markdown
    assert "| will be renamed | `void (int32_t)*` |" in markdown
    assert "    type to apply: void (int32_t)" in plain
    # The preview is exact: the command then does what it listed.
    summary = adapter.demangle_symbols(bv, Options(add_comments=True))
    assert (summary.renamed, summary.types, summary.comments) == (3, 2, 2)
    markdown, _, _ = adapter.collect_report(bv, Options(add_comments=True))
    assert "3 mangled symbols: 3 already demangled this way." in markdown
    assert "Type to apply" not in markdown
    # Types are only listed when the setting applies them.
    fresh = _view(bn, ["foo<i>__Fi_v"], platform="linux-x86", functions=True)
    assert "Type to apply" not in adapter.collect_report(fresh, Options(apply_types=False))[0]


# ---------------------------------------------- automatic mode: runtime, classes


def test_automatic_demangler_notes_cpp_builder_runtime_names(bn):
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]
    bv = _view(bn, [], platform="windows-x86")
    config = _config(bn, bv)
    # Without evidence the Delphi-looking first rendering wins...
    other = _view(bn, [], platform="windows-x86")
    assert str(bn.demangle_any(BUTTON_CLICK, _config(bn, other)).name) == "Unit1.TForm1.Button1Click(TObject)"
    # ...the C++Builder runtime is claimed only to be noted, then declined.
    assert demangler.is_mangled_string("___CPPdebugHook")
    assert bn.demangle_any("___CPPdebugHook", config) is None
    assert str(bn.demangle_any(BUTTON_CLICK, config).name) == "Unit1::TForm1::Button1Click(System::TObject *)"
    # Not claimed when no Borland scheme is demangled automatically.
    assert adapter.demangler_class(Options(schemes=(CODEWARRIOR,)))().is_mangled_string("___CPPdebugHook") is False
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


def test_automatic_demangler_claims_codewarrior_template_functions(bn):
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]
    for name in ("foo<i>__Fi_v", "foo<PUi>__FPUi_v"):
        assert demangler.is_mangled_string(name), name
    result = bn.demangle_any("foo<i>__Fi_v", _config(bn, _view(bn, [], platform="linux-x86")))
    assert str(result.name) == "foo<int>(int)" and str(result.type) == "void (int32_t)"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("__ct__3FooFv", "Foo::Foo()"),
        ("__ls__FR7ostreamPCc", "operator<<(ostream&, const char*)"),
        ("___ct__3FooFv", "Foo::Foo()"),
        ("___dt__3FooFv", "Foo::~Foo()"),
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


# ------------------------------------------------------------- array sizes


@pytest.mark.parametrize(
    "raw",
    [
        "foo__FPA18446744073709551615_i",
        "foo__FPA99999999999_i",  # 400 GB
        "foo__FPA99999999999_A99999_i",  # an acceptable row, too many of them
    ],
)
def test_array_counts_from_names_are_checked(bn, raw):
    platform = bn.make_platform("linux-x86")
    (result,) = [result for result in candidates(raw) if result.scheme == CODEWARRIOR]
    assert adapter.to_bn_type(result, platform, guess_prototypes=True) is None


@pytest.mark.parametrize("size", ["-5", "", "0", "1e3", "99999999999"])
def test_array_variables_of_invalid_or_huge_size_are_not_built(bn, size):
    platform = bn.make_platform("linux-x86")
    result = Demangled(CODEWARRIOR, "x", "x", "x", KIND_DATA, signature=Signature(variable=Array(Named("int"), size)))
    assert adapter.to_bn_type(result, platform) is None


def test_reasonable_arrays_are_still_applied(bn):
    platform = bn.make_platform("windows-x86")
    (cw,) = [result for result in candidates("foo__FPA4_i") if result.scheme == CODEWARRIOR]
    assert str(adapter.to_bn_type(cw, platform, guess_prototypes=True)) == "void (int32_t[4]*)"
    # An array parameter is still a pointer to its first element, whatever its count.
    (param,) = [result for result in candidates("foo__FA99999999_i_v") if result.scheme == CODEWARRIOR]
    assert str(adapter.to_bn_type(param, platform)) == "void (int32_t*)"


# ------------------------------------------------------- caches stay small


def test_automatic_names_are_recognised_from_digests(bn):
    bv = _view(bn, [], platform="linux-x86")
    _automatic_symbol(bn, bv, 0x1000, "get__2T1")
    (sym,) = bv.get_symbols()
    assert adapter._classify(sym, {}, Options())[0] == adapter.AUTOMATIC
    assert all(isinstance(item, bytes) and len(item) == 16 for item in adapter._automatic_names("get__2T1", False, False))
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1010, "other", "other", "bar__3fooFi"))
    assert adapter._classify(bv.get_symbols()[1], {}, Options())[0] == adapter.OTHER


def test_the_automatic_lookup_cache_keeps_only_small_results(bn):
    cls = adapter.demangler_class(Options())
    cls.register()
    cache = cls.lookup_cache
    assert bn.demangle_any("bar__3fooFi") is not None
    assert len(cache) == 1
    assert bn.demangle_any("bar__3fooFi") is not None
    assert len(cache) == 1
    # About 8,500 characters of C++ (and 15,000 of Delphi): recomputed when asked again, never kept.
    level = "i"
    for _ in range(4):
        level = "pq" + level + "t1" * 3 + "$v"
    big = "@f$q" + level + "t1" * 3
    assert bn.demangle_any(big) is not None
    assert len(cache) == 1
    assert cls.lookup(big, Options().schemes, False, False)
    assert len(cache) == 1


# ----------------------------------------------- automatic mode: hostile names


def _nested_borland(identifier: str, depth: int = 12) -> str:
    """Template arguments naming templates naming ...: up to the step cap, the parser re-reads every prefix."""
    inner = f"@{identifier}$qv"
    for _ in range(depth):
        inner = "@%A$ipv$" + inner + "%@g$qv"
    return inner


def _big_borland(identifier: str = "f") -> str:
    """About 8,500 characters of C++ (and 15,000 of Delphi): too large for the automatic lookup cache."""
    level = "i"
    for _ in range(4):
        level = "pq" + level + "t1" * 3 + "$v"
    return f"@{identifier}$q" + level + "t1" * 3


def _count_candidates(monkeypatch):
    """Record ``(name, max_steps)`` for every parse the automatic demangler starts."""
    calls = []
    real = adapter.candidates

    def counting(name, *args, **kwargs):
        calls.append((name, kwargs.get("max_steps")))
        return real(name, *args, **kwargs)

    monkeypatch.setattr(adapter, "candidates", counting)
    return calls


def test_automatic_demangler_bounds_hostile_names(bn, monkeypatch):
    budgets = []

    class Recording(reader.Budget):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            budgets.append(self)

    for module in (borland, codewarrior, delphi):
        monkeypatch.setattr(module, "Budget", Recording)
    calls = _count_candidates(monkeypatch)
    cls = adapter.demangler_class(Options())
    cls.register()
    demangler = bn.Demangler._registered_demanglers[-1]
    # Before the small budget: about 0.4 s per nested name and 1 s per pointer run, all while a binary loads.
    hostile = [_nested_borland(f"f{index}") for index in range(50)]
    hostile += [f"f{index}__F" + "P" * 16_350 + "i_v" for index in range(10)]
    start = time.perf_counter()
    for name in hostile:
        assert len(name) <= MAX_SYMBOL_LENGTH
        budgets.clear()
        assert not demangler.is_mangled_string(name)
        assert demangler.demangle(name, None) is None
        # The charge that hits the cap may overshoot it once: by one scan of the name or one output check.
        assert all(budget.steps <= automatic_steps(len(name)) + len(name) + 256 for budget in budgets), name[:40]
    elapsed = time.perf_counter() - start
    # Each name is parsed once (both underscore modes and demangle() share the result), with the small budget.
    assert calls == [(name, automatic_steps(len(name))) for name in hostile]
    if PERF:
        assert elapsed < 1.0
    # Real names give the same results as with the commands' budget.
    schemes = Options().schemes
    for name in ("bar__3fooFi", BUTTON_CLICK, "@Classes@TList@Add$qqrpv", "foo<i>__Fi_v", _big_borland()):
        expected = tuple(item for item in candidates(name, schemes) if plausible_for_automatic(item))
        assert expected and cls.lookup(name, schemes, False, False) == expected, name


def test_automatic_lookup_parses_a_name_once_unless_the_underscore_matters(bn, monkeypatch):
    calls = _count_candidates(monkeypatch)
    cls = adapter.demangler_class(Options())  # leading underscore "auto": both forms are asked for
    demangler = cls()
    assert not demangler.is_mangled_string("@Foo@bar$qZ")
    assert len(cls.lookup_cache) == 1
    assert [name for name, _ in calls] == ["@Foo@bar$qZ"]
    # A CodeWarrior name starting with "_" is read both ways.
    assert demangler.is_mangled_string("___ct__3FooFv")  # valid once the underscore is stripped
    assert len(cls.lookup_cache) == 3
    assert [name for name, _ in calls] == ["@Foo@bar$qZ", "___ct__3FooFv", "___ct__3FooFv"]
    # Without CodeWarrior the underscore changes nothing.
    borland_only = adapter.demangler_class(Options(schemes=(BORLAND, DELPHI)))
    assert not borland_only().is_mangled_string("___ct__3FooFv")
    assert len(borland_only.lookup_cache) == 1


def test_automatic_demangle_reuses_the_latest_large_result(bn, monkeypatch):
    calls = _count_candidates(monkeypatch)
    cls = adapter.demangler_class(Options())
    demangler = cls()
    big, other = _big_borland("f"), _big_borland("g")
    assert demangler.is_mangled_string(big)
    assert demangler.demangle(big, None) is not None
    assert [name for name, _ in calls] == [big]  # demangle() did not parse it again
    assert len(cls.lookup_cache) == 0  # the cache itself keeps only small results
    assert demangler.is_mangled_string(other)
    assert demangler.demangle(big, None) is not None
    assert [name for name, _ in calls] == [big, other, big]  # only the latest large result is kept
    assert len(cls.lookup_cache) == 0


def test_look_up_here_reuses_the_menu_check(bn, monkeypatch):
    adapter._is_mangled.cache_clear()
    calls = []
    real = adapter.candidates_for

    def counting(name, options, **kwargs):
        calls.append((name, kwargs.get("max_steps")))
        return real(name, options, **kwargs)

    monkeypatch.setattr(adapter, "candidates_for", counting)
    bv = _view(bn, ["main", "bar__3fooFi"], platform="linux-x86", functions=True)
    bv.add_code_ref(0x1004, 0x1010)
    hostile = _nested_borland("f")
    bv.define_auto_symbol(bn.Symbol(bn.SymbolType.FunctionSymbol, 0x1100, hostile))
    try:
        assert adapter.has_mangled_symbol_at(bv, 0x1004, Options())  # the menu's is_valid check
        assert calls == [("bar__3fooFi", automatic_steps(len("bar__3fooFi")))]
        assert adapter.mangled_name_at(bv, 0x1004, Options()) == "bar__3fooFi"
        assert len(calls) == 1  # Look Up Mangled Name Here did not parse the name again
        assert not adapter.has_mangled_symbol_at(bv, 0x1100, Options())
        assert adapter.mangled_name_at(bv, 0x1100, Options()) is None
        assert calls[1:] == [(hostile, automatic_steps(len(hostile)))]
    finally:
        adapter._is_mangled.cache_clear()


# ------------------------------------------------------ unexpected API errors


def test_unexpected_type_errors_are_logged_once(bn, monkeypatch):
    monkeypatch.setattr(adapter, "_type_errors_logged", set())

    def broken(*args, **kwargs):
        raise TypeError("function() got an unexpected keyword argument")

    monkeypatch.setattr(bn.Type, "function", staticmethod(broken))
    platform = bn.make_platform("linux-x86")
    result = demangle_one("foo<i>__Fi_v")
    assert adapter.to_bn_type(result, platform) is None
    assert adapter.to_bn_type(result, platform) is None
    warnings = bn.log.find("warn", "could not build a type for foo<i>__Fi_v")
    assert warnings == ["could not build a type for foo<i>__Fi_v: TypeError: function() got an unexpected keyword argument"]


# ------------------------------------------------- hostile records and names


def test_deep_pointer_types_are_unsupported_not_a_recursion_error(bn, monkeypatch):
    monkeypatch.setattr(adapter, "_type_errors_logged", set())
    platform = bn.make_platform("windows-x86")
    shallow = codewarrior.parse_codewarrior("f__F" + "P" * 8 + "i_v")
    assert str(adapter.to_bn_type(shallow, platform)) == "void (int32_t********)"
    for name in ("f__F" + "P" * 1000 + "i_v", "g__F" + "P" * 900 + "i_v", "h__F" + ("P" * 1020 + "F") * 15 + "i" + "_v" * 16):
        assert adapter.to_bn_type(codewarrior.parse_codewarrior(name), platform) is None
    assert not bn.log.find("warn", "could not build a type")
    assert adapter._type_errors_logged == set()


def test_has_state_remembers_the_answer_for_a_large_record(bn, monkeypatch):
    from legacy_demangler.core import state

    entry = [0x1000, "bar__3fooFi" + "x" * 100, "foo::bar", "foo::bar(int)", CODEWARRIOR, None]
    applied = [[0x1000 + index] + entry[1:] for index in range(3000)]
    record = json.dumps({"version": 1, "applied": applied, "preferences": {}})
    assert len(record) >= adapter.STATE_MEMO_MIN_LENGTH
    calls = []
    real = state.loads

    def counting(text):
        calls.append(len(text))
        return real(text)

    monkeypatch.setattr(state, "loads", counting)
    bv = _view(bn, [])
    bv.store_metadata(adapter.STATE_KEY, record)
    assert adapter.has_state(bv) and adapter.has_state(bv) and adapter.has_state(bv)
    assert len(calls) == 1  # the menu check parsed the large record once
    # A changed record of the same length is parsed again.
    newer = record.replace('"version":1', '"version":2').replace('"version": 1', '"version": 2')
    assert newer != record and len(newer) == len(record)
    bv.store_metadata(adapter.STATE_KEY, newer)
    assert not adapter.has_state(bv) and not adapter.has_state(bv)
    assert len(calls) == 2
    bv.store_metadata(adapter.STATE_KEY, record)
    assert adapter.has_state(bv)
    assert len(calls) == 2
    # Small records are always parsed (they are cheap).
    bv.store_metadata(adapter.STATE_KEY, json.dumps({"version": 1, "applied": applied[:1]}))
    assert adapter.has_state(bv) and adapter.has_state(bv)
    assert len(calls) == 4


def _retained_by(call, count=48):
    """Bytes still allocated after ``call`` ran on ``count`` long names that the caller then dropped."""
    import gc
    import tracemalloc

    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        for index in range(count):
            name = "_Z3foo" + "i" * 16_000 + str(index)
            call(name)
            del name
        gc.collect()
        return tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()


def test_name_caches_keep_digests_not_names(bn):
    adapter._automatic_names.cache_clear()
    adapter._is_mangled.cache_clear()
    schemes = Options().schemes
    cls = adapter.demangler_class(Options())
    try:
        # 48 names of 16,000 characters are 768,000 bytes: none of them may stay behind.
        assert _retained_by(lambda name: adapter._automatic_names(name, False, False)) < 200_000
        assert _retained_by(lambda name: adapter._is_mangled(name, schemes, False, False)) < 200_000
        assert _retained_by(lambda name: cls.lookup(name, schemes, False, False)) < 200_000
        assert len(cls.lookup_cache) == 48  # still cached, by digest
        assert all(isinstance(key[0], bytes) and len(key[0]) == 16 for key in cls.lookup_cache)
    finally:
        adapter._automatic_names.cache_clear()
        adapter._is_mangled.cache_clear()

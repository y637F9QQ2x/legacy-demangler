"""Delphi rendering of Borland-mangled symbols (as found in Delphi package exports)."""

from __future__ import annotations

import os
import time

import pytest

import legacy_demangler.core.delphi as delphi
from legacy_demangler.core.borland import parse_borland_symbol
from legacy_demangler.core.delphi import (
    delphi_type,
    demangle_delphi,
    looks_like_delphi,
    parse_delphi,
    with_known_classes,
)
from legacy_demangler.core.declarator import Array, Function, MemberPointer, Named, Pointer
from legacy_demangler.core.errors import LimitExceeded, ParseError
from legacy_demangler.core.model import CC_FASTCALL, CC_STDCALL, DELPHI, KIND_DATA, KIND_FUNCTION, KIND_SPECIAL


def cls(*parts: str) -> str:
    """A length-prefixed Borland class name (``14System@TObject``)."""
    text = "@".join(parts)
    return f"{len(text)}{text}"


VECTORS = [
    ("@System@TObject@Free$qqrv", "System.TObject.Free()", "System.TObject.Free"),
    ("@System@TObject@$bctr$qqrv", "System.TObject.Create()", "System.TObject.Create"),
    ("@System@TObject@$bdtr$qqrv", "System.TObject.Destroy()", "System.TObject.Destroy"),
    ("@System@@LStrAsg$qqrpvpxv", "System.@LStrAsg(Pointer, Pointer)", "System.@LStrAsg"),
    ("@System@@HandleFinally$qqrv", "System.@HandleFinally()", "System.@HandleFinally"),
    ("@Classes@TList@Add$qqrpv", "Classes.TList.Add(Pointer)", "Classes.TList.Add"),
    ("@Classes@TList@Get$qqri", "Classes.TList.Get(Integer)", "Classes.TList.Get"),
    (
        "@Sysutils@Format$qqrx17System@AnsiStringpx14System@TVarRecxi",
        "Sysutils.Format(const AnsiString, const array of const)",
        "Sysutils.Format",
    ),
    ("@Sysutils@IntToStr$qqri", "Sysutils.IntToStr(Integer)", "Sysutils.IntToStr"),
    ("@Sysutils@IntToStr$qqrj", "Sysutils.IntToStr(Int64)", "Sysutils.IntToStr"),
    ("@Forms@TApplication@Run$qqrv", "Forms.TApplication.Run()", "Forms.TApplication.Run"),
    ("@Forms@Application", "Forms.Application", "Forms.Application"),
    (
        "@System@Sysutils@Exception@$bctr$qqrx20System@UnicodeString",
        "System.Sysutils.Exception.Create(const string)",
        "System.Sysutils.Exception.Create",
    ),
    ("@%Set$tc$iuc$0$iuc$255%@$bctr$qqrv", "Set<AnsiChar, 0, 255>.Create()", "Set<AnsiChar, 0, 255>.Create"),
    ("@Foo@$oi$xqv", "Foo.operator int(); cdecl", "Foo.operator int"),
    ("@Foo@$badd$qqrv", "Foo.operator+()", "Foo.operator+"),
]


@pytest.mark.parametrize("mangled, expected, name", VECTORS, ids=[v[0] for v in VECTORS])
def test_delphi_renderings(mangled, expected, name):
    result = parse_delphi(mangled)
    assert result.full == expected
    assert result.name == name
    assert result.full == result.name + result.parameters
    assert result.scheme == DELPHI
    assert result.separator == "."
    assert demangle_delphi(mangled) == expected


def test_overloads_differ_in_the_full_name():
    first = parse_delphi("@Sysutils@IntToStr$qqri")
    second = parse_delphi("@Sysutils@IntToStr$qqrj")
    assert first.name == second.name
    assert first.full != second.full


@pytest.mark.parametrize(
    "parameters, expected",
    [
        ("i", "Integer"),
        ("ui", "Cardinal"),
        ("c", "AnsiChar"),
        ("zc", "ShortInt"),
        ("uc", "Byte"),
        ("s", "SmallInt"),
        ("us", "Word"),
        ("l", "Longint"),
        ("ul", "LongWord"),
        ("uj", "UInt64"),
        ("f", "Single"),
        ("d", "Double"),
        ("g", "Extended"),
        ("o", "Boolean"),
        ("b", "WideChar"),
        ("pv", "Pointer"),
        ("pc", "PAnsiChar"),
        ("pxc", "PAnsiChar"),
        ("pb", "PWideChar"),
        ("ppv", "^Pointer"),
        ("pi", "^Integer"),
        ("ri", "var Integer"),
        ("rxi", "const Integer"),
        ("xi", "const Integer"),
        ("r" + cls("System", "AnsiString"), "var AnsiString"),
        (cls("System", "UnicodeString"), "string"),
        ("x" + cls("System", "WideString"), "const WideString"),
        (cls("System", "Variant"), "Variant"),
        ("p" + cls("System", "TObject"), "TObject"),
        ("p" + cls("Classes", "TComponent"), "TComponent"),
        ("p" + cls("Types", "PRect"), "^PRect"),
        (cls("System", "%DynamicArray$t" + cls("System", "TObject") + "%"), "array of TObject"),
        (cls("System", "%Set$t" + cls("Classes", "TShiftState") + "$iuc$0$iuc$7%"), "set of TShiftState"),
        (cls("System", "%SmallString$iuc$255%"), "ShortString"),
        (cls("System", "%DelphiInterface$t" + cls("Classes", "IStream") + "%"), "IStream"),
        ("pqqrpv$v", "procedure(Pointer)"),
        ("pqqrv$v", "procedure"),
        ("pqqrv$i", "function: Integer"),
        ("pqqsi$v", "procedure(Integer); stdcall"),
        ("pqi$v", "procedure(Integer); cdecl"),
        ("pa4$i", "^array[0..3] of Integer"),
        ("pa$i", "^array of Integer"),
        ("px" + cls("Foo", "SRec") + "i", "^SRec, Integer"),
        ("ii", "Integer, Integer"),
        ("e", "..."),
    ],
)
def test_parameter_types(parameters, expected):
    assert parse_delphi(f"@Unit@Routine$qqr{parameters}").parameters == f"({expected})"


def test_open_arrays():
    open_array = "px" + cls("System", "TVarRec") + "xi"
    assert parse_delphi(f"@Sysutils@Format$qqr{open_array}").parameters == "(const array of const)"
    assert parse_delphi("@Unit@Sum$qqrpxixi").parameters == "(const array of Integer)"
    # A plain const Integer without a preceding pointer is not an open array.
    assert parse_delphi("@Unit@Sum$qqrxixi").parameters == "(const Integer, const Integer)"
    assert parse_delphi("@Unit@Sum$qqrpixi").parameters == "(^Integer, const Integer)"


def test_non_register_conventions_are_appended():
    assert parse_delphi("@Windows@Foo$qqsii").full == "Windows.Foo(Integer, Integer); stdcall"
    assert parse_delphi("@Unit@Foo$qi").full == "Unit.Foo(Integer); cdecl"
    assert parse_delphi("@Unit@Foo$qqfi").full == "Unit.Foo(Integer); fortran"


def test_generics_use_delphi_spelling():
    result = parse_delphi("@System@Generics@Collections@%TList__1$ti%@Add$qqri")
    assert result.full == "System.Generics.Collections.TList<Integer>.Add(Integer)"
    nested = parse_delphi("@Unit@%TDictionary__2$t" + cls("System", "UnicodeString") + "$tpv%@Clear$qqrv")
    assert nested.name == "Unit.TDictionary<string, Pointer>.Clear"
    assert parse_delphi("@%vector$ti$t" + cls("std", "%allocator$ti%") + "%@clear$qv").name == (
        "vector<Integer, allocator<Integer>>.clear"
    )


def test_template_values():
    assert parse_delphi("@%Bar$io$1%@baz").name == "Bar<True>.baz"
    assert parse_delphi("@%Bar$io$0%@baz").name == "Bar<False>.baz"
    assert parse_delphi("@%Bar$io$5%@baz").name == "Bar<5>.baz"
    assert parse_delphi("@%Bar$ic$65%@baz").name == "Bar<'A'>.baz"
    assert parse_delphi("@%Bar$ib$39%@baz").name == "Bar<#39>.baz"
    assert parse_delphi("@%Bar$ic$10%@baz").name == "Bar<#10>.baz"
    assert parse_delphi("@%Bar$i" + cls("Unit", "TColor") + "$2%@baz").name == "Bar<TColor(2)>.baz"
    assert parse_delphi("@%Bar$ipqv$v$@foo$qv%@baz").name == "Bar<@foo>.baz"
    assert parse_delphi("@%Bar$ir3Foo$@obj%@baz").name == "Bar<obj>.baz"


def test_type_information():
    result = parse_delphi("@$xp$" + cls("Classes", "TList"))
    assert result.full == result.name == "TypeInfo(Classes.TList)"
    assert result.kind == KIND_SPECIAL
    assert parse_delphi("@$xp$i").full == "TypeInfo(Integer)"
    assert parse_delphi("@$xt$" + cls("Classes", "TList")).full == "Classes.TList type descriptor"
    assert parse_delphi("@$xt$p3Foo").full == "^Foo type descriptor"


def test_components_use_dots():
    assert parse_delphi("@Classes@TList@Add$qqrpv").components == ("Classes", "TList", "Add")
    assert parse_delphi("@System@@LStrAsg$qqrpvpxv").components == ("System", "@LStrAsg")


def test_kinds():
    assert parse_delphi("@Classes@TList@Add$qqrpv").kind == KIND_FUNCTION
    assert parse_delphi("@Forms@Application").kind == KIND_DATA
    vtable = parse_delphi("@@Classes@TList@3")
    assert vtable.kind == KIND_SPECIAL
    assert vtable.full == "Classes.TList virtual table"


def test_signatures():
    # Unit.Class.Method and Unit.Namespace.Routine look alike: the name alone
    # does not tell whether there is a hidden Self.
    method = parse_delphi("@Classes@TList@Add$qqrpv").signature
    assert method.member is None and method.owner is None and method.scope == "Classes::TList"
    assert method.convention == CC_FASTCALL
    assert method.parameters == (Pointer(Named("void")),)
    assert method.result is None
    routine = parse_delphi("@Sysutils@IntToStr$qqri").signature
    assert routine.member is False and routine.owner is None and routine.scope == "Sysutils"
    assert parse_delphi("@System@@LStrAsg$qqrpvpxv").signature.member is False
    assert parse_delphi("@Windows@Foo$qqsii").signature.convention == CC_STDCALL
    assert parse_delphi("@Unit@Routine$qqrv").signature.parameters == ()
    data = parse_delphi("@Forms@Application").signature
    assert data.variable is None and data.member is False
    assert parse_delphi("@$xp$i").signature is None


def test_delphi_type_fallbacks():
    assert delphi_type(MemberPointer("Foo", Named("int"))) == "int Foo::*"
    assert delphi_type(Pointer(Named("int"), "far *")) == "int far *"
    assert delphi_type(Function((Named("int"),), Named("void"), "__fastcall")) == "procedure(Integer)"
    assert delphi_type(Array(Named("int"), "2")) == "array[0..1] of Integer"
    assert delphi_type(Named("Unit::TThing")) == "TThing"
    assert delphi_type(Pointer(Named("Unit::TThing"))) == "TThing"
    assert delphi_type(Pointer(Pointer(Named("int")))) == "^^Integer"


@pytest.mark.parametrize(
    "mangled, expected",
    [
        ("@System@@LStrAsg$qqrpvpxv", True),
        ("@Classes@TList@Add$qqrpv", True),
        ("@System@TObject@$bctr$qqrv", True),
        ("@Sysutils@IntToStr$qqri", True),
        ("@$xp$13Classes@TList", True),
        ("@$xt$13Classes@TList", False),
        ("@note@raise$qv", False),
        ("@Forms@Application", False),
        ("@TForm1@Button1Click$qqrp14System@TObject", False),
        ("@Classes@TList@Add$qpv", False),
        ("@Classes@TList@Add$qqspv", False),
        ("@@Classes@TList@3", False),
        ("@Classes@TFoo@$badd$qqrv", False),
        ("@IntToStr$qqri", False),
        ("@%Set$tc%@Foo$qqrv", False),
        ("@std@Foo$qqrv", False),
    ],
)
def test_looks_like_delphi(mangled, expected):
    _, symbol = parse_borland_symbol(mangled)
    assert looks_like_delphi(symbol) is expected


@pytest.mark.parametrize(
    "mangled", ["", "Classes.TList.Add", "System.@LStrAsg", "@", "@Foo$qX", "$Unit_TClass_Method", "@$xq$i", "@$xp$", "@$xt$ix"]
)
def test_invalid_or_unmangled(mangled):
    assert demangle_delphi(mangled) is None
    with pytest.raises(ParseError):
        parse_delphi(mangled)


# ------------------------------------------------- namespaced units and classes


def test_namespaced_unit_routines_have_no_self():
    """Since Delphi XE2 unit names are dotted: three components need not be a method."""
    for name in ("@System@Sysutils@IntToStr$qqri", "@System@Classes@FindClass$qqrx20System@UnicodeString"):
        result = parse_delphi(name)
        assert result.signature.member is None, name
        assert result.signature.owner is None, name
    assert parse_delphi("@System@Sysutils@IntToStr$qqri").signature.scope == "System::Sysutils"


def test_constructors_destructors_and_virtual_tables_prove_classes():
    ctor = parse_delphi("@System@Classes@TList@$bctr$qqrv")
    assert ctor.defines_class == "System::Classes::TList"
    assert ctor.signature.member is True and ctor.signature.owner == "System::Classes::TList"
    assert parse_delphi("@System@TObject@$bdtr$qqrv").defines_class == "System::TObject"
    assert parse_delphi("@@Classes@TList@3").defines_class == "Classes::TList"
    # Ordinary routines, data and RTTI prove nothing.
    assert parse_delphi("@Classes@TList@Add$qqrpv").defines_class == ""
    assert parse_delphi("@Forms@Application").defines_class == ""
    assert parse_delphi("@$xp$" + cls("Classes", "TList")).defines_class == ""


def test_with_known_classes():
    method = parse_delphi("@System@Classes@TList@Add$qqrpv")
    routine = parse_delphi("@System@Sysutils@IntToStr$qqri")
    classes = frozenset({"System::Classes::TList"})
    promoted = with_known_classes(method, classes)
    assert promoted.signature.member is True and promoted.signature.owner == "System::Classes::TList"
    assert promoted.full == method.full and promoted.name == method.name
    # A unit namespace is never a class; nothing proven, nothing changed.
    assert with_known_classes(routine, classes) is routine
    assert with_known_classes(method, frozenset()) is method
    # Certain memberships, data, specials and other schemes are left alone.
    ctor = parse_delphi("@System@Classes@TList@$bctr$qqrv")
    assert with_known_classes(ctor, classes) is ctor
    data = parse_delphi("@Forms@Application")
    assert with_known_classes(data, frozenset({"Forms"})) is data
    typeinfo = parse_delphi("@$xp$" + cls("Classes", "TList"))
    assert with_known_classes(typeinfo, classes) is typeinfo
    from legacy_demangler.core.borland import parse_borland

    cpp = parse_borland("@System@Classes@TList@Add$qqrpv")
    assert cpp.signature.member is None
    assert with_known_classes(cpp, classes) is cpp  # C++ classes have static members


def test_type_descriptors_of_pointers_keep_unit_and_pointer():
    assert parse_delphi("@$xt$p" + cls("Classes", "TList")).full == "^Classes.TList type descriptor"
    assert parse_delphi("@$xt$" + cls("Classes", "TList")).full == "Classes.TList type descriptor"
    assert parse_delphi("@$xt$pp" + cls("Classes", "TList")).full == "^^Classes.TList type descriptor"
    assert parse_delphi("@$xt$x" + cls("Classes", "TList")).full == "const Classes.TList type descriptor"
    # Well-known System types keep their Delphi alias; pointer aliases stay.
    assert parse_delphi("@$xt$" + cls("System", "UnicodeString")).full == "string type descriptor"
    assert parse_delphi("@$xt$p" + cls("System", "UnicodeString")).full == "^string type descriptor"
    assert parse_delphi("@$xt$pv").full == "Pointer type descriptor"
    assert parse_delphi("@$xt$pc").full == "PAnsiChar type descriptor"
    assert parse_delphi("@$xt$ppc").full == "^PAnsiChar type descriptor"
    assert parse_delphi("@$xt$i").full == "Integer type descriptor"
    assert parse_delphi("@$xt$pqqrv$v").full == "procedure type descriptor"
    assert parse_delphi("@$xt$ri").full == "var Integer type descriptor"
    assert parse_delphi("@$xt$a3$i").full == "array[0..2] of Integer type descriptor"


# --------------------------------------------------------------- amplification

PERF = os.environ.get("LEGACY_DEMANGLER_PERF") == "1"
GATE_SECONDS = 30.0


def _amplified(depth: int) -> str:
    """A 10-character-per-level name whose rendering grows about four times per level (``t1`` back-references)."""
    text = "i"
    for _ in range(depth):
        text = "pq" + text + "t1" * 3 + "$v"
    return "@f$q" + text + "t1" * 3


def test_amplified_names_below_the_output_cap_still_render():
    result = parse_delphi(_amplified(5))
    assert len(result.full) == 61424
    assert result.full.startswith("f(procedure(procedure(") and result.full.endswith("; cdecl")


@pytest.mark.parametrize("depth", [6, 12, 20])
def test_amplified_names_are_rejected_before_rendering(depth):
    name = _amplified(depth)
    start = time.perf_counter()
    with pytest.raises(LimitExceeded):
        parse_delphi(name)
    assert demangle_delphi(name) is None
    elapsed = time.perf_counter() - start
    if PERF:
        assert elapsed < 0.1


def test_rendering_errors_become_limit_exceeded(monkeypatch):
    _, symbol = parse_borland_symbol("@Classes@TList@Add$qqrpv")
    for error in (RecursionError("maximum recursion depth exceeded"), MemoryError()):

        def fail(*args, error=error):
            raise error

        monkeypatch.setattr(delphi, "_render_delphi", fail)
        with pytest.raises(LimitExceeded):
            delphi.render_delphi("@Classes@TList@Add$qqrpv", symbol)


def test_a_zero_size_array_has_no_negative_bound():
    assert delphi_type(Array(Named("int"), "0")) == "array of Integer"
    assert delphi_type(Array(Named("int"), "3")) == "array[0..2] of Integer"
    text = parse_delphi("@Unit@Proc$qpa0$i").full
    assert "..-1" not in text and "^array of Integer" in text

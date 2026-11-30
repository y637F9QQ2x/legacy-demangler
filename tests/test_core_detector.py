"""Scheme detection and the unified entry points."""

from __future__ import annotations

import pytest

import ld_vectors
from legacy_demangler.core import detector
from legacy_demangler.core.detector import (
    FOREIGN_PREFIXES,
    candidates,
    choose,
    demangle,
    demangle_any,
    detect_scheme,
    family_of,
    preferred_schemes,
)
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI, GNU_V2, SCHEMES, WATCOM


@pytest.mark.parametrize("mangled, expected, basename, short", ld_vectors.WATCOM, ids=[v[0][:50] for v in ld_vectors.WATCOM])
def test_watcom_vectors_are_detected(mangled, expected, basename, short):
    assert detect_scheme(mangled) == WATCOM
    assert demangle(mangled) == expected


@pytest.mark.parametrize("mangled, expected, short", ld_vectors.CODEWARRIOR, ids=[v[0][:50] for v in ld_vectors.CODEWARRIOR])
def test_codewarrior_vectors_are_detected(mangled, expected, short):
    assert detect_scheme(mangled) == CODEWARRIOR
    assert demangle(mangled) == expected


@pytest.mark.parametrize("mangled, expected, short", ld_vectors.GNU_V2, ids=[v[0][:50] for v in ld_vectors.GNU_V2])
def test_gnu_v2_vectors_are_detected(mangled, expected, short):
    found = candidates(mangled)
    schemes = [result.scheme for result in found]
    assert GNU_V2 in schemes
    assert set(schemes) <= {GNU_V2, CODEWARRIOR}
    assert detect_scheme(mangled, prefer={"cfront": GNU_V2}) == GNU_V2
    assert demangle(mangled, GNU_V2) == expected
    # Without a preference only names that CodeWarrior also accepts go to CodeWarrior.
    assert detect_scheme(mangled) == schemes[0]


@pytest.mark.parametrize(
    "mangled, scheme",
    [
        ("@ExampleFunction$qpiiit14boolt5p4bool", BORLAND),
        ("@xalloc@$bctr$qrx6stringui", BORLAND),
        ("@Class1@gamma", BORLAND),
        ("@Forms@Application", BORLAND),
        ("@System@@LStrAsg$qqrpvpxv", DELPHI),
        ("@Classes@TList@Add$qqrpv", DELPHI),
        ("W?a$ni", WATCOM),
        ("__imp_W?a$ni", WATCOM),
        ("__dt__6CActorFv", CODEWARRIOR),
        ("@GUARD@GetAnmPlayPolicy__Q24nw4r3g3dFQ34nw4r3g3d9AnmPolicy@policyTable", CODEWARRIOR),
        ("bar__3fooi", GNU_V2),
        ("_$_3foo", GNU_V2),
        ("_vt$foo", GNU_V2),
        ("_3foo$bar", GNU_V2),
    ],
)
def test_scheme_examples(mangled, scheme):
    assert detect_scheme(mangled) == scheme


NOT_MANGLED = [
    "main",
    "_start",
    "printf",
    "foo_bar",
    "_foo@8",
    "@foo@8",
    "__libc_start_main",
    "_GLOBAL__sub_I_main",
    "__cxa_atexit",
    "__stack_chk_fail",
    "__TMC_END__",
    "_ZN3foo3barEv",
    "_ZN9__gnu_cxx17__normal_iteratorIPiSt6vectorIiSaIiEEEC2ERKS1_",
    "__ZN3foo3barEv",
    "?foo@@YAXXZ",
    "??_7Foo@@6B@",
    "System.TObject.Free",
    "Classes.TList.Add",
    "$s4main3FooV",
    "go.itab.*os.File,io.Writer",
    "_OBJC_CLASS_$_Foo",
    "__imp___acrt_iob_func",
    "__x86_indirect_thunk_rax",
    "ada__text_io__put_line__2",
    "W?",
    "",
    "foo bar",
    "fée__Fi",
]


@pytest.mark.parametrize("name", NOT_MANGLED)
def test_plain_names_are_not_detected(name):
    assert detect_scheme(name) is None
    assert demangle(name) is None
    assert candidates(name) == []


@pytest.mark.parametrize("prefix", FOREIGN_PREFIXES)
def test_foreign_prefixes_are_never_claimed(prefix):
    assert candidates(prefix + "3foo__Fi") == []


def test_non_string_input():
    assert candidates(None) == []
    assert detect_scheme(42) is None  # type: ignore[arg-type]


def test_candidates_order_and_filter():
    name = "foo__Fi"
    assert [result.scheme for result in candidates(name)] == [CODEWARRIOR, GNU_V2]
    assert [result.scheme for result in candidates(name, [GNU_V2])] == [GNU_V2]
    assert candidates(name, []) == []
    assert [result.scheme for result in candidates("@Classes@TList@Add$qqrpv")] == [DELPHI, BORLAND]
    assert [result.scheme for result in candidates("@xmsg@raise$qv")] == [BORLAND, DELPHI]
    assert [result.scheme for result in candidates("@xmsg@raise$qv", [DELPHI])] == [DELPHI]
    assert [result.scheme for result in candidates("@xmsg@raise$qv", [BORLAND])] == [BORLAND]


def test_unknown_schemes_are_rejected():
    with pytest.raises(ValueError):
        candidates("foo__Fi", ["msvc"])
    with pytest.raises(ValueError):
        family_of("msvc")
    with pytest.raises(ValueError):
        demangle("foo__Fi", "msvc")


def test_families():
    assert family_of(WATCOM) == "watcom"
    assert family_of(BORLAND) == family_of(DELPHI) == "borland"
    assert family_of(CODEWARRIOR) == family_of(GNU_V2) == "cfront"
    assert sorted(scheme for members in detector.FAMILIES.values() for scheme in members) == sorted(SCHEMES)


def test_choose_honours_preferences():
    found = candidates("get__2T1")
    assert choose(found).scheme == CODEWARRIOR
    assert choose(found).full == "T1::get"
    assert choose(found, {"cfront": GNU_V2}).full == "T1::get(void)"
    assert choose(found, {"borland": DELPHI}).scheme == CODEWARRIOR
    assert choose([]) is None
    assert demangle_any("get__2T1", prefer={"cfront": GNU_V2}).full == "T1::get(void)"
    assert demangle_any("@xmsg@raise$qv", prefer={"borland": DELPHI}).full == "xmsg.raise(); cdecl"


def test_preferred_schemes_votes():
    gnu_only = [candidates(name) for name in ("bar__3fooi", "_$_3foo", "__3fooi", "get__2T1")]
    assert preferred_schemes(gnu_only) == {"cfront": GNU_V2}
    # Names valid in both schemes do not vote...
    ambiguous = [candidates(name) for name in ("foo__Fi", "get__Fv")]
    assert preferred_schemes(ambiguous) == {}
    # ...but CodeWarrior's own forms (an F after the class, const methods, __ct/__dt and
    # literal template arguments) are no longer accepted by the GNU v2 grammar, so they do.
    cw_only = [
        candidates(name)
        for name in (
            "__dt__6CActorFv",
            "GetSfxHandle__6CActorCFv",
            "__vt__40TObjOwnerDerivedFromIObj<12CStringTable>",
            "destroy<PUi>__4rstlFPUiPUi",
        )
    ]
    assert all([result.scheme for result in found] == [CODEWARRIOR] for found in cw_only)
    assert preferred_schemes(ambiguous + cw_only) == {"cfront": CODEWARRIOR}
    delphi = [candidates(name) for name in ("@Classes@TList@Add$qqrpv", "@System@@LStrAsg$qqrpvpxv", "@Forms@Application")]
    assert preferred_schemes(delphi) == {"borland": DELPHI}
    assert preferred_schemes([[], candidates("W?a$ni")]) == {}


def test_preference_ties_follow_family_order():
    assert preferred_schemes([candidates("@Forms@Application"), candidates("@Classes@TList@Add$qqrpv")]) == {"borland": BORLAND}


def test_detection_implies_the_scheme_accepts_the_name():
    names = [v[0] for v in ld_vectors.GNU_V2[:40]] + [v[0] for v in ld_vectors.CODEWARRIOR] + [v[0] for v in ld_vectors.WATCOM]
    names += ["@ExampleFunction$qpiiit14boolt5p4bool", "@System@@LStrAsg$qqrpvpxv"]
    for name in names:
        scheme = detect_scheme(name)
        assert scheme is not None
        assert demangle(name, scheme) is not None


# ------------------------------------------------- leading underscore targets


@pytest.mark.parametrize(
    "mangled, expected",
    [
        # Export-table names of prefixing targets have no underscore: their
        # special, constructor, destructor and operator forms are kept.
        ("__ct__3FooFv", ["Foo::Foo()"]),
        ("__dt__3FooFv", ["Foo::~Foo()"]),
        ("__vt__3Foo", ["Foo::__vtable"]),
        ("__opi__3FooFv", ["Foo::operator int()"]),
        ("__ls__FR7ostreamPCc", ["operator<<(ostream&, const char*)", "operator<<(ostream &, char const *)"]),
        ("__thunk_4_foo__3Bar", ["virtual function thunk (delta:-4) for Bar::foo(void)"]),
        ("_GLOBAL_$I$foo__Fv", ["global constructors keyed to foo(void)"]),
        ("__3Foo", ["Foo::Foo(void)"]),
        ("_$_3Foo", ["Foo::~Foo(void)"]),
        ("_vt$3Foo", ["Foo virtual table"]),
        ("__sinit_foo_cpp", ["static initializer for foo.cpp"]),
        # Prefixed names lose their underscore.
        ("___ct__3FooFv", ["Foo::Foo()"]),
        ("___vt__3Foo", ["Foo::__vtable"]),
        ("___ls__FR7ostreamPCc", ["operator<<(ostream&, const char*)", "operator<<(ostream &, char const *)"]),
        ("___thunk_4_foo__3Bar", ["virtual function thunk (delta:-4) for Bar::foo(void)"]),
        ("__GLOBAL_$I$foo__Fv", ["global constructors keyed to foo(void)"]),
        ("___3Foo", ["Foo::Foo(void)"]),
        ("__$_3Foo", ["Foo::~Foo(void)"]),
        ("__vt$3Foo", ["Foo virtual table"]),
        ("___sinit_foo_cpp", ["static initializer for foo.cpp"]),
        ("_bar__3fooi", ["foo::bar(int)"]),
        ("_foo__Fv", ["foo()", "foo(void)"]),
        ("_foo__H1Zi_X01_v", ["void foo<int>(int)"]),
        # Both forms ordinary and the stripped one would start with "_": as written.
        ("__foo__Fv", ["__foo()", "__foo(void)"]),
        ("__foo__3Bari", ["Bar::__foo(int)"]),
        # Neither a prefixed nor an unprefixed name: only "Foo::Bar::_vt(void)" parses.
        ("__vt__Q2_3Foo3Bar", []),
    ],
)
def test_leading_underscore_forms(mangled, expected):
    found = candidates(mangled, strip_underscore=True)
    assert [result.full for result in found] == expected
    assert all(result.mangled == mangled for result in found)


def test_leading_underscore_is_only_tried_when_asked():
    assert [r.full for r in candidates("_bar__3fooi")] == ["foo::_bar(int)"]
    assert [r.full for r in candidates("_GLOBAL_$I$foo__Fv")] == ["global constructors keyed to foo(void)"]
    assert candidates("___ct__3FooFv") == []
    assert candidates("_", strip_underscore=True) == []
    assert candidates("__", strip_underscore=True) == []


def test_is_special_form():
    from legacy_demangler.core.detector import is_special_form

    def first(name):
        return candidates(name)[0]

    for name in ("__ct__3FooFv", "__dt__3FooFv", "__vt__3Foo", "__ls__FR7ostreamPCc", "_vt$3Foo", "__3Foo",
                 "_$_3Foo", "__opi__3FooFv", "__ct__Q23Foo3BarFv", "__ct__6Bar<i>Fv"):
        assert is_special_form(first(name)), name
    for name in ("bar__3fooi", "foo__Fv", "_foo__Fv", "get__2T1", "Bar__3Foo", "W?a$ni"):
        assert not is_special_form(first(name)), name
    from legacy_demangler.core.model import Demangled

    assert not is_special_form(Demangled(GNU_V2, "x", "", ""))  # no name at all


def test_automatic_plausibility():
    from legacy_demangler.core.detector import plausible_for_automatic

    def plausible(name, scheme):
        return [plausible_for_automatic(r) for r in candidates(name) if r.scheme == scheme] == [True]

    # GNU v2 template function instances: no "__F", no class, but unmistakable.
    assert plausible("foo__H1Zi_X01_v", GNU_V2)
    assert plausible("foo__H1Zt3Baz1Zi_X01_v", GNU_V2)
    assert plausible("foo__H1Zi_i_v", GNU_V2)
    assert plausible("bar__3fooi", GNU_V2) and plausible("get__2T1", CODEWARRIOR)
    assert plausible("W?a$ni", WATCOM) and plausible("@Forms@Application", DELPHI)
    for name in ("tmp__l", "xyz__1a", "x__1y"):
        assert not any(plausible_for_automatic(r) for r in candidates(name)), name


def test_vote_tally_collects_proven_classes():
    from legacy_demangler.core.detector import VoteTally

    tally = VoteTally()
    for name in ("@System@Classes@TList@$bctr$qqrv", "@@Forms@TForm@3", "@System@Sysutils@IntToStr$qqri", "bar__3fooi"):
        tally.add(candidates(name))
    tally.add([])
    assert tally.classes == {"System::Classes::TList", "Forms::TForm"}

"""Scheme detection and the unified entry points."""

from __future__ import annotations

import ast
import glob
import os

import pytest

import ld_vectors
from legacy_demangler.core import borland, codewarrior, detector, reader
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
from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI, RETIRED_SCHEMES, SCHEMES
from legacy_demangler.core.reader import MAX_SYMBOL_LENGTH, automatic_steps


@pytest.mark.parametrize("mangled, expected, short", ld_vectors.CODEWARRIOR, ids=[v[0][:50] for v in ld_vectors.CODEWARRIOR])
def test_codewarrior_vectors_are_detected(mangled, expected, short):
    assert detect_scheme(mangled) == CODEWARRIOR
    assert demangle(mangled) == expected


@pytest.mark.parametrize(
    "mangled, scheme",
    [
        ("@Mix$qpcsst14Flagt5p4Flag", BORLAND),
        ("@buffer@$bctr$qrx6stringui", BORLAND),
        ("@Shape2@delta", BORLAND),
        ("@Forms@Application", BORLAND),
        ("@System@@LStrAsg$qqrpvpxv", DELPHI),
        ("@Classes@TList@Add$qqrpv", DELPHI),
        ("__dt__6CActorFv", CODEWARRIOR),
        ("bar__3fooFi", CODEWARRIOR),
        ("@GUARD@GetAnmPlayPolicy__Q24nw4r3g3dFQ34nw4r3g3d9AnmPolicy@policyTable", CODEWARRIOR),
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


#: Watcom C++ and GNU g++ 2.x names, which this version no longer demangles (see the README).
RETIRED_NAMES = [
    "W?a$ni",
    "W?foo$:Bar$n(ii)v",
    "__imp_W?a$ni",
    "bar__3fooi",
    "__3fooi",
    "_$_3foo",
    "_vt$foo",
    "_3foo$bar",
    "foo__H1Zi_X01_v",
    "_GLOBAL_$I$foo__Fi",
    "__thunk_4_foo__3Bar",
]


@pytest.mark.parametrize("name", RETIRED_NAMES)
def test_names_of_the_removed_schemes_are_not_claimed(name):
    assert candidates(name) == []
    assert candidates(name, strip_underscore=True) == []
    assert detect_scheme(name) is None


@pytest.mark.parametrize("scheme", RETIRED_SCHEMES)
def test_removed_schemes_cannot_be_requested(scheme):
    assert scheme not in SCHEMES
    with pytest.raises(ValueError):
        candidates("foo__Fi", [scheme])
    with pytest.raises(ValueError):
        family_of(scheme)


@pytest.mark.parametrize("prefix", FOREIGN_PREFIXES)
def test_foreign_prefixes_are_never_claimed(prefix):
    assert candidates(prefix + "3foo__Fi") == []


def test_non_string_input():
    assert candidates(None) == []
    assert detect_scheme(42) is None  # type: ignore[arg-type]


def test_candidates_order_and_filter():
    name = "foo__Fi"
    assert [result.scheme for result in candidates(name)] == [CODEWARRIOR]
    assert [result.scheme for result in candidates(name, [CODEWARRIOR])] == [CODEWARRIOR]
    assert candidates(name, [BORLAND, DELPHI]) == []
    assert candidates(name, []) == []
    assert [result.scheme for result in candidates("@Classes@TList@Add$qqrpv")] == [DELPHI, BORLAND]
    assert [result.scheme for result in candidates("@note@raise$qv")] == [BORLAND, DELPHI]
    assert [result.scheme for result in candidates("@note@raise$qv", [DELPHI])] == [DELPHI]
    assert [result.scheme for result in candidates("@note@raise$qv", [BORLAND])] == [BORLAND]
    assert candidates("@note@raise$qv", [CODEWARRIOR]) == []


def test_unknown_schemes_are_rejected():
    with pytest.raises(ValueError):
        candidates("foo__Fi", ["msvc"])
    with pytest.raises(ValueError):
        family_of("msvc")
    with pytest.raises(ValueError):
        demangle("foo__Fi", "msvc")


def test_families():
    assert family_of(CODEWARRIOR) == "codewarrior"
    assert family_of(BORLAND) == family_of(DELPHI) == "borland"
    assert sorted(scheme for members in detector.FAMILIES.values() for scheme in members) == sorted(SCHEMES)


def test_choose_honours_preferences():
    found = candidates("@note@raise$qv")
    assert choose(found).scheme == BORLAND
    assert choose(found).full == "note::raise()"
    assert choose(found, {"borland": DELPHI}).full == "note.raise(); cdecl"
    assert choose(candidates("get__2T1"), {"borland": DELPHI}).scheme == CODEWARRIOR
    assert choose([]) is None
    assert demangle_any("@note@raise$qv", prefer={"borland": DELPHI}).full == "note.raise(); cdecl"
    assert demangle("@note@raise$qv", DELPHI) == "note.raise(); cdecl"


def test_preferred_schemes_votes():
    # CodeWarrior names have nothing to choose between, so they never vote...
    codewarrior = [candidates(name) for name in ("__dt__6CActorFv", "GetSfxHandle__6CActorCFv", "foo__Fi", "get__2T1")]
    assert all([result.scheme for result in found] == [CODEWARRIOR] for found in codewarrior)
    assert preferred_schemes(codewarrior) == {}
    # ...while Borland names choose between C++ signatures and Delphi paths.
    delphi = [candidates(name) for name in ("@Classes@TList@Add$qqrpv", "@System@@LStrAsg$qqrpvpxv", "@Forms@Application")]
    assert preferred_schemes(delphi) == {"borland": DELPHI}
    assert preferred_schemes(codewarrior + delphi) == {"borland": DELPHI}
    assert preferred_schemes([[], candidates("foo__Fi")]) == {}


def test_preference_ties_follow_family_order():
    assert preferred_schemes([candidates("@Forms@Application"), candidates("@Classes@TList@Add$qqrpv")]) == {"borland": BORLAND}


def test_detection_implies_the_scheme_accepts_the_name():
    names = [v[0] for v in ld_vectors.CODEWARRIOR]
    names += ["@Mix$qpcsst14Flagt5p4Flag", "@System@@LStrAsg$qqrpvpxv", "bar__3fooCFi"]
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
        ("__ls__FR7ostreamPCc", ["operator<<(ostream&, const char*)"]),
        ("__sinit_foo_cpp", ["static initializer for foo.cpp"]),
        # Prefixed names lose their underscore.
        ("___ct__3FooFv", ["Foo::Foo()"]),
        ("___vt__3Foo", ["Foo::__vtable"]),
        ("___ls__FR7ostreamPCc", ["operator<<(ostream&, const char*)"]),
        ("___sinit_foo_cpp", ["static initializer for foo.cpp"]),
        ("_bar__3fooFi", ["foo::bar(int)"]),
        ("_foo__Fv", ["foo()"]),
        ("_foo<i>__Fi_v", ["void foo<int>(int)"]),
        # Both forms ordinary and the stripped one would start with "_": as written.
        ("__foo__Fv", ["__foo()"]),
        ("__foo__3BarFi", ["Bar::__foo(int)"]),
        # Neither a prefixed nor an unprefixed name.
        ("__vt__Q2_3Foo3Bar", []),
    ],
)
def test_leading_underscore_forms(mangled, expected):
    found = candidates(mangled, strip_underscore=True)
    assert [result.full for result in found] == expected
    assert all(result.mangled == mangled for result in found)


def test_leading_underscore_is_only_tried_when_asked():
    assert [r.full for r in candidates("_bar__3fooFi")] == ["foo::_bar(int)"]
    assert candidates("___ct__3FooFv") == []
    assert candidates("_", strip_underscore=True) == []
    assert candidates("__", strip_underscore=True) == []


def test_is_special_form():
    from legacy_demangler.core.detector import is_special_form

    def first(name):
        return candidates(name)[0]

    for name in ("__ct__3FooFv", "__dt__3FooFv", "__vt__3Foo", "__ls__FR7ostreamPCc", "__opi__3FooFv",
                 "__ct__Q23Foo3BarFv", "__ct__6Bar<i>Fv", "__sinit_foo_cpp"):
        assert is_special_form(first(name)), name
    for name in ("bar__3fooFi", "foo__Fv", "_foo__Fv", "get__2T1", "Bar__3Foo", "@Forms@Application"):
        assert not is_special_form(first(name)), name
    from legacy_demangler.core.model import Demangled

    assert not is_special_form(Demangled(CODEWARRIOR, "x", "", ""))  # no name at all


def test_automatic_plausibility():
    from legacy_demangler.core.detector import plausible_for_automatic

    def plausible(name, scheme):
        return [plausible_for_automatic(r) for r in candidates(name) if r.scheme == scheme] == [True]

    assert plausible("bar__3fooFi", CODEWARRIOR) and plausible("get__2T1", CODEWARRIOR)
    assert plausible("foo<i>__Fi_v", CODEWARRIOR) and plausible("__ct__3FooFv", CODEWARRIOR)
    assert plausible("@Forms@Application", DELPHI) and plausible("@note@raise$qv", BORLAND)
    for name in ("tmp__l", "xyz__1a", "x__1y"):
        assert not any(plausible_for_automatic(r) for r in candidates(name)), name


def test_vote_tally_collects_proven_classes():
    from legacy_demangler.core.detector import VoteTally

    tally = VoteTally()
    for name in ("@System@Classes@TList@$bctr$qqrv", "@@Forms@TForm@3", "@System@Sysutils@IntToStr$qqri", "bar__3fooFi"):
        tally.add(candidates(name))
    tally.add([])
    assert tally.classes == {"System::Classes::TList", "Forms::TForm"}


# ------------------------------------------------------- names no rendering can write

#: 71 characters whose Borland rendering would pass the 65,536-character output cap.
AMPLIFIED = "@f$q" + "pqpqpqpqpqpqit1t1t1$vt1t1t1$vt1t1t1$vt1t1t1$vt1t1t1$vt1t1t1$v" + "t1" * 3


def test_names_too_long_to_render_are_not_claimed():
    assert len(AMPLIFIED) == 71
    assert candidates(AMPLIFIED) == []
    assert candidates(AMPLIFIED, strip_underscore=True) == []
    assert demangle_any(AMPLIFIED) is None
    assert detect_scheme(AMPLIFIED) is None
    assert demangle(AMPLIFIED) is None


def test_rendering_errors_never_escape_candidates(monkeypatch):
    from legacy_demangler.core.errors import LimitExceeded

    def too_long(*args):
        raise LimitExceeded("demangled name is too long")

    # All or nothing: when one rendering fails, the name gets neither.
    monkeypatch.setattr(detector, "render_delphi", too_long)
    assert candidates("@Classes@TList@Add$qqrpv") == []
    assert candidates("@Classes@TList@Add$qqrpv", (BORLAND,))[0].scheme == BORLAND
    monkeypatch.setattr(detector, "render_borland", too_long)
    assert candidates("@Classes@TList@Add$qqrpv", (BORLAND,)) == []
    assert candidates("bar__3fooFi")[0].full == "foo::bar(int)"


def _test_suite_literals():
    """Every string literal of the test suite (all known-answer vectors among them)."""
    names = set()
    for path in sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "*.py"))):
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        for node in ast.walk(tree):
            value = node.value if isinstance(node, ast.Constant) else None
            if isinstance(value, str) and 0 < len(value) <= MAX_SYMBOL_LENGTH:
                names.add(value)
    return sorted(names)


def test_known_names_fit_the_automatic_budget_with_room_to_spare(monkeypatch):
    """The small budget of automatic demangling and menu checks changes nothing for real names."""
    budgets = []

    class Recording(reader.Budget):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            budgets.append(self)

    monkeypatch.setattr(borland, "Budget", Recording)
    monkeypatch.setattr(codewarrior, "Budget", Recording)
    vectors = {entry[0] for entry in ld_vectors.CODEWARRIOR}
    vectors.update(("@Classes@TList@Add$qqrpv", "@System@TObject@Free$qqrv", "@Foo@bar$qqrpqqrpv$v"))
    accepted = set()
    for name in _test_suite_literals():
        for strip in (False, True):
            for extensions in (False, True):
                full = candidates(name, strip_underscore=strip, extensions=extensions)
                if not full:
                    continue
                accepted.add(name)
                budgets.clear()
                cap = automatic_steps(len(name))
                assert candidates(name, strip_underscore=strip, extensions=extensions, max_steps=cap) == full, name
                # Real names need about one step per character: at least four times that is left.
                assert all(budget.steps * 4 <= cap for budget in budgets), name
    assert vectors <= accepted
    assert len(accepted) > 300

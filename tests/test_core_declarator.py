"""C declarator rendering used by the Borland demangler."""

from __future__ import annotations

import pytest

from legacy_demangler.core.declarator import (
    Array,
    Function,
    MemberPointer,
    Named,
    Pointer,
    render,
    render_parameters,
)

INT = Named("int")
CHAR = Named("char")
VOID = Named("void")


@pytest.mark.parametrize(
    "type_, expected",
    [
        (INT, "int"),
        (Named("int", "const"), "const int"),
        (Pointer(CHAR), "char *"),
        (Pointer(Named("char", "const")), "const char *"),
        (Pointer(CHAR, cv="const"), "char * const"),
        (Pointer(Pointer(CHAR)), "char **"),
        (Pointer(Pointer(CHAR, cv="const")), "char * const *"),
        (Pointer(Pointer(CHAR), "&"), "char *&"),
        (Pointer(Named("string", "const"), "&"), "const string &"),
        (Pointer(Function((INT,), VOID)), "void (*)(int)"),
        (Pointer(Function((VOID,), VOID)), "void (*)()"),
        (Pointer(Function((), INT)), "int (*)()"),
        (Pointer(Function((Pointer(Named("ios"), "&"),), Pointer(Named("ios"), "&"))), "ios & (*)(ios &)"),
        (Pointer(Array(INT, "8")), "int (*)[8]"),
        (Pointer(Array(Array(INT, "5"), "16")), "int (*)[16][5]"),
        (Array(INT, ""), "int []"),
        (MemberPointer("Foo", INT), "int Foo::*"),
        (MemberPointer("Foo", Function((INT,), VOID)), "void (Foo::*)(int)"),
        (MemberPointer("Foo", INT, "const"), "int Foo::* const"),
        (Pointer(Function((), Pointer(Function((INT,), VOID)))), "void (* (*)())(int)"),
        (Pointer(CHAR, "far *"), "char far *"),
        (Function((INT, CHAR), None), "(int, char)"),
    ],
)
def test_render(type_, expected):
    assert render(type_) == expected


def test_render_with_declarator():
    assert render(INT, "x") == "int x"
    assert render(Pointer(INT), "p") == "int * p"


def test_render_parameters():
    assert render_parameters((VOID,)) == "()"
    assert render_parameters(()) == "()"
    assert render_parameters((INT, Named("..."))) == "(int, ...)"


def test_render_rejects_non_types():
    with pytest.raises(TypeError):
        render("int")  # type: ignore[arg-type]

"""Bounds-checked reader, input validation and resource budget."""

from __future__ import annotations

import pytest

from legacy_demangler.core.errors import LimitExceeded, ParseError
from legacy_demangler.core.reader import (
    AUTOMATIC_STEPS_BASE,
    AUTOMATIC_STEPS_PER_CHAR,
    EOF,
    MAX_STEPS,
    MAX_SYMBOL_LENGTH,
    Budget,
    ByteReader,
    automatic_steps,
    check_symbol,
)


def test_check_symbol_accepts_printable_ascii():
    assert check_symbol("foo__Fi") == "foo__Fi"
    assert check_symbol(b"@Foo@bar$qv") == "@Foo@bar$qv"
    assert check_symbol(bytearray(b"@x")) == "@x"
    assert check_symbol(memoryview(b"@y")) == "@y"
    assert check_symbol("a" * MAX_SYMBOL_LENGTH) == "a" * MAX_SYMBOL_LENGTH


@pytest.mark.parametrize("value", ["", " ", "a b", "a\tb", "a\nb", "a\x00b", "a\x7fb", "é", "\ufeffx"])
def test_check_symbol_rejects_unsupported_text(value):
    with pytest.raises(ParseError):
        check_symbol(value)


@pytest.mark.parametrize("value", [None, 1, 1.5, ["a"], object(), b"\xff\xfe"])
def test_check_symbol_rejects_other_types(value):
    with pytest.raises(ParseError):
        check_symbol(value)


def test_check_symbol_length_cap():
    with pytest.raises(LimitExceeded):
        check_symbol("a" * (MAX_SYMBOL_LENGTH + 1))
    with pytest.raises(LimitExceeded):
        check_symbol(b"a" * (MAX_SYMBOL_LENGTH + 1))


def test_reader_basic_operations():
    r = ByteReader("abc12x")
    assert repr(r) == "ByteReader('abc12x')"
    assert r.peek() == "a" and r.peek(2) == "c" and r.peek(99) == EOF and r.peek(-1) == EOF
    assert r.startswith("ab") and not r.startswith("b")
    assert r.find("1") == 3 and r.find("zz") == -1
    assert r.next() == "a"
    assert r.accept("b") and not r.accept("z")
    r.expect("c")
    assert r.read_decimal() == 12
    assert r.rest() == "x"
    assert r.remaining() == 1
    r.skip(1)
    assert r.eof()
    with pytest.raises(ParseError):
        r.next()
    with pytest.raises(ParseError):
        r.skip(1)
    with pytest.raises(ParseError):
        r.expect("x")


def test_reader_take_bounds():
    r = ByteReader("abcd")
    assert r.take(2) == "ab"
    with pytest.raises(ParseError):
        r.take(3)
    with pytest.raises(ParseError):
        r.take(-1)
    with pytest.raises(ParseError):
        r.skip(-1)
    assert r.take(2) == "cd"


def test_reader_sub_range():
    r = ByteReader("xxabcxx", 2, 5)
    assert r.rest() == "abc"
    assert r.find("x") == -1
    assert r.peek(3) == EOF
    with pytest.raises(ParseError):
        ByteReader("abc", 2, 1)
    with pytest.raises(ParseError):
        ByteReader("abc", 0, 9)


def test_read_digits():
    r = ByteReader("0123x")
    assert r.read_digits() == "0123"
    assert r.read_digits() == ""
    with pytest.raises(ParseError):
        r.read_decimal()
    with pytest.raises(LimitExceeded):
        ByteReader("9" * 30).read_digits()
    assert ByteReader("9" * 30).read_digits(30) == "9" * 30


def test_budget_steps_depth_and_output():
    budget = Budget(max_steps=3, max_output=4, max_depth=2)
    budget.tick()
    budget.tick()
    with pytest.raises(LimitExceeded):
        budget.tick(2)
    budget = Budget(max_steps=100, max_output=4, max_depth=2)
    budget.enter()
    budget.enter()
    with pytest.raises(LimitExceeded):
        budget.enter()
    budget.leave()
    budget.leave()
    budget.leave()
    assert budget.check("abcd") == "abcd"
    with pytest.raises(LimitExceeded):
        budget.check("abcde")
    budget = Budget(max_steps=1)
    budget.tick()
    with pytest.raises(LimitExceeded):
        budget.enter()


def test_parse_error_carries_position():
    error = ParseError("bad", 7)
    assert error.position == 7 and error.message == "bad"
    assert "offset 7" in str(error)
    assert str(ParseError("plain")) == "plain"
    assert isinstance(LimitExceeded("x"), ParseError)
    assert isinstance(ParseError("x"), ValueError)


def test_output_checks_charge_work():
    # Building long texts over and over costs work: one step per 256 characters checked.
    budget = Budget()
    budget.check("a" * 512)
    assert budget.steps == 2
    budget.check("a" * 255)
    assert budget.steps == 2
    budget = Budget(max_steps=3)
    with pytest.raises(LimitExceeded):
        budget.check("a" * 1024)


def test_automatic_steps_grow_with_the_name_up_to_max_steps():
    assert (AUTOMATIC_STEPS_BASE, AUTOMATIC_STEPS_PER_CHAR) == (4_096, 4)
    assert automatic_steps(0) == 4_096
    assert automatic_steps(1) == 4_100
    assert automatic_steps(173) == 4_788
    # Even the longest accepted name stays far below the commands' cap.
    assert automatic_steps(MAX_SYMBOL_LENGTH) == 4_096 + 4 * 16_384 == 69_632 < MAX_STEPS
    assert automatic_steps(10**9) == MAX_STEPS
    assert automatic_steps(-5) == AUTOMATIC_STEPS_BASE
    budget = Budget(max_steps=automatic_steps(10))
    budget.tick(automatic_steps(10))
    with pytest.raises(LimitExceeded):
        budget.tick()

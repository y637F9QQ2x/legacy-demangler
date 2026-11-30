"""Persisted record of applied names."""

from __future__ import annotations

import json

import pytest

from legacy_demangler.core.errors import StateError
from legacy_demangler.core.state import (
    MAX_ENTRIES,
    STATE_VERSION,
    AppliedName,
    dumps,
    load_preferences,
    loads,
    merge,
)

ENTRY = AppliedName(0x401000, "foo__Fi", "foo", "foo(int)", "gnu_v2", None)
OTHER = AppliedName(0x402000, "@Foo@bar$qv", "Foo::bar", "Foo::bar()", "borland", "Foo::bar()")


def test_round_trip():
    text = dumps([ENTRY, OTHER], {"cfront": "gnu_v2"})
    assert loads(text) == [ENTRY, OTHER]
    assert load_preferences(text) == {"cfront": "gnu_v2"}
    assert loads(text.encode("utf-8")) == [ENTRY, OTHER]
    data = json.loads(text)
    assert data["version"] == STATE_VERSION


def test_output_is_deterministic():
    assert dumps([ENTRY, OTHER]) == dumps([ENTRY, OTHER])
    assert dumps([]) == '{"applied":[],"preferences":{},"version":1}'


@pytest.mark.parametrize("value", [None, ""])
def test_empty_record(value):
    assert loads(value) == []
    assert load_preferences(value) == {}


def test_malformed_entries_are_skipped():
    good = ENTRY.to_json()
    record = {
        "version": 1,
        "applied": [
            good,
            [1, 2, 3],
            "x",
            [-1, "a", "b", "c", "gnu_v2", None],
            [True, "a", "b", "c", "gnu_v2", None],
            [1 << 64, "a", "b", "c", "gnu_v2", None],
            [5, "", "b", "c", "gnu_v2", None],
            [5, "a", "b", "c", "msvc", None],
            [5, "a", "b", "c", "gnu_v2", 7],
            [5, "a", "b", "x" * 70000, "gnu_v2", None],
            [5, "a", "b", "c", "gnu_v2", "x" * 70000],
        ],
        "preferences": {"cfront": "codewarrior", "borland": "nope", "other": "gnu_v2"},
    }
    text = json.dumps(record)
    assert loads(text) == [ENTRY]
    assert load_preferences(text) == {"cfront": "codewarrior"}
    record["preferences"] = "bad"
    assert load_preferences(json.dumps(record)) == {}


def test_duplicates_keep_the_last_entry():
    newer = AppliedName(ENTRY.address, ENTRY.raw_name, "foo2", "foo2(int)", "gnu_v2")
    text = json.dumps({"version": 1, "applied": [ENTRY.to_json(), newer.to_json()]})
    assert loads(text) == [newer]


@pytest.mark.parametrize(
    "value",
    [
        "{",
        "[]",
        "5",
        '{"version": 2, "applied": []}',
        '{"version": 1}',
        '{"version": 1, "applied": {}}',
        b"\xff\xfe",
        12,
        ["x"],
        "[" * 100000 + "]" * 100000,
    ],
)
def test_bad_records_raise_state_error(value):
    with pytest.raises(StateError):
        loads(value)


def test_size_caps(monkeypatch):
    import legacy_demangler.core.state as state

    monkeypatch.setattr(state, "MAX_ENTRIES", 2)
    with pytest.raises(StateError):
        state.dumps([ENTRY, OTHER, ENTRY])
    with pytest.raises(StateError):
        state.loads(json.dumps({"version": 1, "applied": [[0]] * 3}))
    monkeypatch.setattr(state, "MAX_STATE_BYTES", 10)
    with pytest.raises(StateError):
        state.loads('{"version": 1, "applied": []}')
    with pytest.raises(StateError):
        state.loads(b'{"version": 1, "applied": []}')
    assert MAX_ENTRIES > 100000


def test_merge():
    replaced = AppliedName(ENTRY.address, ENTRY.raw_name, "x", "x()", "codewarrior")
    assert merge([ENTRY], [OTHER]) == [ENTRY, OTHER]
    assert merge([ENTRY, OTHER], [replaced]) == [replaced, OTHER]
    assert merge([], []) == []


# ------------------------------------------------------- annotation-only entries

ANNOTATED = AppliedName(0x403000, "bar__3fooi", "foo::bar(int)", "foo::bar(int)", "gnu_v2", "foo::bar(int)", None, False)
TYPED = AppliedName(0x404000, "W?a$ni", "a", "a", "watcom", None, ("data", "int32_t"), False)


def test_annotation_entries_round_trip():
    text = dumps([ENTRY, ANNOTATED, TYPED])
    assert loads(text) == [ENTRY, ANNOTATED, TYPED]
    applied = json.loads(text)["applied"]
    assert applied[0] == [0x401000, "foo__Fi", "foo", "foo(int)", "gnu_v2", None]  # renames keep the old shape
    assert applied[1][6:] == [None, False]
    assert applied[2][6:] == [["data", "int32_t"], False]


@pytest.mark.parametrize(
    "extra",
    [
        [None, True],  # only false marks an annotation entry
        [None, 0],
        [None, None],
        [["data"], False],
        [["bogus", "int"], False],
    ],
)
def test_malformed_annotation_entries_are_skipped(extra):
    record = {"version": STATE_VERSION, "applied": [[1, "a__Fi", "a", "a(int)", "gnu_v2", None] + extra]}
    assert loads(json.dumps(record)) == []


def test_annotations_never_hide_an_earlier_rename():
    renamed = AppliedName(0x403000, "bar__3fooi", "foo::bar", "foo::bar(int)", "gnu_v2", None)
    merged = merge([renamed], [ANNOTATED])
    assert merged == [AppliedName(0x403000, "bar__3fooi", "foo::bar", "foo::bar(int)", "gnu_v2", "foo::bar(int)", None, True)]
    # A later rename replaces an annotation, and annotations replace each other.
    assert merge([ANNOTATED], [renamed]) == [renamed]
    newer = AppliedName(0x403000, "bar__3fooi", "x", "x", "gnu_v2", None, ("function", "void ()"), False)
    assert merge([ANNOTATED], [newer]) == [newer]

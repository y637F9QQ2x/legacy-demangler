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

ENTRY = AppliedName(0x401000, "foo__Fi", "foo", "foo(int)", "codewarrior", None)
OTHER = AppliedName(0x402000, "@Foo@bar$qv", "Foo::bar", "Foo::bar()", "borland", "Foo::bar()")


def test_round_trip():
    text = dumps([ENTRY, OTHER], {"borland": "delphi"})
    assert loads(text) == [ENTRY, OTHER]
    assert load_preferences(text) == {"borland": "delphi"}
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
            [-1, "a", "b", "c", "codewarrior", None],
            [True, "a", "b", "c", "codewarrior", None],
            [1 << 64, "a", "b", "c", "codewarrior", None],
            [5, "", "b", "c", "codewarrior", None],
            [5, "a", "b", "c", "msvc", None],
            [5, "a", "b", "c", ["codewarrior"], None],
            [5, "a", "b", "c", "codewarrior", 7],
            [5, "a", "b", "x" * 70000, "codewarrior", None],
            [5, "a", "b", "c", "codewarrior", "x" * 70000],
        ],
        "preferences": {"cfront": "codewarrior", "borland": "delphi", "other": "gnu_v2"},
    }
    text = json.dumps(record)
    assert loads(text) == [ENTRY]
    assert load_preferences(text) == {"borland": "delphi"}
    record["preferences"] = "bad"
    assert load_preferences(json.dumps(record)) == {}


def test_duplicates_keep_the_last_entry():
    newer = AppliedName(ENTRY.address, ENTRY.raw_name, "foo2", "foo2(int)", "codewarrior")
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
    replaced = AppliedName(ENTRY.address, ENTRY.raw_name, "x", "x()", "borland")
    assert merge([ENTRY], [OTHER]) == [ENTRY, OTHER]
    assert merge([ENTRY, OTHER], [replaced]) == [replaced, OTHER]
    assert merge([], []) == []


# ------------------------------------------------------- annotation-only entries

ANNOTATED = AppliedName(
    0x403000, "bar__3fooFi", "foo::bar(int)", "foo::bar(int)", "codewarrior", "foo::bar(int)", None, False
)
#: An entry as the first release recorded it for a Watcom data symbol (a scheme since removed).
TYPED = AppliedName(0x404000, "W?a$ni", "a", "a", "watcom", None, ("data", "int32_t"), False)


def test_annotation_entries_round_trip():
    text = dumps([ENTRY, ANNOTATED, TYPED])
    assert loads(text) == [ENTRY, ANNOTATED, TYPED]
    applied = json.loads(text)["applied"]
    assert applied[0] == [0x401000, "foo__Fi", "foo", "foo(int)", "codewarrior", None]  # renames keep the old shape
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
    record = {"version": STATE_VERSION, "applied": [[1, "a__Fi", "a", "a(int)", "codewarrior", None] + extra]}
    assert loads(json.dumps(record)) == []


def test_annotations_never_hide_an_earlier_rename():
    renamed = AppliedName(0x403000, "bar__3fooFi", "foo::bar", "foo::bar(int)", "codewarrior", None)
    merged = merge([renamed], [ANNOTATED])
    assert merged == [
        AppliedName(0x403000, "bar__3fooFi", "foo::bar", "foo::bar(int)", "codewarrior", "foo::bar(int)", None, True)
    ]
    # A later rename replaces an annotation, and annotations replace each other.
    assert merge([ANNOTATED], [renamed]) == [renamed]
    newer = AppliedName(0x403000, "bar__3fooFi", "x", "x", "codewarrior", None, ("function", "void ()"), False)
    assert merge([ANNOTATED], [newer]) == [newer]


# ------------------------------------------------------- versions and preferences


def test_records_of_a_newer_version_are_recognised():
    from legacy_demangler.core.state import NewerStateError, load_record

    newer = json.dumps({"version": STATE_VERSION + 1, "applied": [], "preferences": {}})
    for read in (loads, load_preferences, load_record):
        with pytest.raises(NewerStateError):
            read(newer)
    assert issubclass(NewerStateError, StateError)
    # Anything else that is not the current version stays a plain StateError.
    for version in (0, -5, "2", None):
        with pytest.raises(StateError) as info:
            loads(json.dumps({"version": version, "applied": []}))
        assert not isinstance(info.value, NewerStateError)


def test_preferences_must_name_a_scheme_of_their_family():
    record = {
        "version": STATE_VERSION,
        "applied": [],
        "preferences": {"cfront": "borland", "borland": "gnu_v2"},
    }
    assert load_preferences(json.dumps(record)) == {}
    # The CodeWarrior / GNU v2 choice of the first release ("cfront") no longer exists.
    record["preferences"] = {"cfront": "gnu_v2", "borland": "delphi"}
    assert load_preferences(json.dumps(record)) == {"borland": "delphi"}
    assert json.loads(dumps([], {"cfront": "codewarrior", "borland": "borland"}))["preferences"] == {"borland": "borland"}


def test_load_record_reads_entries_and_preferences_at_once():
    from legacy_demangler.core.state import load_record

    text = dumps([ENTRY, OTHER], {"borland": "borland"})
    assert load_record(text) == ([ENTRY, OTHER], {"borland": "borland"})
    assert load_record(None) == ([], {}) and load_record("") == ([], {})
    with pytest.raises(StateError):
        load_record("{")


def test_records_written_by_the_first_release_stay_revertible():
    """Entries for the removed Watcom and GNU v2 schemes are kept, so their renames can still be reverted."""
    from legacy_demangler.core.model import RETIRED_SCHEMES
    from legacy_demangler.core.state import load_record

    old = json.dumps({
        "version": 1,
        "applied": [
            [0x1000, "bar__3fooi", "foo::bar", "foo::bar(int)", "gnu_v2", "foo::bar(int)"],
            [0x1010, "W?a$ni", "a", "int __near a", "watcom", None, ["data", "int32_t"]],
            [0x1020, "foo__Fi", "foo", "foo(int)", "codewarrior", None],
        ],
        "preferences": {"cfront": "gnu_v2", "borland": "delphi"},
    })
    entries, preferences = load_record(old)
    assert [entry.scheme for entry in entries] == ["gnu_v2", "watcom", "codewarrior"]
    assert set(RETIRED_SCHEMES) == {"gnu_v2", "watcom"}
    assert entries[1].applied_type == ("data", "int32_t")
    assert preferences == {"borland": "delphi"}
    # A new record written over it keeps those entries.
    added = AppliedName(0x1030, "@Foo@bar$qv", "Foo::bar", "Foo::bar()", "borland")
    assert loads(dumps(merge(entries, [added]), preferences)) == entries + [added]


def test_malformed_entries_are_returned_unchanged_and_written_back():
    from legacy_demangler.core.state import load_full_record, load_record

    bad = [[1, 2], [0x401000, "x", "x", "x", "no-such-scheme", None], {"not": "a list"}, [-1, "a", "a", "a", "borland", None]]
    text = json.dumps({"version": 1, "applied": [ENTRY.to_json()] + bad, "preferences": {"borland": "delphi"}})
    entries, preferences, unreadable = load_full_record(text)
    assert entries == [ENTRY] and preferences == {"borland": "delphi"}
    assert unreadable == bad
    # load_record is unchanged: readable entries only.
    assert load_record(text) == ([ENTRY], {"borland": "delphi"})
    assert load_full_record(None) == ([], {}, []) and load_full_record("") == ([], {}, [])
    # A new record keeps them, after the readable entries.
    again = dumps([ENTRY, OTHER], preferences, unreadable)
    assert json.loads(again)["applied"][2:] == bad
    assert load_full_record(again) == ([ENTRY, OTHER], {"borland": "delphi"}, bad)


def test_kept_malformed_entries_count_towards_the_entry_limit(monkeypatch):
    from legacy_demangler.core import state

    monkeypatch.setattr(state, "MAX_ENTRIES", 2)
    assert state.dumps([ENTRY], None, [[0]])
    with pytest.raises(StateError):
        state.dumps([ENTRY, OTHER], None, [[0]])


def test_an_unwritable_kept_value_raises_the_state_error():
    deep = []
    for _ in range(100_000):
        deep = [deep]
    with pytest.raises(StateError):
        dumps([ENTRY], None, [deep])

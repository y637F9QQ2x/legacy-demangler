"""Record of the names this plugin applied to a binary (stored as JSON metadata).

The record lets the plugin revert its renames later, also in a reopened
database, and remembers which scheme the binary's names voted for.  Reading
is tolerant: malformed entries are skipped (:func:`load_full_record` returns
them unchanged, so a command that writes a new record can keep them);
unknown versions, wrong shapes and oversized records raise
:class:`~.errors.StateError`.

An entry is ``[address, raw name, short name, full name, scheme, comment]``,
optionally followed by ``[kind, type]`` when the plugin also applied a type
(``kind`` is ``"function"`` or ``"data"``, ``type`` the type as Binary Ninja
printed it), so the type can be recognized as unchanged when reverting.  An
entry for a symbol the plugin did not rename (it already had the demangled
name, for example from automatic demangling, and only got a comment or a
type) has eight items: the type (or ``null``) and ``false``.

Records written by the first release stay readable: their entries for Watcom
and GNU v2 names (:data:`~.model.RETIRED_SCHEMES`) are kept, so the names that
release changed can still be reverted, and their ``cfront`` preference (the
choice between CodeWarrior and GNU v2) is ignored.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .errors import StateError
from .model import BORLAND, DELPHI, RETIRED_SCHEMES, SCHEMES

__all__ = [
    "MAX_ENTRIES",
    "MAX_STATE_BYTES",
    "STATE_VERSION",
    "TYPE_KINDS",
    "AppliedName",
    "NewerStateError",
    "dumps",
    "load_full_record",
    "load_preferences",
    "load_record",
    "loads",
    "merge",
]

STATE_VERSION = 1
MAX_ENTRIES = 500_000
MAX_STATE_BYTES = 256 * 1024 * 1024
_MAX_NAME = 65536
_MAX_ADDRESS = (1 << 64) - 1
#: The schemes a family preference may name (a family only chooses among its own schemes).
_FAMILIES: Mapping[str, Tuple[str, ...]] = MappingProxyType({"borland": (BORLAND, DELPHI)})
#: Schemes an entry may name: the current ones and those an older version recorded.
_RECORDED_SCHEMES = frozenset(SCHEMES + RETIRED_SCHEMES)
TYPE_KINDS = ("function", "data")


class NewerStateError(StateError):
    """The stored record was written by a newer version of the plugin."""


@dataclass(frozen=True)
class AppliedName:
    """One symbol renamed (or, with ``renamed`` false, only annotated) by the plugin."""

    address: int
    raw_name: str
    short_name: str
    full_name: str
    scheme: str
    comment: Optional[str] = None
    applied_type: Optional[Tuple[str, str]] = None
    renamed: bool = True

    @property
    def key(self) -> Tuple[int, str]:
        return (self.address, self.raw_name)

    def to_json(self) -> List[Any]:
        out: List[Any] = [self.address, self.raw_name, self.short_name, self.full_name, self.scheme, self.comment]
        if not self.renamed:
            out.extend([list(self.applied_type) if self.applied_type is not None else None, False])
        elif self.applied_type is not None:
            out.append(list(self.applied_type))
        return out


def _applied_type(value: Any) -> Optional[Tuple[str, str]]:
    if not isinstance(value, list) or len(value) != 2:
        return None
    kind, text = value
    if kind not in TYPE_KINDS or not isinstance(text, str) or not 0 < len(text) <= _MAX_NAME:
        return None
    return kind, text


def _entry(value: Any) -> Optional[AppliedName]:
    if not isinstance(value, list) or len(value) not in (6, 7, 8):
        return None
    applied_type = None
    renamed = True
    if len(value) == 8:
        if value[7] is not False:
            return None
        renamed = False
    if len(value) >= 7 and (renamed or value[6] is not None):
        applied_type = _applied_type(value[6])
        if applied_type is None:
            return None
    address, raw_name, short_name, full_name, scheme, comment = value[:6]
    if not isinstance(address, int) or isinstance(address, bool) or not 0 <= address <= _MAX_ADDRESS:
        return None
    for text in (raw_name, short_name, full_name):
        if not isinstance(text, str) or not 0 < len(text) <= _MAX_NAME:
            return None
    if not isinstance(scheme, str) or scheme not in _RECORDED_SCHEMES:
        return None
    if comment is not None and (not isinstance(comment, str) or len(comment) > _MAX_NAME):
        return None
    return AppliedName(address, raw_name, short_name, full_name, scheme, comment, applied_type, renamed)


def _clean_preferences(value: Any) -> Dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        family: scheme
        for family, scheme in value.items()
        if family in _FAMILIES and isinstance(scheme, str) and scheme in _FAMILIES[family]
    }


def dumps(
    entries: Iterable[AppliedName],
    preferences: Optional[Mapping[str, str]] = None,
    unreadable: Sequence[Any] = (),
) -> str:
    """Serialize ``entries`` and the binary's scheme preferences.

    ``unreadable`` are entries of an earlier record that could not be read
    (see :func:`load_full_record`); they are written back unchanged, so a
    new record never drops them.  At most :data:`MAX_ENTRIES` items in all.
    """
    items: List[Any] = [entry.to_json() for entry in entries]
    items.extend(unreadable)
    if len(items) > MAX_ENTRIES:
        raise StateError(f"too many renamed symbols to record ({len(items)} > {MAX_ENTRIES})")
    record = {
        "version": STATE_VERSION,
        "applied": items,
        "preferences": _clean_preferences(dict(preferences or {})),
    }
    try:
        return json.dumps(record, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError, RecursionError):
        raise StateError("the record cannot be written") from None


def _record(text: Any) -> Dict[str, Any]:
    if isinstance(text, (bytes, bytearray)):
        if len(text) > MAX_STATE_BYTES:
            raise StateError("stored record is too large")
        try:
            text = bytes(text).decode("utf-8")
        except UnicodeDecodeError:
            raise StateError("stored record is not UTF-8") from None
    if not isinstance(text, str):
        raise StateError("stored record is not a string")
    if len(text) > MAX_STATE_BYTES:
        raise StateError("stored record is too large")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise StateError("stored record is not valid JSON") from None
    if not isinstance(data, dict):
        raise StateError("stored record has an unexpected shape")
    version = data.get("version")
    if isinstance(version, int) and not isinstance(version, bool) and version > STATE_VERSION:
        raise NewerStateError(f"the record was written by a newer version (record version {version})")
    if version != STATE_VERSION:
        raise StateError(f"unsupported record version {version!r}")
    if not isinstance(data.get("applied"), list):
        raise StateError("stored record has no entry list")
    if len(data["applied"]) > MAX_ENTRIES:
        raise StateError("stored record has too many entries")
    return data


def _split_entries(data: Mapping[str, Any]) -> Tuple[List[AppliedName], List[Any]]:
    """``(readable entries, the values of the malformed ones, unchanged)``."""
    out: Dict[Tuple[int, str], AppliedName] = {}
    unreadable: List[Any] = []
    for value in data["applied"]:
        entry = _entry(value)
        if entry is None:
            unreadable.append(value)
        else:
            out[entry.key] = entry
    return list(out.values()), unreadable


def _entries(data: Mapping[str, Any]) -> List[AppliedName]:
    return _split_entries(data)[0]


def loads(text: Any) -> List[AppliedName]:
    """The renamed symbols in a stored record; ``None``/empty means no record."""
    if text is None or text == "":
        return []
    return _entries(_record(text))


def load_preferences(text: Any) -> Dict[str, str]:
    """The scheme preferences in a stored record (empty if absent or invalid)."""
    if text is None or text == "":
        return {}
    return _clean_preferences(_record(text).get("preferences"))


def load_record(text: Any) -> Tuple[List[AppliedName], Dict[str, str]]:
    """``(loads(text), load_preferences(text))``, parsing the record only once."""
    if text is None or text == "":
        return [], {}
    data = _record(text)
    return _entries(data), _clean_preferences(data.get("preferences"))


def load_full_record(text: Any) -> Tuple[List[AppliedName], Dict[str, str], List[Any]]:
    """:func:`load_record` plus the entries that could not be read, unchanged.

    A command that replaces the record passes them to :func:`dumps`, so a
    malformed entry is never silently erased.
    """
    if text is None or text == "":
        return [], {}, []
    data = _record(text)
    entries, unreadable = _split_entries(data)
    return entries, _clean_preferences(data.get("preferences")), unreadable


def merge(existing: Sequence[AppliedName], added: Sequence[AppliedName]) -> List[AppliedName]:
    """``existing`` updated with ``added`` (later entries replace earlier ones per symbol).

    An annotation-only entry never hides an earlier rename of the same
    symbol: the result stays a rename (with the comment and type of the new
    entry), so reverting still restores the original name.
    """
    out: Dict[Tuple[int, str], AppliedName] = {entry.key: entry for entry in existing}
    for entry in added:
        old = out.get(entry.key)
        if not entry.renamed and old is not None and old.renamed:
            entry = replace(entry, short_name=old.short_name, full_name=old.full_name, renamed=True)
        out[entry.key] = entry
    return list(out.values())

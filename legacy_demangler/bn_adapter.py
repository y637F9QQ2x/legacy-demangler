"""Binary Ninja adapter for Legacy Demangler.

Only this module and :mod:`.plugin` import ``binaryninja``.  The adapter
reads symbols and settings, renames symbols and applies types with results
from :mod:`.core`, records what it changed so it can be reverted, and
provides the class that plugs the demanglers into Binary Ninja's
``Demangler`` interface.
"""

from __future__ import annotations

import collections
import functools
import hashlib
import re
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import binaryninja as bn

from .core import state as state_codec
from .core.declarator import FUNDAMENTALS, Array, Function, MemberPointer, Named, Pointer, Type
from .core.delphi import with_known_classes
from .core.detector import CPP_RUNTIME_NAMES, VoteTally, candidates, choose, family_of, plausible_for_automatic
from .core.errors import Cancelled, StateError
from .core.model import (
    CC_CDECL,
    CC_FASTCALL,
    CC_MSFASTCALL,
    CC_STDCALL,
    BORLAND,
    CODEWARRIOR,
    DELPHI,
    KIND_DATA,
    SCHEMES,
    Demangled,
    Signature,
    split_qualified,
)
from .core.options import AUTO, KEEP, SETTINGS, STRIP, Options
from .core.plan import Survey, candidates_for, resolve, survey
from .core.reader import MAX_DEPTH, MAX_SYMBOL_LENGTH, automatic_steps
from .core.report import (
    STATUS_CURRENT,
    STATUS_OTHER,
    STATUS_REDEMANGLE,
    STATUS_RENAME,
    STATUS_USER,
    ReportRow,
    render_candidates,
    render_markdown,
    render_text,
)

__all__ = [
    "LOGGER_NAME",
    "STATE_COUNT_KEY",
    "STATE_KEY",
    "UNREADABLE_STATE_KEY",
    "ApplySummary",
    "HereResult",
    "RevertSummary",
    "automatic_name",
    "binary_context",
    "collect_report",
    "demangle_symbol_at",
    "demangle_symbols",
    "demangler_class",
    "describe_name",
    "get_logger",
    "has_mangled_symbol_at",
    "has_state",
    "load_state",
    "mangled_name_at",
    "options_for_view",
    "read_options",
    "revert",
    "session_lock",
    "to_bn_type",
]

LOGGER_NAME = "Legacy Demangler"
STATE_KEY = "legacy_demangler.state"
#: Where an unreadable record is kept before a command replaces it.
UNREADABLE_STATE_KEY = STATE_KEY + ".unreadable"
#: How many readable entries the record holds, stored beside it so the menu check never reads the record.
STATE_COUNT_KEY = STATE_KEY + ".count"
DEMANGLER_NAME = "LegacyDemangler"
#: Suffixes Binary Ninja appends to symbol names (import address table entries).
NAME_SUFFIXES = ("", "@IAT")
#: Symbols examined per operation at most (protects the UI on huge views).
MAX_SYMBOLS = 5_000_000
#: Symbols renamed between cancellation checks and progress reports.
APPLY_CHECK_INTERVAL = 512
AUTOMATIC_CACHE_SIZE = 8192
#: Largest result (characters of text) the automatic demangler's cache keeps; only the latest larger one is kept.
MAX_CACHED_RESULT = 2048
#: Seconds the automatic demangler keeps the settings it read.
OPTIONS_TTL = 2.0
#: Open files whose automatic-demangling votes are kept.
MAX_SESSIONS = 32
#: Deepest type nesting handed to Binary Ninja (pointer, array and function levels).
MAX_TYPE_DEPTH = 2 * MAX_DEPTH
#: Stored records at least this long have the menu's check remembered (keyed by length and hash).
STATE_MEMO_MIN_LENGTH = 256 * 1024
#: Records whose menu check is remembered.
STATE_MEMO_SIZE = 16
#: Distinct names per file that vote in automatic mode.
MAX_SESSION_NAMES = 2_000_000
#: Largest array type built from a name (bytes); larger counts are not applied.
MAX_ARRAY_BYTES = 16 * 1024 * 1024

# Symbol classes (see _classify).
RAW = "raw"  # auto-defined, never demangled
AUTOMATIC = "automatic"  # auto-defined, named by this plugin's automatic demangler
PLUGIN = "plugin"  # renamed by a Legacy Demangler command and unchanged since
USER = "user"  # user-defined (or renamed by the plugin and changed since)
OTHER = "other"  # auto-defined, named by something else (debug info, another demangler)

ProgressCallback = Callable[[str], None]
CancelCallback = Callable[[], bool]

_locks: Dict[Any, threading.Lock] = {}
_locks_guard = threading.Lock()


# --------------------------------------------------------------------- logging


class _ModuleLogger:
    """Fallback when ``binaryninja.log.Logger`` is unavailable."""

    def log_debug(self, message: str) -> None:
        bn.log_debug(message, LOGGER_NAME)

    def log_info(self, message: str) -> None:
        bn.log_info(message, LOGGER_NAME)

    def log_warn(self, message: str) -> None:
        bn.log_warn(message, LOGGER_NAME)

    def log_error(self, message: str) -> None:
        bn.log_error(message, LOGGER_NAME)


def get_logger(bv: Any = None) -> Any:
    """A logger tagged with this plugin's name (and the view's session, if any)."""
    try:
        session = getattr(getattr(bv, "file", None), "session_id", 0) or 0
        return bn.log.Logger(int(session), LOGGER_NAME)
    except Exception:
        return _ModuleLogger()


def session_lock(bv: Any) -> threading.Lock:
    """One lock per open file, so two operations never modify a view at once."""
    key = getattr(getattr(bv, "file", None), "session_id", None)
    if key is None:
        key = id(bv)
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = threading.Lock()
        return lock


# -------------------------------------------------------------------- settings


def _safe(producer: Callable[[], Any], default: Any = None) -> Any:
    try:
        return producer()
    except Exception:
        return default


def read_options(resource: Any = None) -> Options:
    """Current options from Binary Ninja's settings (defaults for anything unreadable).

    ``resource`` (a view) selects that file's and its project's settings.
    """
    values: Dict[str, Any] = {}
    try:
        settings = bn.Settings()
    except Exception:
        return Options()
    for key, properties in SETTINGS:
        try:
            if not settings.contains(key):
                continue
            if properties["type"] == "boolean":
                values[key] = bool(settings.get_bool(key, resource) if resource is not None else settings.get_bool(key))
            else:
                values[key] = str(settings.get_string(key, resource) if resource is not None else settings.get_string(key))
        except Exception:
            continue
    return Options.from_values(values)


def _platform_name(platform: Any) -> Optional[str]:
    name = _safe(lambda: platform.name)
    return name if isinstance(name, str) else None


def options_for_view(bv: Any, options: Optional[Options] = None) -> Options:
    """``options`` (default: the settings for ``bv``) with the underscore choice made for its platform."""
    base = options if options is not None else read_options(bv)
    return base.for_platform(_platform_name(_safe(lambda: bv.platform)))


_quick_options: Dict[Any, Tuple[float, Options]] = {}
_quick_guard = threading.Lock()


def _quick_options_for_view(bv: Any) -> Options:
    """:func:`options_for_view`, reused for :data:`OPTIONS_TTL` seconds (for menu validity checks)."""
    key = _safe(lambda: bv.file.session_id)
    if key is None:
        return options_for_view(bv)
    now = time.monotonic()
    with _quick_guard:
        cached = _quick_options.get(key)
        if cached is not None and now - cached[0] <= OPTIONS_TTL:
            return cached[1]
    options = options_for_view(bv)
    with _quick_guard:
        if len(_quick_options) > MAX_SESSIONS:
            _quick_options.clear()
        _quick_options[key] = (now, options)
    return options


# --------------------------------------------------------------------- symbols


def _symbols(bv: Any, start: Optional[int] = None, length: Optional[int] = None) -> List[Any]:
    return _capped_symbols(bv, start, length)[0]


def _capped_symbols(bv: Any, start: Optional[int] = None, length: Optional[int] = None) -> Tuple[List[Any], bool]:
    """``(symbols, truncated)``: at most :data:`MAX_SYMBOLS` symbols, and whether more were left out."""
    if start is None:
        found = _safe(lambda: bv.get_symbols(), [])
    else:
        found = _safe(lambda: bv.get_symbols(start, length), [])
    symbols = list(found or [])
    truncated = len(symbols) > MAX_SYMBOLS
    if truncated:
        get_logger(bv).log_warn(
            f"the view has {len(symbols):,} symbols; only the first {MAX_SYMBOLS:,} are examined"
        )
        del symbols[MAX_SYMBOLS:]
    return symbols, truncated


def _raw_name(sym: Any) -> Optional[str]:
    raw = _safe(lambda: sym.raw_name)
    if not isinstance(raw, str) or not raw or len(raw) > MAX_SYMBOL_LENGTH:
        return None
    return raw


def _name_suffix(sym: Any) -> Optional[str]:
    """The suffix Binary Ninja added to an undemangled name, or ``None`` if it is not one."""
    raw = _raw_name(sym)
    short = _safe(lambda: sym.short_name)
    if raw is None or not isinstance(short, str):
        return None
    for suffix in NAME_SUFFIXES:
        if short == raw + suffix:
            return suffix
    return None


def automatic_name(result: Demangled, include_parameters: bool) -> List[str]:
    """Qualified-name components handed to Binary Ninja by the automatic demangler.

    Always the components of the qualified name; with ``include_parameters``
    the parameter list (and trailing qualifiers) is appended to the last one.
    Return types and calling conventions are never part of the name.
    """
    components = list(result.components) or [result.name]
    if include_parameters and result.parameters:
        components[-1] += result.parameters
    return components


def _digest(text: str) -> bytes:
    """A fixed-size stand-in for a name (the caches below keep digests, not names of up to 64K characters)."""
    return hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16).digest()


class _DigestCache:
    """A bounded LRU memo of ``function(raw, *flags)`` keyed by the digest of ``raw``, never ``raw`` itself."""

    def __init__(self, function: Callable[..., Any], maxsize: int) -> None:
        functools.update_wrapper(self, function)
        self._function = function
        self._maxsize = maxsize
        self._data: "collections.OrderedDict[Tuple[Any, ...], Any]" = collections.OrderedDict()
        self._guard = threading.Lock()

    def __call__(self, raw: str, *flags: Any) -> Any:
        key = (_digest(raw),) + flags
        with self._guard:
            if key in self._data:
                self._data.move_to_end(key)
                return self._data[key]
        value = self._function(raw, *flags)
        with self._guard:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)
        return value

    def cache_clear(self) -> None:
        with self._guard:
            self._data.clear()


def _digest_cache(maxsize: int) -> Callable[[Callable[..., Any]], _DigestCache]:
    return lambda function: _DigestCache(function, maxsize)


@_digest_cache(maxsize=65536)
def _automatic_names(raw: str, strip: bool, extensions: bool) -> frozenset:
    """Digests (see :func:`_digest`) of every name the automatic demangler can have given ``raw``."""
    names: Set[bytes] = set()
    for result in candidates(raw, SCHEMES, strip_underscore=strip, extensions=extensions):
        names.update((_digest(result.full), _digest(result.name)))
        for parameters in (False, True):
            components = automatic_name(result, parameters)
            for separator in {result.separator, "::"}:
                names.add(_digest(separator.join(components)))
    return frozenset(names)


def _automatic_suffix(sym: Any, options: Optional[Options] = None) -> Optional[str]:
    """The kept suffix if an auto symbol's name came from this plugin's automatic demangler.

    The parsing flags of ``options`` are tried first (they were most likely
    in effect when the binary was loaded), then the other combinations.
    """
    raw = _raw_name(sym)
    if raw is None:
        return None
    current = [text for text in (_safe(lambda: sym.short_name), _safe(lambda: sym.full_name)) if isinstance(text, str)]
    first = (options.strip_underscore, options.mw_extensions) if options is not None else (False, False)
    flags = [first] + [combo for combo in ((False, False), (True, False), (False, True), (True, True)) if combo != first]
    for strip, extensions in flags:
        names = _automatic_names(raw, strip, extensions)
        if not names:
            continue
        for suffix in reversed(NAME_SUFFIXES):
            for text in current:
                if text.endswith(suffix) and _digest(text[: len(text) - len(suffix)]) in names:
                    return suffix
    return None


def _entry_suffix(entry: state_codec.AppliedName) -> str:
    for suffix in reversed(NAME_SUFFIXES):
        if suffix and entry.short_name.endswith(suffix):
            return suffix
    return ""


def _classify(
    sym: Any, recorded: Mapping[Tuple[int, str], state_codec.AppliedName], options: Optional[Options] = None
) -> Tuple[Optional[str], str]:
    """``(class, suffix to keep)`` of a symbol; the class is ``None`` for symbols never touched."""
    raw = _raw_name(sym)
    if raw is None or _safe(lambda: sym.type) == bn.SymbolType.LocalLabelSymbol:
        return None, ""
    if not _safe(lambda: bool(sym.auto), False):
        entry = recorded.get((_safe(lambda: int(sym.address), -1), raw))
        if entry is not None and entry.renamed and _safe(lambda: sym.short_name) == entry.short_name:
            return PLUGIN, _entry_suffix(entry)
        return USER, ""
    suffix = _name_suffix(sym)
    if suffix is not None:
        return RAW, suffix
    suffix = _automatic_suffix(sym, options)
    if suffix is not None:
        return AUTOMATIC, suffix
    return OTHER, ""


def _make_symbol(sym: Any, result: Demangled, suffix: str) -> Any:
    return bn.Symbol(
        sym.type,
        sym.address,
        result.name + suffix,
        result.full + suffix,
        sym.raw_name,
        _safe(lambda: sym.binding),
        _safe(lambda: sym.namespace),
        _safe(lambda: int(sym.ordinal), 0) or 0,
    )


def _unchanged(sym: Any, result: Demangled, suffix: str, kind: str = RAW, parameters: bool = True) -> bool:
    """True if ``sym`` already has the name the plugin would give it.

    A name from the automatic demangler also counts as unchanged when it is
    the automatic rendering of the same demangling (``parameters``: the
    Parameters in Automatically Demangled Names setting).
    """
    short = _safe(lambda: sym.short_name)
    if short == result.name + suffix and _safe(lambda: sym.full_name) == result.full + suffix:
        return True
    if kind == AUTOMATIC:
        return short == result.separator.join(automatic_name(result, parameters)) + suffix
    return False


class _Transaction:
    """``bv.undoable_transaction()`` when available (one undo step per command)."""

    def __init__(self, bv: Any) -> None:
        self._context = None
        factory = getattr(bv, "undoable_transaction", None)
        if callable(factory):
            self._context = factory()

    @property
    def undoable(self) -> bool:
        return self._context is not None

    def __enter__(self) -> "_Transaction":
        if self._context is not None:
            self._context.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        if self._context is not None:
            return self._context.__exit__(exc_type, exc, tb)
        return False


class _Bulk:
    """``bv.bulk_modify_symbols()`` when available."""

    def __init__(self, bv: Any) -> None:
        self._context = None
        factory = getattr(bv, "bulk_modify_symbols", None)
        if callable(factory):
            self._context = factory()

    def __enter__(self) -> None:
        if self._context is not None:
            self._context.__enter__()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        if self._context is not None:
            return self._context.__exit__(exc_type, exc, tb)
        return False


# ----------------------------------------------------------------------- types


class _Unsupported(Exception):
    """The signature has no faithful Binary Ninja type."""


_INTEGERS = {
    "bool": (1, False),
    "char": (1, True),
    "signed char": (1, True),
    "unsigned char": (1, False),
    "short": (2, True),
    "unsigned short": (2, False),
    "int": (4, True),
    "unsigned int": (4, False),
    "long long": (8, True),
    "unsigned long long": (8, False),
    "__int64": (8, True),
    "unsigned __int64": (8, False),
    "__int128": (16, True),
    "unsigned __int128": (16, False),
}
_SIZED_INTEGER = re.compile(r"(u?)int(\d{1,3})_t")
_REGISTER_CONVENTIONS = {
    CC_FASTCALL: ("register", "borland", "borland_fastcall", "borlandfastcall", "delphi", "pascal_register"),
}
#: Conventions that are all the single Microsoft x64 convention on 64-bit Windows:
#: Borland register (``__fastcall``), ``__stdcall`` and ``__msfastcall``
#: (``__fortran`` and ``__interrupt`` stay unsupported).
_WIN64_DEFAULT_CONVENTIONS = frozenset((CC_FASTCALL, CC_STDCALL, CC_MSFASTCALL))


class _TypeMapper:
    def __init__(self, platform: Any, scheme: str) -> None:
        self.platform = platform
        self.arch = _safe(lambda: platform.arch)
        self.scheme = scheme
        self.address_size = int(_safe(lambda: self.arch.address_size, 4) or 4)
        name = (_platform_name(platform) or "").lower()
        self.windows = name.startswith(("windows", "efi", "dos"))
        self.x86 = "x86" in name or "x86" in str(_safe(lambda: self.arch.name, ""))
        self.depth = 0

    # -- values ---------------------------------------------------------------------

    def named(self, type_: Named) -> Any:
        name = type_.name
        const = "const" in type_.cv.split()
        if name in FUNDAMENTALS:
            return self._qualified(self.fundamental(name), const)
        sized = _SIZED_INTEGER.fullmatch(name)
        if sized is not None:
            bits = int(sized.group(2))
            if bits not in (8, 16, 32, 64, 128):
                raise _Unsupported(name)
            return self._qualified(bn.Type.int(bits // 8, not sized.group(1)), const)
        if name == "__vec2x32float__":
            return bn.Type.array(bn.Type.float(4), 2)
        if not _is_type_name(name):
            raise _Unsupported(name)
        return bn.Type.named_type_reference(
            bn.NamedTypeReferenceClass.ClassNamedTypeClass, bn.QualifiedName(list(split_qualified(name))), const=const
        )

    def fundamental(self, name: str) -> Any:
        if name == "void":
            return bn.Type.void()
        if name == "bool":
            return bn.Type.bool()
        if name == "char":
            return bn.Type.char()
        if name == "wchar_t":
            return bn.Type.wide_char(2)  # Borland, Delphi and CodeWarrior: 16 bits
        if name in ("long", "unsigned long"):
            width = 8 if self.address_size == 8 and not self.windows else 4
            return bn.Type.int(width, name == "long")
        if name in _INTEGERS:
            width, signed = _INTEGERS[name]
            return bn.Type.int(width, signed)
        if name == "float":
            return bn.Type.float(4)
        if name == "double":
            return bn.Type.float(8)
        if name == "long double" and not self.x86:
            return bn.Type.float(8)
        raise _Unsupported(name)  # long double (x87, size differs per ABI), "..."

    @staticmethod
    def _qualified(type_: Any, const: bool) -> Any:
        if not const:
            return type_
        try:
            builder = type_.mutable_copy()
            builder.const = True
            return builder.immutable_copy()
        except Exception:
            return type_

    def type(self, type_: Type, parameter: bool = False) -> Any:
        """The Binary Ninja type of ``type_``; deeper than :data:`MAX_TYPE_DEPTH` levels it is unsupported."""
        self.depth += 1
        try:
            if self.depth > MAX_TYPE_DEPTH:
                # Never rely on RecursionError (which would also be logged as an API change).
                raise _Unsupported("type is nested too deeply")
            return self._type(type_, parameter)
        finally:
            self.depth -= 1

    def _type(self, type_: Type, parameter: bool) -> Any:
        if isinstance(type_, Named):
            return self.named(type_)
        if isinstance(type_, Pointer):
            references = {"*": None, "&": "ReferenceReferenceType", "&&": "RValueReferenceType"}
            if type_.token not in references:
                raise _Unsupported(type_.token)  # far, huge and _seg pointers
            target = type_.target
            if isinstance(target, Array) and not target.size:
                raise _Unsupported("pointer to an array of unknown size")
            kwargs: Dict[str, Any] = {"const": "const" in type_.cv.split()}
            reference = references[type_.token]
            if reference is not None:
                kwargs["ref_type"] = getattr(bn.ReferenceType, reference)
            return bn.Type.pointer(self.arch, self.type(target), **kwargs)
        if isinstance(type_, Array):
            if parameter:
                # An array parameter is a pointer to its first element.
                return bn.Type.pointer(self.arch, self.type(type_.target))
            size = type_.size
            if not (size.isascii() and size.isdigit()):
                raise _Unsupported("array of unknown or invalid size")
            count = int(size)
            element = self.type(type_.target)
            width = _safe(lambda: int(element.width), 0) or 1
            # The count comes from the name: never hand Binary Ninja a huge or empty array.
            if count <= 0 or count * width > MAX_ARRAY_BYTES:
                raise _Unsupported("array is too large")
            return bn.Type.array(element, count)
        if isinstance(type_, Function):
            return self.function(type_.parameters, type_.result, _NESTED_CONVENTIONS.get(type_.convention), None)
        assert isinstance(type_, MemberPointer)
        raise _Unsupported("pointer to member")

    # -- functions ------------------------------------------------------------------

    def function(
        self, parameters: Sequence[Type], result: Optional[Type], convention: Optional[str], this: Optional[Any]
    ) -> Any:
        variadic = bool(parameters) and parameters[-1] == Named("...")
        if variadic:
            parameters = parameters[:-1]
        if any(parameter == Named("...") for parameter in parameters):
            raise _Unsupported("'...' before the last parameter")
        if len(parameters) == 1 and parameters[0] == Named("void"):
            parameters = ()
        if any(_by_value_class(parameter) for parameter in parameters[:-1]):
            # The name does not give the size of a class passed by value, so
            # the location of every later parameter would be a guess.
            raise _Unsupported("class passed by value before another parameter")
        mapped = []
        if this is not None:
            mapped.append(bn.FunctionParameter(this, "this"))
        mapped.extend(bn.FunctionParameter(self.type(parameter, parameter=True), "") for parameter in parameters)
        if result is None:
            returns = bn.Type.void().with_confidence(0)  # not encoded: let analysis decide
        else:
            returns = self.type(result)
        count = len(parameters) + (this is not None)
        cc = self.convention(convention, parameters, count, variadic)
        return bn.Type.function(returns, mapped, cc, variadic)

    def convention(self, convention: Optional[str], parameters: Sequence[Type], count: int, variadic: bool) -> Any:
        if convention is None:
            return None
        if not self.x86 or self.address_size != 4:
            if convention == CC_CDECL:
                return None
            if self.windows and self.x86 and self.address_size == 8 and convention in _WIN64_DEFAULT_CONVENTIONS:
                # On 64-bit Windows the compilers (Delphi's dcc64 still writes
                # Borland names) map Borland register (__fastcall), __stdcall and
                # __msfastcall to the one Microsoft x64 convention: the platform default.
                return None
            raise _Unsupported(convention)
        if convention == CC_CDECL:
            return _safe(lambda: self.platform.cdecl_calling_convention)
        if convention == CC_STDCALL:
            found = _safe(lambda: self.platform.stdcall_calling_convention)
            if found is None:
                raise _Unsupported(convention)
            return found
        if convention == CC_MSFASTCALL:
            found = _safe(lambda: self.platform.fastcall_calling_convention)
            if found is None:
                raise _Unsupported(convention)
            return found
        names = _REGISTER_CONVENTIONS.get(convention)
        if names is None:
            raise _Unsupported(convention)  # __fortran, __interrupt
        available = self._conventions()
        for name in names:
            if name in available:
                return available[name]
        if (
            convention == CC_FASTCALL
            and "regparm" in available
            and not variadic
            and count <= 3
            and all(_register_sized(parameter) for parameter in parameters)
        ):
            # Borland's register convention passes the first three integer
            # arguments in EAX, EDX and ECX, exactly like regparm(3).
            return available["regparm"]
        raise _Unsupported(convention)

    def _conventions(self) -> Dict[str, Any]:
        found: Dict[str, Any] = {}
        for cc in _safe(lambda: list(self.platform.calling_conventions), []) or []:
            name = _safe(lambda: str(cc.name))
            if name:
                found.setdefault(name.lower(), cc)
        arch_conventions = _safe(lambda: dict(self.arch.calling_conventions), {}) or {}
        for name, cc in arch_conventions.items():
            found.setdefault(str(name).lower(), cc)
        return found


_NESTED_CONVENTIONS = {
    None: None,
    "__fastcall": CC_FASTCALL,
    "__stdcall": CC_STDCALL,
    "__msfastcall": CC_MSFASTCALL,
    "__fortran": "fortran",
    "__interrupt": "interrupt",
}


def _is_type_name(name: str) -> bool:
    """A qualified class name (spaces only inside template arguments)."""
    if not name or name.startswith(("::", "{")) or name.endswith("::"):
        return False
    depth = 0
    for char in name:
        if char in "<(":
            depth += 1
        elif char in ">)":
            depth -= 1
        elif char == " " and depth <= 0:
            return False
    return depth == 0


def _by_value_class(type_: Type) -> bool:
    """A class, structure or enumeration passed or returned by value (its size is not in the name)."""
    return (
        isinstance(type_, Named)
        and type_.name not in FUNDAMENTALS
        and _SIZED_INTEGER.fullmatch(type_.name) is None
        and type_.name != "__vec2x32float__"
    )


def _register_sized(type_: Type) -> bool:
    if isinstance(type_, Pointer):
        return type_.token in ("*", "&")
    if isinstance(type_, Array):
        return True  # passed as a pointer
    if isinstance(type_, Named):
        return type_.name in ("bool", "char", "signed char", "unsigned char", "wchar_t", "short", "unsigned short",
                              "int", "unsigned int", "long", "unsigned long")
    return False


def to_bn_type(result: Demangled, platform: Any, guess_prototypes: bool = False) -> Optional[Any]:
    """The function prototype or variable type ``result`` describes, or ``None``.

    ``None`` when the mangled name does not determine the type completely: the
    scheme encodes no data type; a class-qualified function might be static
    (so the presence of ``this`` is unknown); the compiler passes arguments the
    name does not list (constructor and destructor flags, or the hidden result
    pointer of a function returning a structure or class by value); a class
    passed by value hides the location of the later parameters; or a type,
    calling convention or memory model has no faithful equivalent on
    ``platform``.

    A function whose name does not encode the return type (Borland, Delphi,
    and most CodeWarrior functions) may return a string,
    interface or structure through a hidden argument, so it only gets a
    prototype with ``guess_prototypes`` (the return type is then left to
    analysis with confidence 0).
    """
    signature: Optional[Signature] = result.signature
    if signature is None or platform is None or _safe(lambda: platform.arch) is None:
        return None
    mapper = _TypeMapper(platform, result.scheme)
    try:
        if result.kind == KIND_DATA:
            if signature.variable is None:
                return None
            return mapper.type(signature.variable)
        if signature.variable is not None or signature.member is None or signature.hidden_arguments:
            return None
        if signature.result is None:
            if not guess_prototypes:
                return None
        elif _by_value_class(signature.result):
            return None  # returned through a hidden pointer the name does not list
        this = None
        if signature.member:
            if not signature.owner:
                return None
            owner = Named(signature.owner, signature.this_cv)
            this = bn.Type.pointer(mapper.arch, mapper.named(owner))
        return mapper.function(signature.parameters, signature.result, signature.convention, this)
    except _Unsupported:
        return None
    except Exception as exc:
        # Most likely a changed Binary Ninja type API: say so once instead of
        # silently applying no types at all.
        _log_type_error(result, exc)
        return None


_type_errors_logged: Set[type] = set()
_type_errors_guard = threading.Lock()


def _log_type_error(result: Demangled, exc: Exception) -> None:
    """Log the first unexpected error of each exception class while building types."""
    with _type_errors_guard:
        if type(exc) in _type_errors_logged:
            return
        _type_errors_logged.add(type(exc))
    try:
        get_logger().log_warn(f"could not build a type for {result.mangled}: {type(exc).__name__}: {exc}")
    except Exception:
        pass


def _type_text(type_: Any) -> str:
    return str(_safe(lambda: str(type_), "") or "")


# ----------------------------------------------------------------------- state


def _read_state(
    bv: Any,
) -> Tuple[List[state_codec.AppliedName], Dict[str, str], Any, Optional[StateError], List[Any]]:
    """``(renamed symbols, binary preferences, stored value, error, unreadable entries)``.

    The error is set for an unreadable record; the unreadable entries are
    the malformed entries of a readable one (unchanged, so they can be kept).
    """
    try:
        raw = bv.query_metadata(STATE_KEY)
    except Exception:
        return [], {}, None, None, []
    try:
        entries, preferences, unreadable = state_codec.load_full_record(raw)
    except StateError as exc:
        return [], {}, raw, exc, []
    if unreadable:
        get_logger(bv).log_warn(
            f"ignored at least {len(unreadable):,} malformed {'entry' if len(unreadable) == 1 else 'entries'} "
            "of the stored record (they are kept in it)"
        )
    return entries, preferences, raw, None, unreadable


def _readable_state(bv: Any) -> Tuple[List[state_codec.AppliedName], Dict[str, str], List[Any]]:
    """:func:`load_state` plus the malformed entries of the record (see :func:`_read_state`)."""
    entries, preferences, _, error, unreadable = _read_state(bv)
    if error is not None:
        get_logger(bv).log_warn(f"ignoring the stored record: {error}")
    return entries, preferences, unreadable


def load_state(bv: Any) -> Tuple[List[state_codec.AppliedName], Dict[str, str]]:
    """``(renamed symbols, binary preferences)`` recorded in the view; empty if none."""
    entries, preferences, _ = _readable_state(bv)
    return entries, preferences


_MISSING = object()


def _writable_state(bv: Any) -> Tuple[List[state_codec.AppliedName], Dict[str, str], List[Any]]:
    """:func:`_readable_state` for a command that changes the view and then saves a new record.

    A record written by a newer version of the plugin is never replaced (the
    command stops before changing anything).  Any other unreadable record is
    kept under :data:`UNREADABLE_STATE_KEY` before the new record replaces it.
    The malformed entries of a readable record are returned so the new
    record keeps them.
    """
    entries, preferences, raw, error, unreadable = _read_state(bv)
    if error is None:
        return entries, preferences, unreadable
    if isinstance(error, state_codec.NewerStateError):
        raise StateError("the stored record was written by a newer Legacy Demangler; update it to change this file")
    logger = get_logger(bv)
    logger.log_warn(f"ignoring the stored record: {error}")
    if raw is not None and _safe(lambda: bv.query_metadata(UNREADABLE_STATE_KEY), _MISSING) is _MISSING:
        bv.store_metadata(UNREADABLE_STATE_KEY, raw)
        logger.log_warn(f"the unreadable record was kept as metadata {UNREADABLE_STATE_KEY!r}")
    return [], {}, []


_state_memo: "collections.OrderedDict[Tuple[type, int, int], bool]" = collections.OrderedDict()
_state_memo_guard = threading.Lock()


def has_state(bv: Any) -> bool:
    """True if the view holds a record with something to revert.

    This is a menu check run on the UI thread whenever a menu is built, so it
    reads only the entry count stored beside the record (:data:`STATE_COUNT_KEY`),
    never the record itself.  A record written without the count (by an
    earlier version) is parsed once; the answer for a large one is
    remembered by its length and hash: parsing a record of many thousand
    entries takes seconds.
    """
    count = _safe(lambda: bv.query_metadata(STATE_COUNT_KEY))
    if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= state_codec.MAX_ENTRIES:
        return count > 0
    try:
        raw = bv.query_metadata(STATE_KEY)
    except Exception:
        return False
    key = None
    if isinstance(raw, (str, bytes)) and len(raw) >= STATE_MEMO_MIN_LENGTH:
        key = (type(raw), len(raw), hash(raw))
        with _state_memo_guard:
            known = _state_memo.get(key)
            if known is not None:
                _state_memo.move_to_end(key)
                return known
    try:
        result = bool(state_codec.loads(raw))
    except StateError as exc:
        get_logger(bv).log_warn(f"ignoring the stored record: {exc}")
        result = False
    if key is not None:
        with _state_memo_guard:
            _state_memo[key] = result
            while len(_state_memo) > STATE_MEMO_SIZE:
                _state_memo.popitem(last=False)
    return result


def _save_state(
    bv: Any,
    entries: Sequence[state_codec.AppliedName],
    preferences: Mapping[str, str],
    unreadable: Sequence[Any] = (),
) -> None:
    """Store the record (with the malformed entries of the previous one) and its entry count."""
    if entries or unreadable:
        bv.store_metadata(STATE_KEY, state_codec.dumps(entries, preferences, unreadable))
        bv.store_metadata(STATE_COUNT_KEY, len(entries))
    else:
        _safe(lambda: bv.remove_metadata(STATE_KEY))
        _safe(lambda: bv.remove_metadata(STATE_COUNT_KEY))


def _recorded(entries: Iterable[state_codec.AppliedName]) -> Dict[Tuple[int, str], state_codec.AppliedName]:
    return {entry.key: entry for entry in entries}


# ---------------------------------------------------------------- operations


@dataclass
class ApplySummary:
    examined: int = 0
    renamed: int = 0
    unchanged: int = 0
    comments: int = 0
    types: int = 0
    replaced_automatic: int = 0
    skipped_user: int = 0
    skipped_other: int = 0
    schemes_enabled: bool = True
    by_scheme: Dict[str, int] = field(default_factory=dict)
    preferences: Dict[str, str] = field(default_factory=dict)
    #: Malformed entries of the stored record (ignored, kept in the new record).
    unreadable_entries: int = 0
    #: The view has more than :data:`MAX_SYMBOLS` symbols; only that many were examined.
    truncated: bool = False


@dataclass
class RevertSummary:
    restored: int = 0
    changed_since: int = 0
    comments: int = 0
    types_removed: int = 0
    types_kept: int = 0
    #: Malformed entries of the stored record (cannot be reverted, kept in the record).
    unreadable_entries: int = 0


def _progress_adapter(progress: Optional[ProgressCallback]) -> Optional[Callable[[int, int], None]]:
    if progress is None:
        return None

    def report(done: int, total: int) -> None:
        percent = done * 100 // total if total else 100
        progress(f"Legacy Demangler: reading names ({percent}%)")

    return report


_FUNCTION_SYMBOLS = ("FunctionSymbol", "LibraryFunctionSymbol")
_DATA_SYMBOLS = ("DataSymbol",)


def _symbol_kind(sym: Any) -> str:
    sym_type = _safe(lambda: sym.type)
    for name in _FUNCTION_SYMBOLS:
        if sym_type == getattr(bn.SymbolType, name, None):
            return "function"
    for name in _DATA_SYMBOLS:
        if sym_type == getattr(bn.SymbolType, name, None):
            return "data"
    if sym_type == getattr(bn.SymbolType, "ImportAddressSymbol", None):
        return "import"
    return ""


def _planned_type(
    bv: Any, sym: Any, result: Demangled, previous: Optional[state_codec.AppliedName], guess_prototypes: bool
) -> Optional[Tuple[str, Any, Any]]:
    """``(kind, type, target)`` the commands would apply to ``sym``, or ``None``.

    ``kind`` is ``"function"`` (``target`` the function) or ``"data"``
    (``target`` the address).  ``None`` when the name determines no type,
    when the user set a type there (types an earlier run applied and nobody
    changed since are replaced) or when the symbol already has that type.
    """
    kind = _symbol_kind(sym)
    if not kind:
        return None
    platform = _safe(lambda: bv.platform)
    type_ = to_bn_type(result, platform, guess_prototypes)
    if type_ is None:
        return None
    address = sym.address
    ours = previous.applied_type if previous is not None else None
    if kind == "function":
        if result.kind == KIND_DATA:
            return None
        func = _safe(lambda: bv.get_function_at(address))
        if func is None:
            return None
        current = _type_text(func.type)
        if _safe(lambda: bool(func.has_user_type), True):
            if ours is None or ours[0] != "function" or current != ours[1]:
                return None
        if current and current == _type_text(type_):
            return None
        return "function", type_, func
    if kind == "import":
        if result.kind == KIND_DATA:
            return None
        arch = _safe(lambda: platform.arch)
        type_ = bn.Type.pointer(arch, type_)
    elif result.kind != KIND_DATA:
        return None
    var = _safe(lambda: bv.get_data_var_at(address))
    if var is not None:
        current = _type_text(var.type)
        if not _safe(lambda: bool(var.auto_discovered), False):
            if ours is None or ours[0] != "data" or current != ours[1]:
                return None
        if current and current == _type_text(type_):
            return None
    return "data", type_, address


def _apply_type(
    bv: Any, sym: Any, result: Demangled, previous: Optional[state_codec.AppliedName], guess_prototypes: bool
) -> Optional[Tuple[str, str]]:
    """Apply the type ``result`` describes (see :func:`_planned_type`); ``(kind, text)`` if applied."""
    planned = _planned_type(bv, sym, result, previous, guess_prototypes)
    if planned is None:
        return None
    kind, type_, target = planned
    if kind == "function":
        target.set_user_type(type_)
        return "function", _type_text(target.type) or _type_text(type_)
    bv.define_user_data_var(target, type_)
    return "data", _type_text(type_)


@dataclass
class _Target:
    sym: Any
    result: Demangled
    suffix: str
    kind: str
    entry: Optional[state_codec.AppliedName]
    rename: bool = True


def _plan(
    bv: Any,
    options: Options,
    progress: Optional[ProgressCallback],
    is_cancelled: Optional[CancelCallback],
    write: bool = False,
):
    """``(symbols with their class, plan, recorded entries, recorded by key, unreadable entries, truncated)``.

    ``write``: the caller changes the view and saves a new record afterwards
    (see :func:`_writable_state`).  ``truncated``: the view has more than
    :data:`MAX_SYMBOLS` symbols and only that many were examined.
    """
    if write:
        entries, _, unreadable = _writable_state(bv)
    else:
        entries, _, unreadable = _readable_state(bv)
    recorded = _recorded(entries)
    classified = []
    symbols, truncated = _capped_symbols(bv)
    total = len(symbols)
    for index, sym in enumerate(symbols):
        if index % APPLY_CHECK_INTERVAL == 0:
            if is_cancelled is not None and is_cancelled():
                raise Cancelled("cancelled")
            if progress is not None:
                progress(f"Legacy Demangler: classifying symbols ({index:,}/{total:,})")
        kind, suffix = _classify(sym, recorded, options)
        if kind is not None:
            classified.append((sym, kind, suffix))
    plan = resolve((sym.raw_name for sym, _, _ in classified), options, _progress_adapter(progress), is_cancelled)
    return classified, plan, entries, recorded, unreadable, truncated


def _status(kind: str, sym: Any, result: Demangled, suffix: str, options: Options) -> str:
    if kind in (RAW, AUTOMATIC, PLUGIN) and _unchanged(sym, result, suffix, kind, options.automatic_parameters):
        return STATUS_CURRENT
    if kind == RAW or kind == PLUGIN:
        return STATUS_RENAME
    if kind == AUTOMATIC:
        return STATUS_REDEMANGLE
    if kind == USER:
        return STATUS_USER
    return STATUS_OTHER


def _annotations_enabled(options: Options) -> bool:
    return options.add_comments or options.apply_types


def _record_entry(target: _Target, comment: Optional[str]) -> state_codec.AppliedName:
    """The record of what a command did to ``target`` (its type is filled in later)."""
    sym, result, suffix, previous = target.sym, target.result, target.suffix, target.entry
    applied_type = previous.applied_type if previous is not None else None
    if target.rename:
        return state_codec.AppliedName(
            sym.address, sym.raw_name, result.name + suffix, result.full + suffix, result.scheme, comment, applied_type
        )
    if previous is not None and previous.renamed:
        short, full = previous.short_name, previous.full_name
    else:
        short = _safe(lambda: sym.short_name, "") or result.name + suffix
        full = _safe(lambda: sym.full_name, "") or result.full + suffix
    return state_codec.AppliedName(
        sym.address,
        sym.raw_name,
        short,
        full,
        result.scheme,
        comment,
        applied_type,
        renamed=previous.renamed if previous is not None else False,
    )


def _worth_recording(entry: state_codec.AppliedName) -> bool:
    return entry.renamed or entry.comment is not None or entry.applied_type is not None


def demangle_symbols(
    bv: Any,
    options: Optional[Options] = None,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
) -> ApplySummary:
    """Rename every symbol with a legacy mangled name that the plugin may rename.

    That is every auto-defined symbol whose name was never demangled or was
    demangled by this plugin's automatic demangler, and every symbol a
    previous run renamed (if unchanged since), so the whole binary follows
    the current settings and the binary's own votes.  User-defined names are
    left alone.  Symbols that already have the right name (for example from
    automatic demangling) still get the signature comment and the type the
    settings ask for.  All changes form one undo step and are recorded for
    :func:`revert`.
    """
    options = options_for_view(bv, options)
    classified, plan, existing, recorded, unreadable, truncated = _plan(bv, options, progress, is_cancelled, write=True)
    summary = ApplySummary(
        examined=len(classified),
        preferences=dict(plan.preferences),
        schemes_enabled=bool(options.schemes),
        unreadable_entries=len(unreadable),
        truncated=truncated,
    )
    targets: List[_Target] = []
    for sym, kind, suffix in classified:
        result = plan.results.get(sym.raw_name)
        if result is None:
            continue
        if kind == USER:
            summary.skipped_user += 1
        elif kind == OTHER:
            summary.skipped_other += 1
        else:
            rename = not _unchanged(sym, result, suffix, kind, options.automatic_parameters)
            if not rename:
                summary.unchanged += 1
            targets.append(_Target(sym, result, suffix, kind, recorded.get((sym.address, sym.raw_name)), rename))
    if not any(target.rename for target in targets) and not (targets and _annotations_enabled(options)):
        return summary
    # The record of this run must fit (checked before anything changes, not after every rename).
    keys = {entry.key for entry in existing} | {(target.sym.address, target.sym.raw_name) for target in targets}
    if len(keys) + len(unreadable) > state_codec.MAX_ENTRIES:
        raise StateError(
            f"too many renamed symbols to record ({len(keys) + len(unreadable):,} > {state_codec.MAX_ENTRIES:,})"
        )
    applied: List[state_codec.AppliedName] = []
    done: List[_Target] = []
    seen = set()
    total = len(targets)
    with _Transaction(bv):
        with _Bulk(bv):
            for index, target in enumerate(targets):
                if index % APPLY_CHECK_INTERVAL == 0:
                    if is_cancelled is not None and is_cancelled():
                        raise Cancelled("cancelled")
                    if progress is not None:
                        progress(f"Legacy Demangler: updating symbols ({index:,}/{total:,})")
                sym, result, suffix = target.sym, target.result, target.suffix
                key = (sym.address, int(sym.type), sym.raw_name)
                if key in seen:
                    continue
                seen.add(key)
                if target.rename:
                    bv.define_user_symbol(_make_symbol(sym, result, suffix))
                    summary.renamed += 1
                    if target.kind == AUTOMATIC:
                        summary.replaced_automatic += 1
                    summary.by_scheme[result.scheme] = summary.by_scheme.get(result.scheme, 0) + 1
                comment, wrote = _comment(bv, sym.address, result, target.entry, options)
                if wrote:
                    summary.comments += 1
                applied.append(_record_entry(target, comment))
                done.append(target)
        if progress is not None:
            progress(f"Legacy Demangler: updating symbols ({total:,}/{total:,})")
        if options.apply_types:
            applied = _apply_types(bv, done, applied, summary, is_cancelled, options.guess_prototypes)
        applied = [entry for entry in applied if _worth_recording(entry)]
        if applied:
            _save_state(bv, state_codec.merge(existing, applied), plan.preferences, unreadable)
    return summary


def _apply_types(
    bv: Any,
    targets: Sequence[_Target],
    applied: List[state_codec.AppliedName],
    summary: Any,
    is_cancelled: Optional[CancelCallback],
    guess_prototypes: bool,
) -> List[state_codec.AppliedName]:
    """``applied`` with the types applied to ``targets`` (same order) recorded."""
    out = []
    for index, (target, entry) in enumerate(zip(targets, applied)):
        if index % APPLY_CHECK_INTERVAL == 0 and is_cancelled is not None and is_cancelled():
            raise Cancelled("cancelled")
        applied_type = _apply_type(bv, target.sym, target.result, target.entry, guess_prototypes)
        if applied_type is not None:
            summary.types += 1
            entry = replace(entry, applied_type=applied_type)
        out.append(entry)
    return out


def _comment(
    bv: Any, address: int, result: Demangled, previous: Optional[state_codec.AppliedName], options: Options
) -> Tuple[Optional[str], bool]:
    """``(comment the plugin owns at address, changed now)``.

    The signature comment is written when enabled and the address has no
    comment, or still has the one an earlier run wrote (which is updated).
    """
    current = _safe(lambda: bv.get_comment_at(address), "") or ""
    ours = previous is not None and previous.comment is not None and previous.comment == current
    if _wants_comment(result, current, ours, options):
        if current != result.full:
            bv.set_comment_at(address, result.full)
            return result.full, True
        return result.full, False
    return (current if ours else None), False


def _wants_comment(result: Demangled, current: str, ours: bool, options: Options) -> bool:
    return options.add_comments and result.full != result.name and (not current or ours)


def _would_comment(bv: Any, address: int, result: Demangled, previous: Optional[state_codec.AppliedName], options: Options) -> bool:
    """True if :func:`_comment` would change the comment at ``address``."""
    current = _safe(lambda: bv.get_comment_at(address), "") or ""
    ours = previous is not None and previous.comment is not None and previous.comment == current
    return _wants_comment(result, current, ours, options) and current != result.full


# ------------------------------------------------------------ binary context


@dataclass(frozen=True)
class _ContextEntry:
    key: Tuple[Any, ...]
    survey: Survey


_contexts: "collections.OrderedDict[Any, _ContextEntry]" = collections.OrderedDict()
_contexts_guard = threading.Lock()


def binary_context(
    bv: Any,
    options: Optional[Options] = None,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
) -> Survey:
    """What all of the binary's names decide (votes and proven classes), as Demangle All Symbols sees it.

    The result is kept per open file until its symbols or the options change.
    """
    options = options_for_view(bv, options)
    names = [raw for raw in (_raw_name(sym) for sym in _symbols(bv)) if raw is not None]
    session = _safe(lambda: bv.file.session_id)
    key = (options, len(names), hash(tuple(names)))
    if session is not None:
        with _contexts_guard:
            cached = _contexts.get(session)
            if cached is not None and cached.key == key:
                _contexts.move_to_end(session)
                return cached.survey
    found = survey(names, options, _progress_adapter(progress), is_cancelled)
    if session is not None:
        with _contexts_guard:
            _contexts[session] = _ContextEntry(key, found)
            _contexts.move_to_end(session)
            while len(_contexts) > MAX_SESSIONS:
                _contexts.popitem(last=False)
    return found


def _decided(
    bv: Any,
    options: Options,
    progress: Optional[ProgressCallback],
    is_cancelled: Optional[CancelCallback],
    need_classes: bool,
):
    """``(recorded preferences, families decided for the binary, proven classes)``.

    The preferences recorded by the last Demangle All Symbols run win (they
    are what was applied); otherwise the votes of all of the binary's names.
    The names are only read when nothing is recorded or ``need_classes``.
    """
    _, recorded = load_state(bv)
    if recorded and not need_classes:
        return recorded, recorded, frozenset()
    context = binary_context(bv, options, progress, is_cancelled)
    return recorded, (recorded or dict(context.voted)), context.classes


@dataclass
class HereResult:
    """What Demangle Symbol Here did: renamed and annotated symbols, and the reasons others were skipped."""

    renamed: List[Tuple[Any, Demangled]] = field(default_factory=list)
    skipped: List[Tuple[str, str]] = field(default_factory=list)
    types: int = 0
    comments: int = 0
    annotated: List[Tuple[Any, Demangled]] = field(default_factory=list)


def _symbols_near(bv: Any, address: int) -> List[Any]:
    """Symbols defined at ``address``, then those its instruction or data references."""
    found = [sym for sym in _symbols(bv, address, 1) if _safe(lambda: sym.address) == address]
    targets: List[int] = []
    for refs in (
        _safe(lambda: list(bv.get_code_refs_from(address)), []),
        _safe(lambda: list(bv.get_data_refs_from(address)), []),
    ):
        for target in refs or []:
            if isinstance(target, int) and target != address and target not in targets:
                targets.append(target)
    for target in targets[:16]:
        found.extend(sym for sym in _symbols(bv, target, 1) if _safe(lambda: sym.address) == target)
    return found


_SKIP_REASONS = {
    USER: "it was named by the user",
    OTHER: "its name comes from another source (debug information or another demangler)",
}
_ALREADY = "it is already demangled this way"


def demangle_symbol_at(
    bv: Any,
    address: int,
    options: Optional[Options] = None,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
) -> HereResult:
    """Rename the mangled symbol at ``address`` or referenced from it.

    Ties between schemes are resolved like :func:`demangle_symbols` would:
    with the preferences recorded by its last run on this view, or else with
    the votes of all of the binary's names (see :func:`binary_context`).  A
    symbol that already has the right name still gets the comment and type
    the settings ask for.
    """
    options = options_for_view(bv, options)
    entries, _, unreadable = _writable_state(bv)
    recorded = _recorded(entries)
    # Proven classes only matter for guessed Delphi prototypes.
    need_classes = options.apply_types and options.guess_prototypes
    recorded_preferences, decided, classes = _decided(bv, options, progress, is_cancelled, need_classes)
    preferences = options.effective_preferences(decided)
    outcome = HereResult()
    work: List[_Target] = []
    seen = set()
    for sym in _symbols_near(bv, address):
        raw = _raw_name(sym)
        if raw is None or (sym.address, raw) in seen:
            continue
        seen.add((sym.address, raw))
        result = choose(candidates_for(raw, options), preferences)
        if result is None:
            continue
        result = with_known_classes(result, classes)
        kind, suffix = _classify(sym, recorded, options)
        if kind in (USER, OTHER):
            outcome.skipped.append((raw, _SKIP_REASONS[kind]))
        elif kind is not None:
            rename = not _unchanged(sym, result, suffix, kind, options.automatic_parameters)
            if rename or _annotations_enabled(options):
                work.append(_Target(sym, result, suffix, kind, recorded.get((sym.address, raw)), rename))
            else:
                outcome.skipped.append((raw, _ALREADY))
    if not work:
        return outcome
    applied = []
    with _Transaction(bv):
        for target in work:
            sym, result, suffix = target.sym, target.result, target.suffix
            if target.rename:
                bv.define_user_symbol(_make_symbol(sym, result, suffix))
            comment, wrote = _comment(bv, sym.address, result, target.entry, options)
            if wrote:
                outcome.comments += 1
            entry = _record_entry(target, comment)
            new_type = _apply_type(bv, sym, result, target.entry, options.guess_prototypes) if options.apply_types else None
            if new_type is not None:
                entry = replace(entry, applied_type=new_type)
                outcome.types += 1
            if target.rename:
                outcome.renamed.append((sym, result))
            elif wrote or new_type is not None:
                outcome.annotated.append((sym, result))
            else:
                outcome.skipped.append((sym.raw_name, _ALREADY))
            if _worth_recording(entry) and (target.rename or wrote or new_type is not None or target.entry is not None):
                applied.append(entry)
        if applied:
            stored = recorded_preferences or options.effective_preferences(decided)
            _save_state(bv, state_codec.merge(entries, applied), stored, unreadable)
    return outcome


@_digest_cache(maxsize=4096)
def _is_mangled(raw: str, schemes: Tuple[str, ...], strip: bool, extensions: bool) -> bool:
    """Whether ``raw`` demangles with these options (cached: menus ask again on every right-click).

    Runs on the UI thread, so each name gets the small step budget of
    :func:`~.core.reader.automatic_steps`.
    """
    options = Options(schemes=schemes, strip_underscore=strip, mw_extensions=extensions)
    return bool(candidates_for(raw, options, max_steps=automatic_steps(len(raw))))


def has_mangled_symbol_at(bv: Any, address: int, options: Optional[Options] = None) -> bool:
    """True if a symbol at ``address`` (or referenced from it) has a legacy mangled name."""
    options = options_for_view(bv, options) if options is not None else _quick_options_for_view(bv)
    for sym in _symbols_near(bv, address):
        raw = _raw_name(sym)
        if raw is not None and _is_mangled(raw, options.schemes, options.strip_underscore, options.mw_extensions):
            return True
    return False


def mangled_name_at(bv: Any, address: int, options: Optional[Options] = None) -> Optional[str]:
    """The raw name of the first symbol at (or referenced from) ``address`` with a legacy mangled name."""
    options = options_for_view(bv, options)
    for sym in _symbols_near(bv, address):
        raw = _raw_name(sym)
        # The same (cached) check as has_mangled_symbol_at, the command's menu check.
        if raw is not None and _is_mangled(raw, options.schemes, options.strip_underscore, options.mw_extensions):
            return raw
    return None


def _find_renamed(bv: Any, entry: state_codec.AppliedName) -> Optional[Any]:
    for sym in _symbols(bv, entry.address, 1):
        if (
            _safe(lambda: sym.address) == entry.address
            and not _safe(lambda: bool(sym.auto), True)
            and _safe(lambda: sym.raw_name) == entry.raw_name
            and _safe(lambda: sym.short_name) == entry.short_name
        ):
            return sym
    return None


def _revert_type(bv: Any, entry: state_codec.AppliedName, summary: RevertSummary) -> None:
    if entry.applied_type is None:
        return
    kind, text = entry.applied_type
    if kind == "data":
        var = _safe(lambda: bv.get_data_var_at(entry.address))
        if var is not None and not _safe(lambda: bool(var.auto_discovered), True) and _type_text(var.type) == text:
            bv.undefine_user_data_var(entry.address)
            summary.types_removed += 1
        return
    func = _safe(lambda: bv.get_function_at(entry.address))
    if func is not None and _type_text(func.type) == text:
        summary.types_kept += 1  # Binary Ninja cannot remove a user prototype


def revert(
    bv: Any, progress: Optional[ProgressCallback] = None, is_cancelled: Optional[CancelCallback] = None
) -> RevertSummary:
    """Undo the renames, comments and types recorded in the view (anything changed since is kept).

    ``progress`` receives a status text periodically and ``is_cancelled`` is
    polled; when it returns true :class:`~.core.errors.Cancelled` is raised
    and the undoable transaction rolls back what was restored so far.
    """
    entries, _, unreadable = _readable_state(bv)
    summary = RevertSummary(unreadable_entries=len(unreadable))
    if not entries:
        return summary
    total = len(entries)
    with _Transaction(bv):
        for index, entry in enumerate(entries):
            if index % APPLY_CHECK_INTERVAL == 0:
                if is_cancelled is not None and is_cancelled():
                    raise Cancelled("cancelled")
                if progress is not None:
                    progress(f"Legacy Demangler: restoring names ({index:,}/{total:,})")
            if entry.renamed:
                sym = _find_renamed(bv, entry)
                if sym is None:
                    summary.changed_since += 1
                    continue
                bv.undefine_user_symbol(sym)
                summary.restored += 1
            if entry.comment is not None and _safe(lambda: bv.get_comment_at(entry.address)) == entry.comment:
                bv.set_comment_at(entry.address, "")
                summary.comments += 1
            _revert_type(bv, entry, summary)
        # Malformed entries cannot be reverted: they stay recorded, never silently erased.
        _save_state(bv, [], {}, unreadable)
    return summary


def collect_report(
    bv: Any,
    options: Optional[Options] = None,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
) -> Tuple[str, str, int]:
    """``(markdown, plain text, count)``: every mangled symbol and what Demangle All Symbols would do.

    Besides the name, each row shows the type the command would apply and
    whether it would add the signature comment, so the preview is a dry run
    of the whole command.
    """
    options = options_for_view(bv, options)
    classified, plan, _, recorded, _, truncated = _plan(bv, options, progress, is_cancelled)
    rows = []
    seen = set()
    total = len(classified)
    for index, (sym, kind, suffix) in enumerate(classified):
        if index % APPLY_CHECK_INTERVAL == 0:
            if is_cancelled is not None and is_cancelled():
                raise Cancelled("cancelled")
            if progress is not None:
                progress(f"Legacy Demangler: preparing the preview ({index:,}/{total:,})")
        raw = sym.raw_name
        result = plan.results.get(raw)
        if result is None:
            continue
        address = _safe(lambda: int(sym.address))
        if (address, raw) in seen:
            continue
        seen.add((address, raw))
        current = _safe(lambda: sym.short_name, "") or ""
        type_text = ""
        comment = False
        if kind in (RAW, AUTOMATIC, PLUGIN) and address is not None:
            previous = recorded.get((address, raw))
            if options.apply_types:
                planned = _safe(lambda: _planned_type(bv, sym, result, previous, options.guess_prototypes))
                if planned is not None:
                    type_text = _type_text(planned[1])
            comment = _would_comment(bv, address, result, previous, options)
        rows.append(ReportRow(address, result, current, _status(kind, sym, result, suffix, options), type_text, comment))
    rows.sort(key=lambda row: (-1 if row.address is None else row.address, row.result.mangled))
    title = "Legacy Demangler: Mangled Symbols"
    examined = MAX_SYMBOLS if truncated else None
    return (
        render_markdown(title, rows, examined_limit=examined),
        render_text(title, rows, examined_limit=examined),
        len(rows),
    )


def describe_name(
    name: str,
    options: Optional[Options] = None,
    bv: Any = None,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
) -> Tuple[str, str, List[Demangled]]:
    """``(markdown, plain text, results)`` for one name typed by the user.

    With a view, the choice is the one :func:`demangle_symbols` would make:
    with the preferences recorded for that binary by its last run, or else
    with the votes of all of the binary's names.
    """
    options = options_for_view(bv, options) if bv is not None else (options or read_options())
    text = name.strip()
    found = candidates_for(text, options)
    decided: Dict[str, str] = {}
    if bv is not None:
        _, decided, _ = _decided(bv, options, progress, is_cancelled, False)
    chosen = choose(found, options.effective_preferences(decided))
    basis = "by default"
    if chosen is not None:
        found = [chosen] + [result for result in found if result is not chosen]
        family = family_of(chosen.scheme)
        if family == "borland" and options.borland_style != AUTO:
            basis = "by the Borland Name Style setting"
        elif family in decided:
            basis = "for this binary"
    return render_candidates(text, found, basis=basis), render_candidates(text, found, markdown=False, basis=basis), found


# ------------------------------------------------------------ automatic mode


class _Session:
    """Votes of the names seen so far in one open file."""

    __slots__ = ("names", "options", "options_time", "recorded", "tally")

    def __init__(self) -> None:
        self.tally = VoteTally()
        self.names: Set[str] = set()
        self.recorded: Optional[Dict[str, str]] = None
        self.options: Optional[Options] = None
        self.options_time = 0.0


def demangler_class(options: Optional[Options] = None) -> type:
    """A ``binaryninja.Demangler`` subclass serving the legacy schemes.

    Without ``options`` the settings are read while demangling (for the
    view being loaded, refreshed every :data:`OPTIONS_TTL` seconds), so
    changes apply to binaries opened afterwards.  Ambiguous names are
    resolved with the preferences recorded for the file, or else with the
    votes of the names seen so far in the same file (C++Builder runtime
    names such as ``___CPPdebugHook`` included: the demangler claims them
    only to note them and then declines them).  Delphi routines qualified
    by a class that an earlier name of the file proved to be one get a
    hidden ``Self``.
    """
    fixed = options
    lock = threading.Lock()
    sessions: "collections.OrderedDict[Any, _Session]" = collections.OrderedDict()
    global_options: List[Any] = [None, 0.0]
    cache: "collections.OrderedDict[Tuple[Any, ...], Tuple[Demangled, ...]]" = collections.OrderedDict()
    # The latest result too large for the cache: demangle() usually asks for the
    # name is_mangled_string() just parsed.  One entry, so memory stays bounded.
    latest_large: List[Any] = [None, ()]

    def lookup(name: str, schemes: Tuple[str, ...], strip: bool, extensions: bool) -> Tuple[Demangled, ...]:
        """The plausible demanglings of ``name``; small results are kept (LRU, bounded in count and size).

        Each name gets the small step budget of :func:`~.core.reader.automatic_steps`:
        this runs for every symbol while a binary loads.
        """
        # The underscore only changes CodeWarrior names that start with one:
        # one key (and one parse) for every other name.
        strip = bool(strip) and CODEWARRIOR in schemes and len(name) > 1 and name[0] == "_"
        # Keyed by a digest: names of up to 16K characters are never kept.
        key = (_digest(name), schemes, strip, extensions)
        with lock:
            cached = cache.get(key)
            if cached is not None:
                cache.move_to_end(key)
                return cached
            if latest_large[0] == key:
                return latest_large[1]
        found = candidates(
            name, schemes, strip_underscore=strip, extensions=extensions, max_steps=automatic_steps(len(name))
        )
        result = tuple(item for item in found if plausible_for_automatic(item))
        with lock:
            size = sum(len(item.full) + len(item.name) + len(item.parameters) + len(item.mangled) for item in result)
            if size <= MAX_CACHED_RESULT:
                cache[key] = result
                cache.move_to_end(key)
                while len(cache) > AUTOMATIC_CACHE_SIZE:
                    cache.popitem(last=False)
            else:
                latest_large[0], latest_large[1] = key, result
        return result

    def base_options(view: Any, session: Optional[_Session]) -> Options:
        if fixed is not None:
            return fixed
        now = time.monotonic()
        if session is not None:
            if session.options is None or now - session.options_time > OPTIONS_TTL:
                session.options = read_options(view)
                session.options_time = now
            return session.options
        if global_options[0] is None or now - global_options[1] > OPTIONS_TTL:
            global_options[0] = read_options()
            global_options[1] = now
        return global_options[0]

    def session_for(view: Any) -> Optional[_Session]:
        key = _safe(lambda: view.file.session_id) if view is not None else None
        if key is None:
            return None
        with lock:
            session = sessions.get(key)
            if session is None:
                session = sessions[key] = _Session()
                while len(sessions) > MAX_SESSIONS:
                    sessions.popitem(last=False)
            else:
                sessions.move_to_end(key)
        if session.recorded is None:
            entries_preferences = load_state(view)[1] if view is not None else {}
            session.recorded = dict(entries_preferences)
        return session

    def found_for(name: Any, options_: Options) -> Tuple[Demangled, ...]:
        if not isinstance(name, str) or not name or len(name) > MAX_SYMBOL_LENGTH:
            return ()
        if not options_.automatic or not options_.schemes:
            return ()
        return lookup(name, options_.schemes, options_.strip_underscore, options_.mw_extensions)

    def notes_runtime(options_: Options) -> bool:
        """True if C++Builder runtime names matter (Borland names are demangled automatically)."""
        return options_.automatic and (BORLAND in options_.schemes or DELPHI in options_.schemes)

    def resolve_name(name: Any, config: Any) -> Optional[Tuple[Demangled, Options, Any]]:
        view = _safe(lambda: config.view)
        platform = _safe(lambda: config.platform)
        if platform is None:
            platform = _safe(lambda: view.platform)
        session = session_for(view)
        options_ = base_options(view, session).for_platform(_platform_name(platform))
        if name in CPP_RUNTIME_NAMES:
            # Not mangled, but the strongest sign of C++Builder code: the
            # file's Borland names are written as C++ signatures from now on.
            if session is not None and notes_runtime(options_):
                with lock:
                    session.tally.add_name(name)
            return None
        found = found_for(name, options_)
        if not found:
            return None
        if session is None:
            result = choose(found, options_.static_preferences())
        else:
            with lock:
                if name not in session.names and len(session.names) < MAX_SESSION_NAMES:
                    session.names.add(name)
                    session.tally.add(found)
                voted = session.recorded or session.tally.preferences()
                result = choose(found, options_.effective_preferences(voted))
                if result is not None:
                    result = with_known_classes(result, session.tally.classes)
        if result is None:
            return None
        return result, options_, platform

    class LegacyDemangler(bn.Demangler):  # type: ignore[misc]
        """Legacy C++ demangling (Borland C++, Delphi, CodeWarrior)."""

        name = DEMANGLER_NAME

        def is_mangled_string(self, name: str) -> bool:
            # No platform is known here; demangle() decides about the underscore.
            try:
                options_ = base_options(None, None)
                if name in CPP_RUNTIME_NAMES:
                    # demangle() notes the name for the file and declines it.
                    # Claiming without demangling is part of the documented
                    # Demangler contract: True "does not require the demangler
                    # to succeed", and when demangle() returns None "the next
                    # most recently used demangler(s) will be tried instead".
                    return notes_runtime(options_)
                modes = {STRIP: (True,), KEEP: (False,)}.get(options_.leading_underscore, (False, True))
                return any(found_for(name, replace(options_, strip_underscore=strip)) for strip in modes)
            except Exception:
                return False

        def demangle(self, name: str, config: Any = None) -> Optional[Tuple[Any, Any]]:
            try:
                resolved = resolve_name(name, config)
                if resolved is None:
                    return None
                result, options_, platform = resolved
                components = automatic_name(result, options_.automatic_parameters)
                type_ = to_bn_type(result, platform, options_.guess_prototypes) if options_.apply_types else None
                return type_, bn.QualifiedName(components, result.separator)
            except Exception:
                return None

    LegacyDemangler.lookup = staticmethod(lookup)  # type: ignore[attr-defined]
    LegacyDemangler.lookup_cache = cache  # type: ignore[attr-defined]
    return LegacyDemangler

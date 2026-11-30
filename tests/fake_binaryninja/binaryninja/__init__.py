"""A small, inspectable stand-in for the Binary Ninja Python API (6.x).

Only the parts used by Legacy Demangler are modelled; signatures follow the
real API.  For example ``get_text_line_input`` returns ``bytes`` and
``Demangler.register`` inspects ``demangle``'s signature like the real one.
Everything records what happened so tests can assert on it.
"""

from __future__ import annotations

import contextlib
import copy
import enum
import inspect
import itertools
import json
import warnings
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple

from . import log
from .log import log_alert, log_debug, log_error, log_info, log_warn

FAKE = True

# --------------------------------------------------------------------- enums


class SymbolType(enum.IntEnum):
    FunctionSymbol = 0
    ImportAddressSymbol = 1
    ImportedFunctionSymbol = 2
    DataSymbol = 3
    ImportedDataSymbol = 4
    ExternalSymbol = 5
    LibraryFunctionSymbol = 6
    SymbolicFunctionSymbol = 7
    LocalLabelSymbol = 8


class SymbolBinding(enum.IntEnum):
    NoBinding = 0
    LocalBinding = 1
    GlobalBinding = 2
    WeakBinding = 3


class HighlightStandardColor(enum.IntEnum):
    NoHighlightColor = 0
    BlueHighlightColor = 1
    GreenHighlightColor = 2
    CyanHighlightColor = 3
    RedHighlightColor = 4
    MagentaHighlightColor = 5
    YellowHighlightColor = 6
    OrangeHighlightColor = 7
    WhiteHighlightColor = 8
    BlackHighlightColor = 9


class LogLevel(enum.IntEnum):
    DebugLog = 0
    InfoLog = 1
    WarningLog = 2
    ErrorLog = 3
    AlertLog = 4


class MessageBoxButtonSet(enum.IntEnum):
    OKButtonSet = 0
    YesNoButtonSet = 1
    YesNoCancelButtonSet = 2


class MessageBoxIcon(enum.IntEnum):
    InformationIcon = 0
    QuestionIcon = 1
    WarningIcon = 2
    ErrorIcon = 3


class MessageBoxButtonResult(enum.IntEnum):
    NoButton = 0
    YesButton = 1
    OKButton = 2
    CancelButton = 3


class SettingsScope(enum.IntFlag):
    SettingsInvalidScope = 0
    SettingsAutoScope = 1
    SettingsDefaultScope = 2
    SettingsUserScope = 4
    SettingsProjectScope = 8
    SettingsResourceScope = 16


# ------------------------------------------------------------------- UI state

_ui_enabled = True


def core_ui_enabled() -> bool:
    return _ui_enabled


def set_ui_enabled(value: bool) -> None:
    global _ui_enabled
    _ui_enabled = bool(value)


main_thread_calls: List[Callable[[], Any]] = []


def execute_on_main_thread(func: Callable[[], Any]) -> None:
    main_thread_calls.append(func)
    func()


def execute_on_main_thread_and_wait(func: Callable[[], Any]) -> None:
    func()


# ------------------------------------------------------------- PluginCommand


class PluginCommand:
    """Records registrations in ``PluginCommand.registered``."""

    registered: List[Dict[str, Any]] = []

    @classmethod
    def _record(
        cls,
        kind: str,
        name: str,
        description: str,
        action: Callable[..., Any],
        is_valid: Optional[Callable[..., bool]],
    ) -> None:
        if not isinstance(name, str) or not name:
            raise TypeError("name must be a non-empty str")
        if not isinstance(description, str):
            raise TypeError("description must be a str")
        if not callable(action):
            raise TypeError("action must be callable")
        if is_valid is not None and not callable(is_valid):
            raise TypeError("is_valid must be callable or None")
        cls.registered.append(
            {"kind": kind, "name": name, "description": description, "action": action, "is_valid": is_valid}
        )

    @classmethod
    def register(cls, name: str, description: str, action: Callable[..., Any], is_valid: Any = None) -> None:
        cls._record("global", name, description, action, is_valid)

    @classmethod
    def register_for_address(cls, name: str, description: str, action: Callable[..., Any], is_valid: Any = None) -> None:
        cls._record("address", name, description, action, is_valid)

    @classmethod
    def register_for_range(cls, name: str, description: str, action: Callable[..., Any], is_valid: Any = None) -> None:
        cls._record("range", name, description, action, is_valid)

    @classmethod
    def register_for_function(cls, name: str, description: str, action: Callable[..., Any], is_valid: Any = None) -> None:
        cls._record("function", name, description, action, is_valid)

    @classmethod
    def names(cls) -> List[str]:
        return [entry["name"] for entry in cls.registered]

    @classmethod
    def find(cls, name: str) -> Dict[str, Any]:
        for entry in cls.registered:
            if entry["name"] == name:
                return entry
        raise KeyError(name)

    @classmethod
    def reset(cls) -> None:
        cls.registered.clear()


# ------------------------------------------------------------------ Settings


class Settings:
    """Dict-backed settings shared by every instance (like the default schema)."""

    groups: Dict[str, str] = {}
    schema: Dict[str, Dict[str, Any]] = {}
    values: Dict[str, Any] = {}
    resource_values: Dict[Tuple[Any, str], Any] = {}
    reads: List[Tuple[str, bool]] = []
    _types = {"array", "boolean", "number", "string", "object"}

    def __init__(self, instance_id: str = "default", handle: Any = None) -> None:
        self.instance_id = instance_id

    def register_group(self, group: str, title: str) -> bool:
        if not isinstance(group, str) or not group or not isinstance(title, str):
            return False
        Settings.groups[group] = title
        return True

    def register_setting(self, key: str, properties: str) -> bool:
        if not isinstance(key, str) or "." not in key or key in Settings.schema:
            return False
        if key.split(".", 1)[0] not in Settings.groups:
            return False
        try:
            parsed = json.loads(properties)
        except (TypeError, ValueError):
            return False
        if not isinstance(parsed, dict):
            return False
        if not all(isinstance(parsed.get(field), str) for field in ("title", "type", "description")):
            return False
        if parsed["type"] not in self._types:
            return False
        if "enum" in parsed:
            if parsed["type"] != "string" or not isinstance(parsed["enum"], list):
                return False
            if "default" in parsed and parsed["default"] not in parsed["enum"]:
                return False
            descriptions = parsed.get("enumDescriptions")
            if descriptions is not None and len(descriptions) != len(parsed["enum"]):
                return False
        default = parsed.get("default")
        expected = {"boolean": bool, "string": str, "number": (int, float), "array": list, "object": dict}
        if default is not None and not isinstance(default, expected[parsed["type"]]):
            return False
        Settings.schema[key] = parsed
        return True

    def contains(self, key: str) -> bool:
        return key in Settings.schema

    @staticmethod
    def _resource_key(resource: Any) -> Any:
        session = getattr(getattr(resource, "file", None), "session_id", None)
        return session if session is not None else id(resource)

    def _allowed(self, key: str, scope_name: str) -> bool:
        return scope_name not in Settings.schema.get(key, {}).get("ignore", [])

    def _get(self, key: str, fallback: Any, resource: Any = None) -> Any:
        Settings.reads.append((key, resource is not None))
        if resource is not None and self._allowed(key, "SettingsResourceScope"):
            scoped = Settings.resource_values.get((self._resource_key(resource), key))
            if scoped is not None:
                return scoped
        if key in Settings.values:
            return Settings.values[key]
        if key in Settings.schema:
            return Settings.schema[key].get("default", fallback)
        return fallback

    def get_bool(self, key: str, resource: Any = None) -> bool:
        return bool(self._get(key, False, resource))

    def get_string(self, key: str, resource: Any = None) -> str:
        return str(self._get(key, "", resource))

    def get_integer(self, key: str, resource: Any = None) -> int:
        return int(self._get(key, 0, resource))

    def get_string_list(self, key: str, resource: Any = None) -> List[str]:
        return list(self._get(key, [], resource))

    def _set(self, key: str, value: Any, resource: Any) -> bool:
        if resource is not None:
            if not self._allowed(key, "SettingsResourceScope"):
                return False
            Settings.resource_values[(self._resource_key(resource), key)] = value
        else:
            Settings.values[key] = value
        return True

    def set_bool(self, key: str, value: bool, resource: Any = None, scope: Any = SettingsScope.SettingsAutoScope) -> bool:
        if key not in Settings.schema:
            return False
        return self._set(key, bool(value), resource)

    def set_string(self, key: str, value: str, resource: Any = None, scope: Any = SettingsScope.SettingsAutoScope) -> bool:
        if key not in Settings.schema:
            return False
        schema = Settings.schema[key]
        if "enum" in schema and value not in schema["enum"]:
            return False
        return self._set(key, str(value), resource)

    @classmethod
    def reset(cls) -> None:
        cls.groups.clear()
        cls.schema.clear()
        cls.values.clear()
        cls.resource_values.clear()
        cls.reads.clear()


# ----------------------------------------------------------- background tasks


class BackgroundTask:
    def __init__(self, initial_progress_text: str = "", can_cancel: bool = False, handle: Any = None) -> None:
        self._progress_text = initial_progress_text
        self.progress_history = [initial_progress_text]
        self.can_cancel = can_cancel
        self._cancelled = False
        self.finished = False

    @property
    def progress(self) -> str:
        return self._progress_text

    @progress.setter
    def progress(self, value: str) -> None:
        self._progress_text = str(value)
        self.progress_history.append(self._progress_text)

    @property
    def cancelled(self) -> bool:
        limit = BackgroundTaskThread.cancel_after_polls
        if limit is not None:
            BackgroundTaskThread.polls += 1
            if BackgroundTaskThread.polls > limit:
                self._cancelled = True
        return self._cancelled

    @cancelled.setter
    def cancelled(self, value: bool) -> None:
        if value:
            self._cancelled = True

    def cancel(self) -> None:
        self._cancelled = True

    def finish(self) -> None:
        self.finished = True


class BackgroundTaskThread(BackgroundTask):
    """``start()`` runs ``run()`` synchronously so tests stay deterministic."""

    started: List["BackgroundTaskThread"] = []
    cancel_after_polls: Optional[int] = None
    """Test hook: report cancellation after this many polls of ``cancelled``."""
    polls = 0

    def __init__(self, initial_progress_text: str = "", can_cancel: bool = False) -> None:
        BackgroundTask.__init__(self, initial_progress_text, can_cancel)

    def run(self) -> None:
        pass

    def start(self) -> None:
        BackgroundTaskThread.started.append(self)
        try:
            self.run()
        finally:
            self.finish()

    def join(self, timeout: Optional[float] = None) -> None:
        pass


# --------------------------------------------------------------- interaction

_answers: Dict[str, List[Any]] = {}
interaction_calls: List[Tuple[str, Tuple[Any, ...]]] = []
reports: List[Dict[str, Any]] = []
message_boxes: List[Dict[str, Any]] = []


def queue_answers(function_name: str, *values: Any) -> None:
    """Script the next return values of an interaction function."""
    _answers.setdefault(function_name, []).extend(values)


def _answer(function_name: str, default: Any = None) -> Any:
    queue = _answers.get(function_name)
    if queue:
        return queue.pop(0)
    return default


def get_text_line_input(prompt: str, title: str) -> Optional[bytes]:
    interaction_calls.append(("get_text_line_input", (prompt, title)))
    value = _answer("get_text_line_input")
    if isinstance(value, str):
        return value.encode("utf-8")  # the real API returns bytes
    return value


def get_choice_input(prompt: str, title: str, choices: Sequence[str]) -> Optional[int]:
    for choice in choices:
        str(choice).encode("charmap")  # the real API encodes choices like this
    interaction_calls.append(("get_choice_input", (prompt, title, list(choices))))
    return _answer("get_choice_input")


def show_message_box(
    title: str,
    text: str,
    buttons: MessageBoxButtonSet = MessageBoxButtonSet.OKButtonSet,
    icon: MessageBoxIcon = MessageBoxIcon.InformationIcon,
) -> MessageBoxButtonResult:
    message_boxes.append({"title": title, "text": text, "buttons": buttons, "icon": icon})
    default = MessageBoxButtonResult.OKButton if buttons == MessageBoxButtonSet.OKButtonSet else MessageBoxButtonResult.NoButton
    return _answer("show_message_box", default)


def show_markdown_report(title: str, contents: str, plaintext: str = "") -> None:
    reports.append({"kind": "markdown", "title": title, "contents": contents, "plaintext": plaintext})


def show_plain_text_report(title: str, contents: str) -> None:
    reports.append({"kind": "text", "title": title, "contents": contents, "plaintext": contents})


# ------------------------------------------------------- names and symbols


class QualifiedName:
    """Mirror of ``binaryninja.types.QualifiedName(name=None, join="::")``."""

    def __init__(self, name: Any = None, join: str = "::") -> None:
        self._name: List[str] = []
        if isinstance(name, str):
            self._name = [name]
        elif isinstance(name, bytes):
            self._name = [name.decode("utf-8")]
        elif isinstance(name, QualifiedName):
            self._name = list(name._name)
        elif isinstance(name, (list, tuple)):
            self._name = [part.decode("utf-8") if isinstance(part, bytes) else str(part) for part in name]
        self._join = join

    @property
    def name(self) -> List[str]:
        return self._name

    @property
    def join(self) -> str:
        return self._join

    def __str__(self) -> str:
        return self._join.join(self._name)

    def __repr__(self) -> str:
        return repr(str(self))

    def __len__(self) -> int:
        return len(self._name)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            return str(self) == other
        if isinstance(other, list):
            return self._name == other
        if isinstance(other, QualifiedName):
            return self._name == other._name and self._join == other._join
        return NotImplemented

    def __hash__(self) -> int:
        return hash((tuple(self._name), self._join))


class NameSpace:
    def __init__(self, name: Any = None) -> None:
        self.name = name

    def __eq__(self, other: object) -> bool:
        return isinstance(other, NameSpace) and self.name == other.name

    def __hash__(self) -> int:
        return hash(str(self.name))


class CoreSymbol:
    """A symbol; ``auto`` is set when it is defined in a view."""

    def __init__(
        self,
        sym_type: Any,
        addr: int,
        short_name: str,
        full_name: Optional[str] = None,
        raw_name: Optional[str] = None,
        binding: Any = None,
        namespace: Any = None,
        ordinal: int = 0,
    ) -> None:
        if isinstance(sym_type, str):
            sym_type = SymbolType[sym_type]
        if not isinstance(sym_type, SymbolType):
            sym_type = SymbolType(sym_type)
        if full_name is None:
            full_name = short_name
        if raw_name is None:
            raw_name = full_name
        for value in (short_name, full_name, raw_name):
            if not isinstance(value, str):
                raise TypeError("symbol names must be str")
        self._type = sym_type
        self._address = int(addr)
        self._short_name = short_name
        self._full_name = full_name
        self._raw_name = raw_name
        self._binding = SymbolBinding.NoBinding if binding is None else SymbolBinding(binding)
        self._namespace = namespace
        self._ordinal = int(ordinal)
        self._auto = True

    def __repr__(self) -> str:
        return f'<{self._type.name}: "{self._full_name}" @ {self._address:#x}>'

    @property
    def type(self) -> SymbolType:
        return self._type

    @property
    def address(self) -> int:
        return self._address

    @property
    def name(self) -> str:
        return self._raw_name

    @property
    def raw_name(self) -> str:
        return self._raw_name

    @property
    def short_name(self) -> str:
        return self._short_name

    @property
    def full_name(self) -> str:
        return self._full_name

    @property
    def binding(self) -> SymbolBinding:
        return self._binding

    @property
    def namespace(self) -> Any:
        return self._namespace

    @property
    def ordinal(self) -> int:
        return self._ordinal

    @property
    def auto(self) -> bool:
        return self._auto


class Symbol(CoreSymbol):
    """Mirror of ``binaryninja.types.Symbol``."""



# --------------------------------------------------------------------- types


class TypeClass(enum.IntEnum):
    VoidTypeClass = 0
    BoolTypeClass = 1
    IntegerTypeClass = 2
    FloatTypeClass = 3
    StructureTypeClass = 4
    EnumerationTypeClass = 5
    PointerTypeClass = 6
    ArrayTypeClass = 7
    FunctionTypeClass = 8
    VarArgsTypeClass = 9
    ValueTypeClass = 10
    NamedTypeReferenceClass = 11
    WideCharTypeClass = 12


class ReferenceType(enum.IntEnum):
    PointerReferenceType = 0
    ReferenceReferenceType = 1
    RValueReferenceType = 2
    NoReference = 3


class NamedTypeReferenceClass(enum.IntEnum):
    UnknownNamedTypeClass = 0
    TypedefNamedTypeClass = 1
    ClassNamedTypeClass = 2
    StructNamedTypeClass = 3
    UnionNamedTypeClass = 4
    EnumNamedTypeClass = 5


class FunctionParameter:
    def __init__(self, type: Any, name: str = "", location: Any = None, source: Any = None) -> None:
        if not isinstance(type, Type):
            raise TypeError("FunctionParameter needs a Type")
        self.type = type
        self.name = name

    def __repr__(self) -> str:
        return f"{self.type} {self.name}".strip()


class CallingConvention:
    def __init__(self, name: str) -> None:
        self.name = name
        self.confidence = 255

    def __repr__(self) -> str:
        return f"<calling convention: {self.name}>"

    def __str__(self) -> str:
        return self.name


class Type:
    """Immutable, printable stand-in for ``binaryninja.types.Type``."""

    def __init__(self, type_class: TypeClass, width: int = 0, **attrs: Any) -> None:
        self.type_class = type_class
        self.width = width
        self.confidence = attrs.pop("confidence", 255)
        self.const = attrs.pop("const", False)
        self.attrs = attrs

    # -- constructors (same signatures as the real API) ----------------------------------

    @staticmethod
    def void() -> "Type":
        return Type(TypeClass.VoidTypeClass)

    @staticmethod
    def bool() -> "Type":
        return Type(TypeClass.BoolTypeClass, 1)

    @staticmethod
    def char(alternate_name: str = "") -> "Type":
        return Type(TypeClass.IntegerTypeClass, 1, signed=True, name="char")

    @staticmethod
    def int(width: int, sign: Any = True, alternate_name: str = "") -> "Type":
        if width not in (1, 2, 4, 8, 16):
            raise ValueError("bad integer width")
        return Type(TypeClass.IntegerTypeClass, width, signed=bool(sign), name=alternate_name)

    @staticmethod
    def float(width: int, alternate_name: str = "") -> "Type":
        if width not in (2, 4, 8, 10, 16):
            raise ValueError("bad float width")
        return Type(TypeClass.FloatTypeClass, width)

    @staticmethod
    def wide_char(width: int, alternate_name: str = "") -> "Type":
        return Type(TypeClass.WideCharTypeClass, width)

    @staticmethod
    def pointer(arch: Any, type: "Type", const: Any = False, volatile: Any = False,
                ref_type: ReferenceType = ReferenceType.PointerReferenceType, width: Any = None) -> "Type":
        if arch is None and width is None:
            raise ValueError("Must specify either an architecture or a width to create a pointer")
        if not isinstance(type, Type):
            raise TypeError("pointer target must be a Type")
        size = width if width is not None else arch.address_size
        return Type(TypeClass.PointerTypeClass, size, target=type, const=bool(const), ref_type=ReferenceType(ref_type))

    @staticmethod
    def array(type: "Type", count: int) -> "Type":
        if not isinstance(type, Type):
            raise TypeError("array element must be a Type")
        return Type(TypeClass.ArrayTypeClass, type.width * count, element=type, count=count)

    @staticmethod
    def function(ret: Any = None, params: Any = None, calling_convention: Any = None,
                 variable_arguments: Any = False, stack_adjust: Any = None) -> "Type":
        ret = Type.void() if ret is None else ret
        if not isinstance(ret, Type):
            raise TypeError("return type must be a Type")
        parameters = []
        for param in params or []:
            if isinstance(param, Type):
                param = FunctionParameter(param)
            if not isinstance(param, FunctionParameter):
                raise TypeError("parameters must be Types or FunctionParameters")
            parameters.append(param)
        if calling_convention is not None and not isinstance(calling_convention, CallingConvention):
            raise TypeError("calling_convention must be a CallingConvention")
        return Type(TypeClass.FunctionTypeClass, 0, ret=ret, params=parameters,
                    calling_convention=calling_convention, variadic=bool(variable_arguments))

    @staticmethod
    def named_type_reference(type_class: NamedTypeReferenceClass, name: Any, type_id: Any = None,
                             alignment: int = 1, width: int = 0, const: Any = False, volatile: Any = False) -> "Type":
        qualified = name if isinstance(name, QualifiedName) else QualifiedName(name)
        if not len(qualified):
            raise ValueError("empty type name")
        return Type(TypeClass.NamedTypeReferenceClass, width, ntr_class=NamedTypeReferenceClass(type_class),
                    name=qualified, const=bool(const))

    # -- helpers -------------------------------------------------------------------------

    def _copy(self, **changes: Any) -> "Type":
        attrs = dict(self.attrs)
        out = Type(self.type_class, self.width, confidence=self.confidence, const=self.const, **attrs)
        for key, value in changes.items():
            setattr(out, key, value)
        return out

    def with_confidence(self, confidence: int) -> "Type":
        return self._copy(confidence=confidence)

    def mutable_copy(self) -> "Type":
        return self._copy()

    def immutable_copy(self) -> "Type":
        return self._copy()

    @property
    def target(self) -> Any:
        return self.attrs.get("target")

    @property
    def return_value(self) -> Any:
        return self.attrs.get("ret")

    @property
    def parameters(self) -> List[FunctionParameter]:
        return list(self.attrs.get("params", []))

    @property
    def calling_convention(self) -> Any:
        return self.attrs.get("calling_convention")

    @property
    def has_variable_arguments(self) -> bool:
        return bool(self.attrs.get("variadic"))

    @property
    def count(self) -> int:
        return int(self.attrs.get("count", 0))

    @property
    def element_type(self) -> Any:
        return self.attrs.get("element")

    @property
    def name(self) -> Any:
        return self.attrs.get("name")

    def __str__(self) -> str:
        tc = self.type_class
        const = "const " if self.const else ""
        if tc == TypeClass.VoidTypeClass:
            return "void"
        if tc == TypeClass.BoolTypeClass:
            return const + "bool"
        if tc == TypeClass.IntegerTypeClass:
            if self.attrs.get("name"):
                return const + self.attrs["name"]
            return f"{const}{'' if self.attrs.get('signed') else 'u'}int{self.width * 8}_t"
        if tc == TypeClass.FloatTypeClass:
            return const + {4: "float", 8: "double"}.get(self.width, f"float{self.width * 8}")
        if tc == TypeClass.WideCharTypeClass:
            return f"wchar{self.width * 8}"
        if tc == TypeClass.PointerTypeClass:
            token = {ReferenceType.ReferenceReferenceType: "&", ReferenceType.RValueReferenceType: "&&"}.get(
                self.attrs["ref_type"], "*")
            return f"{self.attrs['target']}{token}{' const' if self.const else ''}"
        if tc == TypeClass.ArrayTypeClass:
            return f"{self.attrs['element']}[{self.attrs['count']}]"
        if tc == TypeClass.NamedTypeReferenceClass:
            return f"{const}class {self.attrs['name']}"
        if tc == TypeClass.FunctionTypeClass:
            params = [repr(param) for param in self.attrs["params"]]
            if self.attrs["variadic"]:
                params.append("...")
            cc = self.attrs["calling_convention"]
            prefix = f"__convention(\"{cc.name}\") " if cc is not None else ""
            return f"{self.attrs['ret']} {prefix}({', '.join(params)})"
        return "<type>"

    def __repr__(self) -> str:
        return f"<type: {self}>"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Type) and str(self) == str(other) and self.confidence == other.confidence

    def __hash__(self) -> int:
        return hash(str(self))


class Architecture:
    def __init__(self, name: str, address_size: int, conventions: Sequence[str] = ()) -> None:
        self.name = name
        self.address_size = address_size
        self.calling_conventions: Dict[str, CallingConvention] = {cc: CallingConvention(cc) for cc in conventions}

    def __repr__(self) -> str:
        return f"<arch: {self.name}>"


class Platform:
    def __init__(self, name: str, arch: Architecture) -> None:
        self.name = name
        self.arch = arch
        conventions = arch.calling_conventions
        self.cdecl_calling_convention = conventions.get("cdecl")
        self.stdcall_calling_convention = conventions.get("stdcall")
        self.fastcall_calling_convention = conventions.get("fastcall")
        self.default_calling_convention = self.cdecl_calling_convention
        self.calling_conventions = list(conventions.values())

    def __repr__(self) -> str:
        return f"<platform: {self.name}>"


X86_CONVENTIONS = ("cdecl", "stdcall", "fastcall", "thiscall", "regparm")


def make_platform(name: str = "windows-x86", arch: str = "x86", address_size: int = 4,
                  conventions: Sequence[str] = X86_CONVENTIONS) -> Platform:
    """A platform such as ``windows-x86`` or ``linux-ppc32`` with the given calling conventions."""
    return Platform(name, Architecture(arch, address_size, conventions))


# ----------------------------------------------------------------- demangler


class DemangleResult(NamedTuple):
    type: Any
    name: QualifiedName


class DemanglerConfig:
    def __init__(self, arch_or_platform: Any = None, view: Any = None, simplify: bool = False) -> None:
        self.platform = arch_or_platform
        self.view = view
        self.simplify_templates = simplify


class Demangler:
    """Mirror of ``binaryninja.demangle.Demangler`` (registration and dispatch only)."""

    name: Optional[str] = None
    _registered_demanglers: List["Demangler"] = []

    def __init__(self, handle: Any = None) -> None:
        self._uses_legacy_demangle_signature = False
        self.handle = handle

    @classmethod
    def register(cls) -> bool:
        demangler = cls()
        assert demangler.__class__.name is not None
        assert demangler.handle is None
        parameter_count = len(inspect.signature(demangler.demangle).parameters)
        demangler._uses_legacy_demangle_signature = parameter_count == 3
        if demangler._uses_legacy_demangle_signature:
            warnings.warn("Custom Demangler.demangle(arch, name, view) is deprecated", DeprecationWarning, stacklevel=2)
        demangler.handle = object()
        cls._registered_demanglers.append(demangler)
        return True

    def is_mangled_string(self, name: str) -> bool:
        raise NotImplementedError()

    def demangle(self, name: str, config: DemanglerConfig) -> Optional[DemangleResult]:
        raise NotImplementedError()


def demangle_any(mangled_name: str, config: Optional[DemanglerConfig] = None) -> Optional[DemangleResult]:
    """Dispatch like the core: newest registered demangler first."""
    config = config or DemanglerConfig()
    for demangler in reversed(Demangler._registered_demanglers):
        if not demangler.is_mangled_string(mangled_name):
            continue
        if demangler._uses_legacy_demangle_signature:
            result = demangler.demangle(config.platform, mangled_name, config.view)  # type: ignore[call-arg]
        else:
            result = demangler.demangle(mangled_name, config)
        if result is None:
            continue
        type_, name = result
        if not isinstance(name, QualifiedName):
            name = QualifiedName(name)
        return DemangleResult(type_, name)
    return None


# ------------------------------------------------------------- binary views


class FakeSegment:
    def __init__(self, start: int, length: int, data_offset: int = 0, readable: bool = True, writable: bool = False, executable: bool = False) -> None:
        self.start = start
        self.length = length
        self.end = start + length
        self.data_offset = data_offset
        self.readable = readable
        self.writable = writable
        self.executable = executable

    def __contains__(self, addr: int) -> bool:
        return self.start <= addr < self.end


class FakeSection:
    def __init__(self, name: str, start: int, length: int) -> None:
        self.name = name
        self.start = start
        self.length = length
        self.end = start + length


class FakeFunction:
    def __init__(self, view: "FakeBinaryView", start: int) -> None:
        self.view = view
        self.start = start
        self._type = Type.function(Type.int(4), [])
        self._user_type = False
        self.type_calls: List[Tuple[str, Any]] = []

    @property
    def type(self) -> Type:
        return self._type

    @property
    def has_user_type(self) -> bool:
        return self._user_type

    def set_user_type(self, value: Any) -> None:
        if not isinstance(value, Type) or value.type_class != TypeClass.FunctionTypeClass:
            raise TypeError("set_user_type needs a function Type")
        self.view._remember("types")
        self._type = value.immutable_copy()
        self._user_type = True
        self.type_calls.append(("user", value))

    def set_auto_type(self, value: Any) -> None:
        self._type = value.immutable_copy()
        self.type_calls.append(("auto", value))

    @property
    def platform(self) -> Any:
        return self.view.platform

    @property
    def name(self) -> str:
        symbol = self.view.get_symbol_at(self.start)
        return symbol.short_name if symbol is not None else f"sub_{self.start:x}"

    @property
    def symbol(self) -> Optional[CoreSymbol]:
        return self.view.get_symbol_at(self.start)


class FakeDataVariable:
    def __init__(self, address: int, type: Type, auto_discovered: bool) -> None:
        self.address = address
        self.type = type
        self.auto_discovered = auto_discovered

    def __repr__(self) -> str:
        return f"<var {self.address:#x}: {self.type}>"


class FakeFileMetadata:
    _sessions = itertools.count(1)

    def __init__(self, filename: str = "sample.bin") -> None:
        self.filename = filename
        self.session_id = next(FakeFileMetadata._sessions)


class FakeBinaryView:
    """Bytearray-backed view with symbols, comments, metadata and an undo journal."""

    def __init__(self, data: bytes = b"", *, start: int = 0, filename: str = "sample.bin") -> None:
        self.file = FakeFileMetadata(filename)
        self._data = bytearray(data)
        self._start = start
        self.segments = [FakeSegment(start, len(data), 0, executable=True)] if data else []
        self.sections: Dict[str, FakeSection] = {}
        self._functions: Dict[int, FakeFunction] = {}
        self._auto_symbols: List[CoreSymbol] = []
        self._user_symbols: List[CoreSymbol] = []
        self._comments: Dict[int, str] = {}
        self.metadata_store: Dict[str, Any] = {}
        self.undo_stack: List[Dict[str, Any]] = []
        self.events: List[Tuple[str, Any]] = []
        self._journal: Optional[Dict[str, Any]] = None
        self.symbol_calls: List[Tuple[str, CoreSymbol]] = []
        self.bulk_depth = 0
        self.platform: Any = None
        self._data_vars: Dict[int, FakeDataVariable] = {}
        self._code_refs: Dict[int, List[int]] = {}
        self._data_refs: Dict[int, List[int]] = {}
        self.view_reports: List[Dict[str, Any]] = []

    # -- bytes ------------------------------------------------------------------------

    @property
    def start(self) -> int:
        return self._start

    @property
    def end(self) -> int:
        return self._start + len(self._data)

    def read(self, addr: int, length: int) -> bytes:
        offset = addr - self._start
        if offset < 0 or length < 0:
            return b""
        return bytes(self._data[offset : offset + length])

    def write(self, addr: int, data: bytes) -> int:
        offset = addr - self._start
        if offset < 0 or offset >= len(self._data):
            return 0
        count = min(len(data), len(self._data) - offset)
        self._data[offset : offset + count] = data[:count]
        return count

    def add_section(self, name: str, start: int, length: int) -> None:
        self.sections[name] = FakeSection(name, start, length)

    # -- functions --------------------------------------------------------------------

    def add_function(self, start: int) -> FakeFunction:
        function = self._functions.setdefault(start, FakeFunction(self, start))
        return function

    @property
    def functions(self) -> List[FakeFunction]:
        return [self._functions[key] for key in sorted(self._functions)]

    def get_function_at(self, addr: int, plat: Any = None) -> Optional[FakeFunction]:
        return self._functions.get(addr)

    # -- data variables and references ---------------------------------------------------

    def get_data_var_at(self, addr: int) -> Optional[FakeDataVariable]:
        return self._data_vars.get(addr)

    def define_data_var(self, addr: int, var_type: Type, name: Any = None) -> None:
        self._data_vars[addr] = FakeDataVariable(addr, var_type, True)

    def define_user_data_var(self, addr: int, var_type: Any, name: Any = None) -> FakeDataVariable:
        if not isinstance(var_type, Type):
            raise TypeError("define_user_data_var needs a Type")
        self._remember("types")
        var = self._data_vars[addr] = FakeDataVariable(addr, var_type, False)
        return var

    def undefine_user_data_var(self, addr: int) -> None:
        self._remember("types")
        var = self._data_vars.get(addr)
        if var is not None and not var.auto_discovered:
            del self._data_vars[addr]

    def add_code_ref(self, source: int, target: int) -> None:
        self._code_refs.setdefault(source, []).append(target)

    def add_data_ref(self, source: int, target: int) -> None:
        self._data_refs.setdefault(source, []).append(target)

    def get_code_refs_from(self, addr: int, func: Any = None, arch: Any = None, length: Any = None) -> List[int]:
        return list(self._code_refs.get(addr, []))

    def get_data_refs_from(self, addr: int, length: Any = None) -> List[int]:
        return list(self._data_refs.get(addr, []))

    def show_markdown_report(self, title: str, contents: str, plaintext: str = "") -> None:
        entry = {"kind": "markdown", "title": title, "contents": contents, "plaintext": plaintext, "view": self}
        self.view_reports.append(entry)
        reports.append(entry)

    # -- symbols ----------------------------------------------------------------------

    def _visible(self) -> List[CoreSymbol]:
        hidden = {(sym.address, sym.type) for sym in self._user_symbols}
        out = list(self._user_symbols)
        out.extend(sym for sym in self._auto_symbols if (sym.address, sym.type) not in hidden)
        out.sort(key=lambda sym: (sym.address, int(sym.type), sym.auto, sym.raw_name))
        return out

    def get_symbols(self, start: Optional[int] = None, length: Optional[int] = None, namespace: Any = None) -> List[CoreSymbol]:
        symbols = self._visible()
        if start is None:
            return symbols
        if length is None:
            length = 1
        return [sym for sym in symbols if start <= sym.address < start + length]

    @property
    def symbols(self) -> Dict[str, List[CoreSymbol]]:
        out: Dict[str, List[CoreSymbol]] = {}
        for sym in self._visible():
            out.setdefault(sym.raw_name, []).append(sym)
        return out

    def get_symbol_at(self, addr: int, namespace: Any = None) -> Optional[CoreSymbol]:
        matches = [sym for sym in self._visible() if sym.address == addr]
        if not matches:
            return None
        matches.sort(key=lambda sym: (sym.auto, int(sym.type)))
        return matches[0]

    def get_symbols_by_name(self, name: str, namespace: Any = None, ordered_filter: Any = None) -> List[CoreSymbol]:
        return [sym for sym in self._visible() if name in (sym.short_name, sym.full_name, sym.raw_name)]

    def define_auto_symbol(self, sym: CoreSymbol) -> None:
        self._remember("symbols")
        clone = copy.copy(sym)
        clone._auto = True
        self._auto_symbols = [old for old in self._auto_symbols if (old.address, old.type, old.raw_name) != (clone.address, clone.type, clone.raw_name)]
        self._auto_symbols.append(clone)

    def define_user_symbol(self, sym: CoreSymbol) -> None:
        if not isinstance(sym, CoreSymbol):
            raise TypeError("define_user_symbol takes a Symbol")
        self._remember("symbols")
        clone = copy.copy(sym)
        clone._auto = False
        self._user_symbols = [old for old in self._user_symbols if (old.address, old.type) != (clone.address, clone.type)]
        self._user_symbols.append(clone)
        self.symbol_calls.append(("define_user_symbol", clone))

    def undefine_user_symbol(self, sym: CoreSymbol) -> None:
        self._remember("symbols")
        before = len(self._user_symbols)
        self._user_symbols = [
            old for old in self._user_symbols if (old.address, old.type, old.raw_name) != (sym.address, sym.type, sym.raw_name)
        ]
        if len(self._user_symbols) != before:
            self.symbol_calls.append(("undefine_user_symbol", sym))

    @contextlib.contextmanager
    def _bulk(self) -> Iterator[None]:
        self.events.append(("bulk_begin", None))
        self.bulk_depth += 1
        try:
            yield
        finally:
            self.bulk_depth -= 1
            self.events.append(("bulk_end", None))

    def bulk_modify_symbols(self) -> Any:
        return self._bulk()

    # -- comments and metadata ------------------------------------------------------

    def get_comment_at(self, addr: int) -> str:
        return self._comments.get(addr, "")

    def set_comment_at(self, addr: int, comment: str) -> None:
        self._remember("comments")
        if comment:
            self._comments[addr] = comment
        else:
            self._comments.pop(addr, None)

    def store_metadata(self, key: str, md: Any, flags: Any = None, isAuto: Any = None) -> None:
        if not isinstance(key, str):
            raise TypeError("key must be a str")
        if not isinstance(md, (str, int, float, bool, bytes, list, dict)):
            raise TypeError(f"cannot store {type(md).__name__} as metadata")
        self._remember("metadata")
        self.metadata_store[key] = md

    def query_metadata(self, key: str) -> Any:
        if key not in self.metadata_store:
            raise KeyError(key)
        return self.metadata_store[key]

    def remove_metadata(self, key: str) -> None:
        self._remember("metadata")
        self.metadata_store.pop(key, None)

    # -- undo -------------------------------------------------------------------------

    def _snapshot(self) -> Dict[str, Any]:
        return {
            "symbols": (list(self._auto_symbols), list(self._user_symbols)),
            "comments": dict(self._comments),
            "metadata": dict(self.metadata_store),
            "data_vars": dict(self._data_vars),
            "functions": {addr: (func._type, func._user_type) for addr, func in self._functions.items()},
        }

    def _restore(self, snapshot: Dict[str, Any]) -> None:
        self._auto_symbols, self._user_symbols = (list(part) for part in snapshot["symbols"])
        self._comments = dict(snapshot["comments"])
        self.metadata_store = dict(snapshot["metadata"])
        self._data_vars = dict(snapshot["data_vars"])
        for addr, (type_, user) in snapshot["functions"].items():
            if addr in self._functions:
                self._functions[addr]._type = type_
                self._functions[addr]._user_type = user

    def _remember(self, what: str) -> None:
        if self._journal is not None:
            self._journal["touched"].add(what)

    @contextlib.contextmanager
    def undoable_transaction(self) -> Iterator[None]:
        if self._journal is not None:
            raise RuntimeError("the fake does not support nested undo transactions")
        self._journal = {"before": self._snapshot(), "touched": set()}
        self.events.append(("transaction_begin", None))
        try:
            yield
        except BaseException:
            self._restore(self._journal["before"])
            self.events.append(("transaction_revert", None))
            self._journal = None
            raise
        if self._journal["touched"]:
            self.undo_stack.append(self._journal["before"])
        self.events.append(("transaction_commit", None))
        self._journal = None

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        self._restore(self.undo_stack.pop())
        return True


BinaryView = FakeBinaryView


def reset() -> None:
    """Forget every registration, answer, report and log message."""
    PluginCommand.reset()
    Settings.reset()
    Demangler._registered_demanglers.clear()
    BackgroundTaskThread.started.clear()
    BackgroundTaskThread.cancel_after_polls = None
    BackgroundTaskThread.polls = 0
    _answers.clear()
    interaction_calls.clear()
    reports.clear()
    message_boxes.clear()
    main_thread_calls.clear()
    log.reset()
    set_ui_enabled(True)

"""User options and the settings that back them (pure data, no Binary Ninja)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, Mapping, Optional, Tuple

from .model import BORLAND, CODEWARRIOR, DELPHI, GNU_V2, SCHEME_TITLES, SCHEMES, WATCOM

__all__ = [
    "AUTO",
    "BORLAND_STYLES",
    "CFRONT_PREFERENCES",
    "GROUP",
    "GROUP_TITLE",
    "KEEP",
    "KEY_ADD_COMMENTS",
    "KEY_APPLY_TYPES",
    "KEY_AUTOMATIC",
    "KEY_AUTOMATIC_PARAMETERS",
    "KEY_BORLAND_STYLE",
    "KEY_CFRONT_PREFERENCE",
    "KEY_GUESS_PROTOTYPES",
    "KEY_LEADING_UNDERSCORE",
    "KEY_MW_EXTENSIONS",
    "SCHEME_KEYS",
    "SETTINGS",
    "STRIP",
    "UNDERSCORE_MODES",
    "Options",
    "uses_leading_underscore",
]

GROUP = "legacy_demangler"
GROUP_TITLE = "Legacy Demangler"

AUTO = "auto"
STRIP = "strip"
KEEP = "keep"
BORLAND_STYLES: Tuple[str, ...] = (AUTO, BORLAND, DELPHI)
CFRONT_PREFERENCES: Tuple[str, ...] = (CODEWARRIOR, GNU_V2)
UNDERSCORE_MODES: Tuple[str, ...] = (AUTO, STRIP, KEEP)

SCHEME_KEYS: Mapping[str, str] = {
    BORLAND: f"{GROUP}.enableBorland",
    DELPHI: f"{GROUP}.enableDelphi",
    WATCOM: f"{GROUP}.enableWatcom",
    CODEWARRIOR: f"{GROUP}.enableCodeWarrior",
    GNU_V2: f"{GROUP}.enableGnuV2",
}
KEY_BORLAND_STYLE = f"{GROUP}.borlandStyle"
KEY_CFRONT_PREFERENCE = f"{GROUP}.cfrontPreference"
KEY_LEADING_UNDERSCORE = f"{GROUP}.leadingUnderscore"
KEY_MW_EXTENSIONS = f"{GROUP}.metrowerksExtensions"
KEY_AUTOMATIC = f"{GROUP}.automaticDemangling"
KEY_AUTOMATIC_PARAMETERS = f"{GROUP}.automaticParameters"
KEY_APPLY_TYPES = f"{GROUP}.applyTypes"
KEY_ADD_COMMENTS = f"{GROUP}.addComments"
KEY_GUESS_PROTOTYPES = f"{GROUP}.guessPrototypes"

#: Platforms whose C compilers prefix every symbol with ``_`` (COFF/PE x86 and Mach-O).
_UNDERSCORE_PLATFORMS = ("windows-x86", "efi-x86", "dos-x86")
_UNDERSCORE_PREFIXES = ("mac-", "ios-", "macos-", "darwin-")

_APPLIES = (
    " Applies to the commands and to automatic demangling of binaries opened after the change;"
    " it can also be set for one file (Open with Options) or project."
)

_SCHEME_NOTES = {
    BORLAND: " Turning this off while Delphi stays on writes every Borland-mangled name as a Delphi path.",
    DELPHI: " Turning this off while Borland C++ stays on writes every Borland-mangled name as a C++"
    " signature, whatever Borland Name Style says.",
}


def uses_leading_underscore(platform: Optional[str]) -> bool:
    """True for platforms whose compilers prefix C symbols with ``_`` (``windows-x86``, ``mac-*``)."""
    if not platform:
        return False
    name = platform.lower()
    return name in _UNDERSCORE_PLATFORMS or name.startswith(_UNDERSCORE_PREFIXES)


def _scheme_setting(scheme: str) -> Tuple[str, Dict[str, Any]]:
    title = SCHEME_TITLES[scheme]
    return (
        SCHEME_KEYS[scheme],
        {
            "title": f"Enable {title}",
            "type": "boolean",
            "default": True,
            "description": f"Demangle {title} names." + _SCHEME_NOTES.get(scheme, "") + _APPLIES,
        },
    )


SETTINGS: Tuple[Tuple[str, Dict[str, Any]], ...] = tuple(_scheme_setting(scheme) for scheme in SCHEMES) + (
    (
        KEY_BORLAND_STYLE,
        {
            "title": "Borland Name Style",
            "type": "string",
            "default": AUTO,
            "enum": list(BORLAND_STYLES),
            "enumDescriptions": [
                "Decide per binary: the menu commands use the style the binary's names point to; "
                "automatic demangling decides from the names seen so far in the file",
                "C++ signatures, e.g. __fastcall Classes::TList::Add(void *)",
                "Delphi paths, e.g. Classes.TList.Add(Pointer)",
            ],
            "description": "How Borland-mangled names are written. Delphi and C++Builder use the same "
            "mangling; the style needs the matching Enable Borland C++ / Enable Delphi setting to be on."
            + _APPLIES,
        },
    ),
    (
        KEY_CFRONT_PREFERENCE,
        {
            "title": "Fallback for Names Valid in Both CodeWarrior and GNU v2",
            "type": "string",
            "default": CODEWARRIOR,
            "enum": list(CFRONT_PREFERENCES),
            "enumDescriptions": ["CodeWarrior, e.g. get() for get__Fv", "GNU v2 (g++ 2.x), e.g. get(void) for get__Fv"],
            "description": "Scheme used for names that both CodeWarrior and GNU v2 accept (for example get__Fv) "
            "when the binary's other names do not show which compiler built it." + _APPLIES,
        },
    ),
    (
        KEY_LEADING_UNDERSCORE,
        {
            "title": "Leading Underscore of GNU v2 and CodeWarrior Names",
            "type": "string",
            "default": AUTO,
            "enum": list(UNDERSCORE_MODES),
            "enumDescriptions": [
                "Strip it on platforms whose compilers add one (32-bit Windows/DOS COFF and PE, Mach-O); "
                "unprefixed export-table names are recognized too",
                "Strip one leading underscore on every platform (unprefixed names are recognized too)",
                "Never strip it",
            ],
            "description": "g++ 2.x and CodeWarrior on some targets prefix every symbol with an underscore "
            "(_bar__3fooi for foo::bar(int)), like c++filt --strip-underscore. Export tables omit it, so a name "
            "that is a constructor, destructor, operator or special form as written (__ct__3FooFv) keeps that "
            "meaning." + _APPLIES,
        },
    ),
    (
        KEY_MW_EXTENSIONS,
        {
            "title": "Metrowerks Extension Types",
            "type": "boolean",
            "default": False,
            "description": "Decode the CodeWarrior extension type codes 1 (__int128) and 2 (__vec2x32float__, "
            "the Gekko paired-single type of GameCube and Wii code)." + _APPLIES,
        },
    ),
    (
        KEY_AUTOMATIC,
        {
            "title": "Automatic Demangling",
            "type": "boolean",
            "default": True,
            "description": "Demangle names while binaries are loaded (Binary Ninja's demangler interface). "
            "Each name is decided on its own, from the names seen so far in the file and the fallback "
            "settings; run Demangle All Symbols afterwards for results that are consistent across the binary. "
            "Names demangled automatically are not recorded, so Revert Demangled Names cannot restore them; "
            "turn this off (for one file with Open with Options) to keep the raw names." + _APPLIES,
        },
    ),
    (
        KEY_AUTOMATIC_PARAMETERS,
        {
            "title": "Parameters in Automatically Demangled Names",
            "type": "boolean",
            "default": True,
            "description": "Names produced by automatic demangling end with the parameter list, e.g. "
            "Classes::TList::Add(void *) (otherwise only the qualified name). Return types and calling "
            "conventions are never part of the name." + _APPLIES,
        },
    ),
    (
        KEY_APPLY_TYPES,
        {
            "title": "Apply Types from Demangled Names",
            "type": "boolean",
            "default": True,
            "description": "Give functions a prototype (parameters, return type, calling convention and this "
            "pointer) and data symbols a variable type when the mangled name determines them completely. Only "
            "Watcom names and GNU v2 / CodeWarrior template functions encode the return type; other functions "
            "get no prototype, because one returning a string, interface or structure takes a hidden result "
            "argument the name does not show (see Guess Prototypes Without Return Types). The commands only "
            "replace types that were not set by the user; automatic demangling hands the type to Binary Ninja "
            "with the name." + _APPLIES,
        },
    ),
    (
        KEY_GUESS_PROTOTYPES,
        {
            "title": "Guess Prototypes Without Return Types",
            "type": "boolean",
            "default": False,
            "description": "With Apply Types from Demangled Names, also give functions whose mangled name does not "
            "encode the return type (Borland, Delphi, most GNU v2 and CodeWarrior names) a prototype built from "
            "the parameter list, with the return type left to analysis. The guess is wrong for functions that "
            "return a string, dynamic array, interface, Variant, large record or class by value: the compiler "
            "passes the result as a hidden argument the name does not show, so the parameters are misplaced."
            + _APPLIES,
        },
    ),
    (
        KEY_ADD_COMMENTS,
        {
            "title": "Add Signature Comments",
            "type": "boolean",
            "default": False,
            "description": "Demangle All Symbols and Demangle Symbol Here also write the full demangled signature "
            "as a comment where there is no comment, at every mangled symbol they may rename, including symbols "
            "that already have the demangled name (for example from automatic demangling).",
        },
    ),
)


@dataclass(frozen=True)
class Options:
    """Effective options for one operation.

    ``strip_underscore`` is the effective choice for the binary at hand; build
    it from the ``leading_underscore`` setting with :meth:`for_platform`.
    """

    schemes: Tuple[str, ...] = SCHEMES
    borland_style: str = AUTO
    cfront_preference: str = CODEWARRIOR
    add_comments: bool = False
    automatic: bool = True
    automatic_parameters: bool = True
    apply_types: bool = True
    guess_prototypes: bool = False
    leading_underscore: str = AUTO
    mw_extensions: bool = False
    strip_underscore: bool = False

    def __post_init__(self) -> None:
        schemes = tuple(scheme for scheme in SCHEMES if scheme in set(self.schemes))
        object.__setattr__(self, "schemes", schemes)
        if self.borland_style not in BORLAND_STYLES:
            object.__setattr__(self, "borland_style", AUTO)
        if self.cfront_preference not in CFRONT_PREFERENCES:
            object.__setattr__(self, "cfront_preference", CODEWARRIOR)
        if self.leading_underscore not in UNDERSCORE_MODES:
            object.__setattr__(self, "leading_underscore", AUTO)

    def for_platform(self, platform: Optional[str]) -> "Options":
        """These options with :attr:`strip_underscore` decided for ``platform`` (a platform name)."""
        if self.leading_underscore == STRIP:
            strip = True
        elif self.leading_underscore == KEEP:
            strip = False
        else:
            strip = uses_leading_underscore(platform)
        return replace(self, strip_underscore=strip)

    def static_preferences(self) -> Dict[str, str]:
        """Family preferences that do not depend on the binary."""
        preferences = {"cfront": self.cfront_preference}
        if self.borland_style != AUTO:
            preferences["borland"] = self.borland_style
        return preferences

    def effective_preferences(self, voted: Mapping[str, str]) -> Dict[str, str]:
        """Combine binary-wide votes (see :func:`~.detector.preferred_schemes`) with the options."""
        preferences = {"cfront": voted.get("cfront", self.cfront_preference)}
        if self.borland_style != AUTO:
            preferences["borland"] = self.borland_style
        elif "borland" in voted:
            preferences["borland"] = voted["borland"]
        return preferences

    @classmethod
    def from_values(cls, values: Mapping[str, Any], defaults: Optional["Options"] = None) -> "Options":
        """Build options from ``{setting key: value}``; missing or invalid values keep defaults."""
        base = defaults or cls()

        def flag(key: str, default: bool) -> bool:
            value = values.get(key, default)
            return value if isinstance(value, bool) else default

        def text(key: str, default: str) -> str:
            value = values.get(key, default)
            return value if isinstance(value, str) else default

        enabled = tuple(scheme for scheme in SCHEMES if flag(SCHEME_KEYS[scheme], scheme in base.schemes))
        return cls(
            schemes=enabled,
            borland_style=text(KEY_BORLAND_STYLE, base.borland_style),
            cfront_preference=text(KEY_CFRONT_PREFERENCE, base.cfront_preference),
            add_comments=flag(KEY_ADD_COMMENTS, base.add_comments),
            automatic=flag(KEY_AUTOMATIC, base.automatic),
            automatic_parameters=flag(KEY_AUTOMATIC_PARAMETERS, base.automatic_parameters),
            apply_types=flag(KEY_APPLY_TYPES, base.apply_types),
            guess_prototypes=flag(KEY_GUESS_PROTOTYPES, base.guess_prototypes),
            leading_underscore=text(KEY_LEADING_UNDERSCORE, base.leading_underscore),
            mw_extensions=flag(KEY_MW_EXTENSIONS, base.mw_extensions),
            strip_underscore=base.strip_underscore,
        )

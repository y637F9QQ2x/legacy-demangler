"""Options and setting definitions."""

from __future__ import annotations

import json

import pytest

from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI, GNU_V2, SCHEMES, WATCOM
from legacy_demangler.core.options import (
    AUTO,
    GROUP,
    KEEP,
    KEY_ADD_COMMENTS,
    KEY_APPLY_TYPES,
    KEY_AUTOMATIC,
    KEY_AUTOMATIC_PARAMETERS,
    KEY_BORLAND_STYLE,
    KEY_CFRONT_PREFERENCE,
    KEY_GUESS_PROTOTYPES,
    KEY_LEADING_UNDERSCORE,
    KEY_MW_EXTENSIONS,
    SCHEME_KEYS,
    SETTINGS,
    STRIP,
    Options,
    uses_leading_underscore,
)


def test_setting_definitions_are_well_formed():
    keys = [key for key, _ in SETTINGS]
    assert len(keys) == len(set(keys)) == 14
    for key, properties in SETTINGS:
        assert key.startswith(GROUP + ".")
        assert {"title", "type", "description"} <= set(properties)
        assert properties["type"] in ("boolean", "string")
        # Every setting can be set per file or project (e.g. to opt one binary out),
        # and none needs a restart: the automatic demangler reads them while loading.
        assert "ignore" not in properties
        assert "requiresRestart" not in properties
        if "enum" in properties:
            assert properties["default"] in properties["enum"]
            assert len(properties["enumDescriptions"]) == len(properties["enum"])
        json.dumps(properties)
    assert set(SCHEME_KEYS) == set(SCHEMES)


def test_defaults():
    options = Options()
    assert options.schemes == SCHEMES
    assert options.borland_style == AUTO
    assert options.cfront_preference == CODEWARRIOR
    assert options.add_comments is False
    assert options.automatic is True and options.automatic_parameters is True
    assert options.apply_types is True
    assert options.guess_prototypes is False
    assert options.leading_underscore == AUTO and options.strip_underscore is False
    assert options.mw_extensions is False


def test_normalization():
    options = Options(
        schemes=(GNU_V2, WATCOM, GNU_V2, "msvc"), borland_style="x", cfront_preference="y", leading_underscore="z"
    )
    assert options.schemes == (WATCOM, GNU_V2)
    assert options.borland_style == AUTO
    assert options.cfront_preference == CODEWARRIOR
    assert options.leading_underscore == AUTO


def test_from_values():
    values = {
        SCHEME_KEYS[BORLAND]: False,
        SCHEME_KEYS[GNU_V2]: "yes",  # not a bool: default kept
        KEY_BORLAND_STYLE: DELPHI,
        KEY_CFRONT_PREFERENCE: 3,  # not a str: default kept
        KEY_ADD_COMMENTS: True,
        KEY_AUTOMATIC: False,
        KEY_AUTOMATIC_PARAMETERS: False,
        KEY_APPLY_TYPES: False,
        KEY_LEADING_UNDERSCORE: STRIP,
        KEY_MW_EXTENSIONS: True,
        KEY_GUESS_PROTOTYPES: True,
    }
    options = Options.from_values(values)
    assert not options.apply_types and options.mw_extensions and options.guess_prototypes
    assert Options.from_values({KEY_GUESS_PROTOTYPES: "on"}).guess_prototypes is False
    assert options.leading_underscore == STRIP
    assert BORLAND not in options.schemes and GNU_V2 in options.schemes
    assert options.borland_style == DELPHI
    assert options.cfront_preference == CODEWARRIOR
    assert options.add_comments and not options.automatic and not options.automatic_parameters
    base = Options(schemes=(WATCOM,))
    assert Options.from_values({}, base).schemes == (WATCOM,)


def test_preferences():
    assert Options().static_preferences() == {"cfront": CODEWARRIOR}
    assert Options(borland_style=BORLAND).static_preferences() == {"cfront": CODEWARRIOR, "borland": BORLAND}
    voted = {"cfront": GNU_V2, "borland": DELPHI}
    assert Options().effective_preferences(voted) == voted
    assert Options(borland_style=BORLAND).effective_preferences(voted) == {"cfront": GNU_V2, "borland": BORLAND}
    assert Options(cfront_preference=GNU_V2).effective_preferences({}) == {"cfront": GNU_V2}


def test_descriptions_explain_scope_and_interactions():
    descriptions = {key: properties["description"] for key, properties in SETTINGS}
    assert "Open with Options" in descriptions[SCHEME_KEYS[GNU_V2]]
    assert "Delphi" in descriptions[SCHEME_KEYS[BORLAND]] and "C++" in descriptions[SCHEME_KEYS[DELPHI]]
    assert "Revert Demangled Names cannot restore" in descriptions[KEY_AUTOMATIC]
    assert "Demangle All Symbols" in descriptions[KEY_AUTOMATIC]
    titles = {key: properties["title"] for key, properties in SETTINGS}
    assert titles[KEY_CFRONT_PREFERENCE] == "Fallback for Names Valid in Both CodeWarrior and GNU v2"
    assert "cfront" not in titles[KEY_CFRONT_PREFERENCE]


@pytest.mark.parametrize(
    "platform, expected",
    [
        ("windows-x86", True),
        ("Windows-X86", True),
        ("efi-x86", True),
        ("mac-x86", True),
        ("mac-x86_64", True),
        ("mac-aarch64", True),
        ("ios-armv7", True),
        ("windows-x86_64", False),
        ("linux-x86", False),
        ("linux-ppc32", False),
        ("", False),
        (None, False),
    ],
)
def test_leading_underscore_platforms(platform, expected):
    assert uses_leading_underscore(platform) is expected
    assert Options().for_platform(platform).strip_underscore is expected


def test_leading_underscore_modes():
    assert Options(leading_underscore=STRIP).for_platform("linux-x86").strip_underscore is True
    assert Options(leading_underscore=KEEP).for_platform("windows-x86").strip_underscore is False
    stripped = Options().for_platform("windows-x86")
    assert Options.from_values({}, stripped).strip_underscore is True


def test_type_settings_explain_the_hidden_result_argument():
    properties = dict(SETTINGS)
    apply_types = properties[KEY_APPLY_TYPES]["description"]
    assert "return type" in apply_types and "hidden result" in apply_types
    guess = properties[KEY_GUESS_PROTOTYPES]
    assert guess["default"] is False and guess["type"] == "boolean"
    assert "hidden argument" in guess["description"] and "string" in guess["description"]

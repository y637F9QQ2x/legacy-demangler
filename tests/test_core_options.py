"""Options and setting definitions."""

from __future__ import annotations

import json

import pytest

from legacy_demangler.core.model import BORLAND, CODEWARRIOR, DELPHI, SCHEMES
from legacy_demangler.core.options import (
    AUTO,
    GROUP,
    KEEP,
    KEY_ADD_COMMENTS,
    KEY_APPLY_TYPES,
    KEY_AUTOMATIC,
    KEY_AUTOMATIC_PARAMETERS,
    KEY_BORLAND_STYLE,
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
    assert len(keys) == len(set(keys)) == 11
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
    assert options.add_comments is False
    assert options.automatic is True and options.automatic_parameters is True
    assert options.apply_types is True
    assert options.guess_prototypes is False
    assert options.leading_underscore == AUTO and options.strip_underscore is False
    assert options.mw_extensions is False


def test_normalization():
    options = Options(
        schemes=(DELPHI, "gnu_v2", CODEWARRIOR, "watcom", DELPHI, "msvc"), borland_style="x", leading_underscore="z"
    )
    assert options.schemes == (CODEWARRIOR, DELPHI)
    assert options.borland_style == AUTO
    assert options.leading_underscore == AUTO


def test_from_values():
    values = {
        SCHEME_KEYS[BORLAND]: False,
        SCHEME_KEYS[CODEWARRIOR]: "yes",  # not a bool: default kept
        KEY_BORLAND_STYLE: DELPHI,
        # Keys of settings that the first release had are ignored.
        "legacy_demangler.enableGnuV2": False,
        "legacy_demangler.enableWatcom": False,
        "legacy_demangler.cfrontPreference": "gnu_v2",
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
    assert options.schemes == (CODEWARRIOR, DELPHI)
    assert options.borland_style == DELPHI
    assert options.add_comments and not options.automatic and not options.automatic_parameters
    base = Options(schemes=(CODEWARRIOR,))
    assert Options.from_values({}, base).schemes == (CODEWARRIOR,)


def test_preferences():
    assert Options().static_preferences() == {}
    assert Options(borland_style=BORLAND).static_preferences() == {"borland": BORLAND}
    voted = {"borland": DELPHI}
    assert Options().effective_preferences(voted) == voted
    assert Options(borland_style=BORLAND).effective_preferences(voted) == {"borland": BORLAND}
    assert Options().effective_preferences({}) == {}
    # A preference recorded by the first release for its CodeWarrior / GNU v2 choice has no effect.
    assert Options().effective_preferences({"cfront": "gnu_v2", "borland": DELPHI}) == {"borland": DELPHI}


def test_descriptions_explain_scope_and_interactions():
    descriptions = {key: properties["description"] for key, properties in SETTINGS}
    assert "Open with Options" in descriptions[SCHEME_KEYS[CODEWARRIOR]]
    assert "Delphi" in descriptions[SCHEME_KEYS[BORLAND]] and "C++" in descriptions[SCHEME_KEYS[DELPHI]]
    assert "Revert Demangled Names cannot restore" in descriptions[KEY_AUTOMATIC]
    assert "Demangle All Symbols" in descriptions[KEY_AUTOMATIC]
    titles = {key: properties["title"] for key, properties in SETTINGS}
    assert titles[KEY_LEADING_UNDERSCORE] == "Leading Underscore of CodeWarrior Names"


def test_settings_of_the_removed_schemes_are_gone():
    keys = {key for key, _ in SETTINGS}
    for key in ("legacy_demangler.enableWatcom", "legacy_demangler.enableGnuV2", "legacy_demangler.cfrontPreference"):
        assert key not in keys
    text = json.dumps([properties for _, properties in SETTINGS])
    assert "Watcom" not in text and "GNU v2" not in text and "g++" not in text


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

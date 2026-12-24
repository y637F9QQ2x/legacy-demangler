from __future__ import annotations

import json
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALLOWED_TYPES = {"core", "ui", "architecture", "binaryview", "helper", "sync"}
FORBIDDEN_NAME_WORDS = ("binary ninja", "binaryninja", "binja", "plugin", "extension")
VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)(\.(0|[1-9]\d*))?$")
SERVER_VERSION_RE = re.compile(r"^v?(\d+)([.-](\d+))?([.-](\d+))?$")
REQUIRED = {
    "pluginmetadataversion": int,
    "name": str,
    "type": list,
    "api": list,
    "description": str,
    "longdescription": str,
    "license": dict,
    "platforms": list,
    "installinstructions": dict,
    "dependencies": dict,
    "version": str,
    "author": str,
    "minimumbinaryninjaversion": int,
}


@pytest.fixture(scope="module")
def manifest():
    with open(os.path.join(ROOT, "plugin.json"), encoding="utf-8") as handle:
        return json.load(handle)


def _license_text():
    with open(os.path.join(ROOT, "LICENSE"), encoding="utf-8") as handle:
        return handle.read()


def test_required_keys_and_types(manifest):
    for key, expected in REQUIRED.items():
        assert key in manifest, key
        assert isinstance(manifest[key], expected), key
        assert not isinstance(manifest[key], bool), key
    assert manifest["pluginmetadataversion"] == 2


def test_name(manifest):
    name = manifest["name"]
    assert name == "Legacy Demangler"
    assert 0 < len(name) <= 64
    assert not any(word in name.lower() for word in FORBIDDEN_NAME_WORDS)


def test_type_api_and_platforms(manifest):
    assert manifest["type"] and set(manifest["type"]) <= ALLOWED_TYPES
    assert manifest["type"] == ["helper"]
    assert manifest["api"] == ["python3"]
    assert manifest["platforms"] == ["Darwin", "Linux", "Windows"]
    assert set(manifest["installinstructions"]) == {"Darwin", "Linux", "Windows"}
    assert all(isinstance(text, str) and text for text in manifest["installinstructions"].values())


def test_descriptions(manifest):
    assert manifest["description"] == "Demangles Borland, Delphi and CodeWarrior names"
    assert 0 < len(manifest["description"]) <= 50
    # The Extension Manager shows the long description instead of the README
    # (whose relative links would not work there): features, usage, settings.
    long = manifest["longdescription"]
    assert 500 < len(long) < 8000
    for text in (
        "## Features",
        "## Usage",
        "## Settings",
        "## Limitations",
        "Automatic demangling",
        "Demangle All Symbols",
        "Demangle Symbol Here",
        "Look Up Mangled Name",
        "List Mangled Symbols (Preview)",
        "Revert Demangled Names",
        "Settings",
        "Guess Prototypes Without Return Types",
        "hidden result argument",
    ):
        assert text in long, text
    assert "](" not in long  # no links, relative or otherwise


def test_version(manifest):
    from legacy_demangler import __version__

    version = manifest["version"]
    assert version == "1.0.5" == __version__
    assert VERSION_RE.match(version) and SERVER_VERSION_RE.match(version)
    assert len(version) <= 16


def test_author_and_minimum_version(manifest):
    assert manifest["author"] == "Kazuma Matsumoto"
    assert len(manifest["author"]) <= 128
    assert manifest["minimumbinaryninjaversion"] == 10601
    assert manifest["dependencies"] == {}


def test_license_matches_file(manifest):
    text = _license_text()
    assert manifest["license"] == {"name": "MIT", "text": text}
    assert text.startswith("MIT License\n\nCopyright (c) 2026 Kazuma Matsumoto\n\nPermission is hereby granted")
    assert "THE SOFTWARE IS PROVIDED \"AS IS\"" in text
    assert text.rstrip().endswith("SOFTWARE.")


def test_root_files_exist():
    for name in (
        "plugin.json",
        "LICENSE",
        "README.md",
        "__init__.py",
        "pyproject.toml",
        ".gitignore",
        ".gitattributes",
        os.path.join(".github", "workflows", "ci.yml"),
        os.path.join(".github", "workflows", "release.yml"),
    ):
        assert os.path.isfile(os.path.join(ROOT, name)), name


def _read_bytes(*parts):
    with open(os.path.join(ROOT, *parts), "rb") as handle:
        return handle.read()


def test_gitattributes_forces_lf():
    # Without it the CRLF LICENSE test fails on windows-latest.
    assert _read_bytes(".gitattributes") == b"* text=auto eol=lf\n"


def test_ci_matrix_is_ubuntu_and_windows_on_python_310_to_313():
    ci = _read_bytes(".github", "workflows", "ci.yml").decode("utf-8")
    # macOS runners are scarce: a cancelled macOS job fails the whole run.
    assert "macos" not in ci.lower()
    assert "os: [ubuntu-latest, windows-latest]" in ci
    assert 'python-version: ["3.10", "3.11", "3.12", "3.13"]' in ci
    assert "fail-fast: false" in ci
    assert "python -m coverage run -m pytest tests/" in ci
    assert "python -m coverage report" in ci


def test_release_workflow_is_the_vector35_one():
    release = _read_bytes(".github", "workflows", "release.yml").decode("utf-8")
    assert "Vector35/plugin_actions@v1" in release


def test_gitignore_entries():
    with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as handle:
        entries = set(handle.read().split())
    assert {"__pycache__/", "*.pyc", ".pytest_cache/", "*.bndb", "dist/", "*.egg-info/", ".coverage", "htmlcov/"} <= entries


def test_pytest_configuration():
    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as handle:
        text = handle.read()
    assert text.splitlines()[0] == (
        "# Legacy Demangler is a Binary Ninja plugin, not an installable Python distribution."
    )
    assert "[tool.pytest.ini_options]" in text
    assert 'testpaths = ["tests"]' in text
    assert 'addopts = "--import-mode=importlib -q"' in text
    # CI's "Core coverage (at least 90%)" step only enforces something with fail_under.
    for line in (
        "[tool.coverage.run]",
        'source = ["legacy_demangler"]',
        "branch = true",
        "[tool.coverage.report]",
        'include = ["legacy_demangler/core/*"]',
        "fail_under = 90",
        "show_missing = true",
    ):
        assert line in text, line


def test_manifest_encoding():
    with open(os.path.join(ROOT, "plugin.json"), "rb") as handle:
        raw = handle.read()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    assert raw.endswith(b"}\n")
    assert raw.decode("utf-8") == json.dumps(json.loads(raw), indent=2, ensure_ascii=False) + "\n"


def _readme():
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as handle:
        return handle.read()


def test_readme_sections():
    readme = _readme()
    for heading in ("## Installation", "## Usage", "## Settings", "## Limitations", "## Prior art", "## Development",
                    "## License"):
        assert heading in readme, heading


def test_readme_lists_every_command_with_its_menu_path():
    from legacy_demangler import plugin

    readme = _readme()
    for _, name, _, _, _ in plugin.command_table():
        title = name.split("\\")[-1]
        assert f"Plugins > Legacy Demangler > {title}" in readme, title


def test_readme_lists_every_setting_key_and_title():
    from legacy_demangler.core.options import SETTINGS

    readme = _readme()
    for key, properties in SETTINGS:
        assert f"`{key}`" in readme, key
        assert properties["title"] in readme, properties["title"]


def test_readme_credits_the_prior_art():
    readme = _readme()
    for name in ("cplus-dem", "Open Watcom", "cwdemangle", "Luke Street", "Agner Fog", "ghidra-borland-demangler",
                 "Delphinja", "Jordan Wiens"):
        assert name in readme, name
    assert "not affiliated with or endorsed by" in readme
    for variable in ("LEGACY_DEMANGLER_PERF", "BN_PYTHON_DIR"):
        assert variable in readme, variable


def test_readme_names_the_win64_default_conventions():
    # The Borland "register" convention is spelled __fastcall here, so the list must name
    # each convention the adapter maps to the Win64 default exactly once, by its keyword.
    from legacy_demangler import bn_adapter
    from legacy_demangler.core.borland import CONVENTION_IDS

    readme = " ".join(_readme().split())
    start = readme.index("(on 64-bit Windows,")
    sentence = readme[start : readme.index(")", readme.index("stay unsupported there", start)) + 1]
    keywords = {name for name, convention in CONVENTION_IDS.items()
                if name is not None and convention in bn_adapter._WIN64_DEFAULT_CONVENTIONS}
    assert keywords == {"__fastcall", "__stdcall", "__msfastcall"}
    default_part = sentence[: sentence.index("default convention")]
    for name in keywords:
        assert default_part.count(f"`{name}`") == 1, name
    for name in set(CONVENTION_IDS) - keywords - {None}:
        assert f"`{name}`" not in default_part and f"`{name}`" in sentence, name


def test_readme_documents_the_removed_schemes():
    readme = _readme()
    limitations = readme[readme.index("## Limitations") : readme.index("## Prior art")]
    assert "Watcom C++ and GNU g++ 2.x" in limitations and "not demangled" in limitations
    from legacy_demangler.core.options import SETTINGS

    for _, properties in SETTINGS:
        assert "Watcom" not in properties["title"] and "GNU" not in properties["title"]

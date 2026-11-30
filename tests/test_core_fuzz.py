"""Robustness: every parser returns a result or raises ParseError, nothing else.

Inputs are deterministic (fixed seed): truncations and single-character
mutations of the known-good vectors, plus random strings over each scheme's
alphabet.
"""

from __future__ import annotations

import random
import string

import ld_vectors
import pytest

from legacy_demangler.core import detector
from legacy_demangler.core.borland import parse_borland
from legacy_demangler.core.codewarrior import parse_codewarrior
from legacy_demangler.core.delphi import parse_delphi
from legacy_demangler.core.errors import ParseError
from legacy_demangler.core.gnu_v2 import parse_gnu_v2
from legacy_demangler.core.model import Demangled
from legacy_demangler.core.watcom import parse_watcom

PARSERS = {
    "borland": parse_borland,
    "delphi": parse_delphi,
    "watcom": parse_watcom,
    "codewarrior": parse_codewarrior,
    "gnu_v2": parse_gnu_v2,
}
ALPHABET = string.ascii_letters + string.digits + "_$@?%<>,.:-~ \x00\x7fé"
SEED = 0x1E6AC7


def _seeds():
    names = []
    for value in vars(ld_vectors).values():
        if isinstance(value, (list, tuple)):
            for entry in value:
                if isinstance(entry, (list, tuple)) and entry and isinstance(entry[0], str):
                    names.append(entry[0])
    return sorted(set(names))


SEEDS = _seeds()


def _mutations(rng: random.Random):
    for name in SEEDS:
        for cut in sorted({len(name) * k // 8 for k in range(1, 8)}):
            yield name[:cut]
        for _ in range(4):
            if not name:
                continue
            index = rng.randrange(len(name))
            yield name[:index] + rng.choice(ALPHABET) + name[index + 1 :]
            yield name[:index] + name[index + 1 :]
            yield name[:index] + rng.choice(ALPHABET) + name[index:]
    prefixes = ("", "@", "@@", "W?", "T?", "__", "_$_", "_vt$", "__ct__", "_GLOBAL_$I$", "Q2", "t3")
    for _ in range(3000):
        body = "".join(rng.choice(ALPHABET) for _ in range(rng.randrange(1, 40)))
        yield rng.choice(prefixes) + body


INPUTS = list(_mutations(random.Random(SEED)))


def test_seed_corpus_is_large():
    assert len(SEEDS) > 100
    assert len(INPUTS) > 5000


@pytest.mark.parametrize("scheme", sorted(PARSERS))
def test_parsers_only_raise_parse_error(scheme):
    parse = PARSERS[scheme]
    for text in INPUTS:
        try:
            result = parse(text)
        except ParseError:
            continue
        except Exception as exc:  # pragma: no cover - this is the failure being tested for
            pytest.fail(f"{scheme} raised {type(exc).__name__} for {text!r}: {exc}")
        assert isinstance(result, Demangled)
        assert isinstance(result.full, str) and result.full
        assert result.mangled == text


@pytest.mark.parametrize("value", [None, 0, 1.5, b"\xff__Fi", ["foo__Fi"], "", "x" * 100000, b"x" * 100000])
@pytest.mark.parametrize("scheme", sorted(PARSERS))
def test_parsers_reject_bad_types_and_sizes(scheme, value):
    with pytest.raises(ParseError):
        PARSERS[scheme](value)


def test_detector_never_raises():
    for text in INPUTS:
        found = detector.candidates(text)
        assert all(isinstance(result, Demangled) for result in found)
        detector.demangle_any(text)


def test_bytes_are_decoded_as_ascii():
    assert parse_gnu_v2(b"bar__3fooi").full == "foo::bar(int)"
    assert parse_watcom(bytearray(b"W?a$ni")).full == "int __near a"

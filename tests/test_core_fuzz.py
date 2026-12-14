"""Robustness: every parser returns a result or raises ParseError, nothing else.

Inputs are deterministic (fixed seed): truncations and single-character
mutations of the known-good vectors and of generated Borland names, plus
random strings over each scheme's alphabet.
"""

from __future__ import annotations

import random
import re
import string

import ld_vectors
import pytest

from legacy_demangler.core import borland, codewarrior, delphi, detector, reader
from legacy_demangler.core.borland import parse_borland, parse_borland_symbol
from legacy_demangler.core.codewarrior import parse_codewarrior
from legacy_demangler.core.delphi import parse_delphi
from legacy_demangler.core.errors import ParseError
from legacy_demangler.core.model import Demangled
from legacy_demangler.core.reader import automatic_steps

PARSERS = {
    "borland": parse_borland,
    "delphi": parse_delphi,
    "codewarrior": parse_codewarrior,
}
ALPHABET = string.ascii_letters + string.digits + "_$@?%<>,.:-~ \x00\x7fé"
SEED = 0x1E6AC7


#: Borland operator codes and parameter type codes (from the encoding the parser implements).
_BORLAND_OPERATORS = ("ctr", "dtr", "add", "sub", "mul", "div", "mod", "asg", "eql", "neq", "lss", "gtr", "leq",
                      "geq", "and", "or", "xor", "not", "cmp", "inc", "dec", "lsh", "rsh", "land", "lor", "ind",
                      "adr", "subs", "call", "arow", "arwm", "coma", "new", "nwa", "dele", "dla", "rplu", "rmin")
_BORLAND_TYPES = ("v", "c", "s", "i", "l", "j", "f", "d", "g", "o", "b", "zc", "uc", "us", "ui", "ul", "uj", "pc",
                  "pxc", "rx4Name", "nc", "mc", "upc", "urc", "umc", "a4$i", "pqi$v", "pqqrpv$v", "M4Namei",
                  "8Unit@Name", "pi", "ie", "it1", "8%Box$ti%")


def _generated_borland_names():
    """Generated (not collected) Borland and Delphi names covering the grammar."""
    for code in _BORLAND_OPERATORS:
        yield f"@Name@$b{code}$qi"
    for code in _BORLAND_TYPES:
        yield f"@Name@call$q{code}"
        yield f"@Unit@Name@call$qqr{code}"
    yield "@%Box$ti$iuc$7%@$bctr$qqrv"
    yield "@@%Box$ti%@3"
    yield "@Unit@@LinkProc$qqrpvpxv"
    yield "@$xt$4Name"
    yield "@$xp$9Unit@Name"
    yield "@Name@$oi$xqv"


def _seeds():
    names = list(_generated_borland_names())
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


def _amplifying():
    """Short names that describe huge output or work: back-reference chains, rescans and long operator runs."""
    borland = "i"
    for _ in range(12):
        borland = "pq" + borland + "t1" * 3 + "$v"  # each level renders about four times as long
        yield "@f$q" + borland + "t1" * 3
        yield "@%A$tpq" + borland + "t1t1t1$v%@f$qv"
    yield "@%A$ipv$@" + "a" * 8000 + "$x" + "$t" * 4000
    yield "@%A$ipv$@" + "a" * 100 + "$x" + "$t" * 8000
    for code in "PCR":
        yield "f__F" + code * 16000 + "i"
        yield "_f__F" + code * 16000 + "i"
        yield "f<" + code * 16000 + "i>__Fv"
    parts = ["i"]
    for index in range(40):
        ref = f"T{index}" if index < 10 else f"T{index}_"
        parts.append(f"PF{ref}{ref}_v")  # back-reference chains (g++ 2.x style): hostile input for every parser
    yield "f__F" + "".join(parts)
    yield "f__FiN999999999_0"
    yield "f__Fi" + "N99_0" * 2000
    yield "W?x$n" + "[9]" * 4000 + "i"


AMPLIFYING = list(_amplifying())


def test_seed_corpus_is_large():
    assert len(SEEDS) > 100
    assert len(INPUTS) > 5000
    assert all(len(name) <= 16384 for name in AMPLIFYING)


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
    for text in INPUTS + AMPLIFYING:
        found = detector.candidates(text)
        assert all(isinstance(result, Demangled) for result in found)
        detector.demangle_any(text)
    for text in AMPLIFYING:
        assert all(isinstance(result, Demangled) for result in detector.candidates(text, strip_underscore=True))


@pytest.mark.parametrize("scheme", sorted(PARSERS))
def test_parsers_only_raise_parse_error_on_amplifying_names(scheme):
    for text in AMPLIFYING:
        try:
            PARSERS[scheme](text)
        except ParseError:
            continue
        except Exception as exc:  # pragma: no cover - this is the failure being tested for
            pytest.fail(f"{scheme} raised {type(exc).__name__} for {text[:60]!r}...: {exc}")


def test_bytes_are_decoded_as_ascii():
    assert parse_codewarrior(b"bar__3fooFi").full == "foo::bar(int)"
    assert parse_borland(bytearray(b"@note@raise$qv")).full == "note::raise()"


# ------------------------------------------------- the automatic step budget


def _nested_borland(depth: int, identifier: str) -> str:
    """Template arguments naming templates naming ...: the parser re-reads every prefix of the inner names."""
    inner = f"@{identifier}$qv"
    for _ in range(depth):
        inner = "@%A$ipv$" + inner + "%@g$qv"
    return inner


def _hostile_mutations(rng: random.Random):
    """Bit flips, truncations, long qualifier runs, nested embedded names and inflated length fields."""
    seeds = SEEDS + [_nested_borland(depth, "f") for depth in range(1, 14)]
    for _ in range(800):
        name = rng.choice(seeds)
        index = rng.randrange(len(name))
        yield name[:index] + chr(ord(name[index]) ^ (1 << rng.randrange(7))) + name[index + 1 :]
    for _ in range(400):
        name = rng.choice(seeds)
        yield name[: rng.randrange(1, len(name) + 1)]
    for _ in range(300):
        run = "".join(rng.choice("PRC") for _ in range(rng.randrange(900, 1_200)))
        yield rng.choice(("f__F{}i", "_f__F{}i_v", "f<{}i>__Fv", "f__3FooF{}i")).format(run)
    for index in range(300):
        name = _nested_borland(rng.randrange(1, 16), f"f{index}")
        cut = rng.randrange(len(name))
        yield name if index % 2 else name[:cut] + rng.choice("%$@t") + name[cut:]
    for _ in range(400):
        name = rng.choice(seeds)
        digits = list(re.finditer(r"\d+", name))
        inflated = str(rng.choice((99, 9_999, 999_999_999, 10**17)))
        if digits:
            match = rng.choice(digits)
            yield name[: match.start()] + inflated + name[match.end() :]
        else:
            yield "f__" + inflated + name


def test_automatic_budget_holds_on_hostile_mutations(monkeypatch):
    budgets = []

    class Recording(reader.Budget):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            budgets.append(self)

    for module in (borland, codewarrior, delphi):
        monkeypatch.setattr(module, "Budget", Recording)
    names = list(_hostile_mutations(random.Random(SEED)))
    assert len(names) >= 2_000
    for text in names:
        cap = automatic_steps(len(text))
        # The charge that hits a cap may overshoot it once: by one scan of the name or one output check.
        limit = cap + len(text) + 256
        budgets.clear()
        found = detector.candidates(text, strip_underscore=True, max_steps=cap)
        assert all(isinstance(result, Demangled) for result in found)
        assert all(budget.steps <= limit for budget in budgets), text[:60]
        for parse in (parse_codewarrior, parse_borland_symbol):
            budgets.clear()
            try:
                parse(text, max_steps=cap)
            except ParseError:  # LimitExceeded included
                continue
            except Exception as exc:  # pragma: no cover - this is the failure being tested for
                pytest.fail(f"{parse.__name__} raised {type(exc).__name__} for {text[:60]!r}: {exc}")
            # A parse that returns never went past its cap, and the cap was the one asked for.
            assert all(budget.steps <= budget.max_steps for budget in budgets), text[:60]
            assert any(budget.max_steps == cap for budget in budgets), text[:60]

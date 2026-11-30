"""A small, dependency-free property-testing harness (FR-15).

A property is a generator of example argument tuples plus a check that states an invariant of the
function under test. ``Property.run()`` draws ``examples`` (1,000 by default) seeded examples,
checks each, and returns the number run; the first failing example is reported with its seed so
the failure reproduces. Every property registers itself in ``PROPERTIES`` so the configuration
(one or more properties per target function, 1,000 examples each) can be asserted from the test
suite.
"""
import random
import string
from dataclasses import dataclass, field
from typing import Callable

EXAMPLES = 1000

PROPERTIES = []


@dataclass
class Property:
    name: str
    target: str
    gen: Callable
    check: Callable
    examples: int = EXAMPLES
    seed: int = 20260101
    ran: int = field(default=0, init=False)

    def run(self):
        rng = random.Random(self.seed)
        self.ran = 0
        for index in range(self.examples):
            example = self.gen(rng)
            try:
                self.check(*example)
            except AssertionError as exc:
                raise AssertionError(
                    f"property {self.name} falsified at example {index} (seed {self.seed}): "
                    f"{example!r}\n{exc}") from exc
            self.ran += 1
        return self.ran


def prop(target, gen, examples=EXAMPLES, seed=20260101):
    """Decorator: register the decorated check as a property of ``target``."""
    def decorate(check):
        p = Property(name=check.__name__, target=target, gen=gen, check=check, examples=examples, seed=seed)
        PROPERTIES.append(p)
        return p
    return decorate


# ---------------------------------------------------------------------------------- generators

_ALPHABETS = [
    string.ascii_letters,
    string.ascii_letters + string.digits + " -'.",
    " \t\n  ",                      # whitespace of several kinds
    "абвгдежзийклмнопрстуфхцчшщыэюя",         # Cyrillic
    "日本語中文한국어",                          # CJK
    "éèêëñüöäßçøåÆŒ",                          # accented Latin
    "😀🎉⚠️✅",                                 # emoji
    "%s%%{}\\'\"`;--",                         # characters that matter to SQL / formats
]


def text(rng, max_len=40, allow_empty=True):
    length = rng.randint(0 if allow_empty else 1, max_len)
    if rng.random() < 0.05:
        length = rng.randint(max_len, 5000)    # very long values
    pool = "".join(rng.sample(_ALPHABETS, rng.randint(1, 3)))
    return "".join(rng.choice(pool) for _ in range(length))


def maybe_text(rng, none_rate=0.15, **kw):
    return None if rng.random() < none_rate else text(rng, **kw)


def blank_or_text(rng):
    roll = rng.random()
    if roll < 0.15:
        return None
    if roll < 0.35:
        return rng.choice(["", " ", "   ", "\t", "\n  "])
    return text(rng)

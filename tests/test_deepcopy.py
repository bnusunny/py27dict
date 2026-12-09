"""Flavor.deepcopy against copy.deepcopy: the same objects, key tables slot for slot, the same sharing."""

import contextlib
import copy
import random
import sys
from collections import OrderedDict
from collections.abc import Iterator
from typing import Any

import pytest
from helpers import ListSub, Obj, canon, table
from reference import FLAVOR, Py27Dict, Py27Keys, Py27LongInt, Py27UniStr

KEYS = ["get", "post", "in", "type", "name", "x-amazon-apigateway-authtype", "x-amazon-apigateway-authorizer", 3]


def atom(rng: random.Random) -> Any:
    return rng.choice(["x", Py27UniStr("y"), 0, -3, 2.5, True, None, Py27LongInt(2**70), ""])


def value(rng: random.Random, depth: int, pool: list[Any]) -> Any:
    r = rng.random()
    if pool and r < 0.08:
        return rng.choice(pool)  # shared
    if depth <= 0 or r < 0.3:
        return atom(rng)
    if r < 0.55:
        d = Py27Dict()
        for k in rng.sample(KEYS, rng.randint(0, 7)):
            d[Py27UniStr(k) if isinstance(k, str) and rng.random() < 0.3 else k] = value(rng, depth - 1, pool)
        for _ in range(rng.randint(0, 2)):
            ks = list(d.keys())
            if ks:
                del d[rng.choice(ks)]
        out: Any = d
    elif r < 0.75:
        out = {k: value(rng, depth - 1, pool) for k in rng.sample(KEYS, rng.randint(0, 4))}
    elif r < 0.92:
        out = [value(rng, depth - 1, pool) for _ in range(rng.randint(0, 3))]
    else:
        out = rng.choice(
            [
                lambda: OrderedDict(a=value(rng, depth - 1, pool)),
                lambda: ListSub([value(rng, depth - 1, pool)]),
                lambda: (1, value(rng, depth - 1, pool)),
                lambda: Obj(value(rng, depth - 1, pool)),
            ]
        )()
    if rng.random() < 0.2:
        pool.append(out)
    return out


def test_random_trees_match_copy_deepcopy() -> None:
    for seed in range(1500):
        build = lambda: value(random.Random(seed), 4, [])  # noqa: E731
        a, b = build(), build()
        assert canon(a) == canon(b)
        assert canon(copy.deepcopy(a)) == canon(FLAVOR.deepcopy(b)), seed
        # with a memo shared across two calls, as a deep copy of a larger document passes it
        a, b = build(), build()
        ma: dict[int, Any] = {}
        mb: dict[int, Any] = {}
        pa = [copy.deepcopy(a, ma), copy.deepcopy([a], ma)]
        pb = [FLAVOR.deepcopy(b, mb), FLAVOR.deepcopy([b], mb)]
        assert canon(pa) == canon(pb), seed


def test_sharing_and_memo() -> None:
    shared = [1]
    d = Py27Dict({"a": shared, "b": shared})
    doc = [d, d, shared]
    c = FLAVOR.deepcopy(doc)
    assert c[0] is c[1]  # a Py27Dict reached twice stays shared (copy.deepcopy memoizes it)
    assert c[0]["a"] is c[0]["b"] is c[2]
    memo: dict[int, Any] = {}
    c1 = FLAVOR.deepcopy(shared, memo)
    assert memo[id(shared)] is c1
    assert shared in memo[id(memo)]  # copy._keep_alive
    assert FLAVOR.deepcopy(shared, memo) is c1
    assert copy.deepcopy(shared, memo) is c1  # one memo for both


def test_a_py27dict_with_other_attributes_goes_through_copy_deepcopy() -> None:
    d = Py27Dict({"a": [1]})
    d.extra = "x"  # type: ignore[attr-defined]
    c = FLAVOR.deepcopy(d)
    assert c.extra == "x"
    assert canon(c) == canon(copy.deepcopy(d))


def test_cycles() -> None:
    a: list[Any] = [1]
    a.append(a)
    c = FLAVOR.deepcopy(a)
    assert c[1] is c
    d: dict[str, Any] = {}
    d["self"] = d
    assert FLAVOR.deepcopy(d)["self"] is not d


@contextlib.contextmanager
def recursion_limit_at_least(n: int) -> Iterator[None]:
    old = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old, n))
    try:
        yield
    finally:
        sys.setrecursionlimit(old)


def test_deep_nesting_hands_the_rest_to_copy_deepcopy(monkeypatch: pytest.MonkeyPatch) -> None:
    x: Any = "leaf"
    for i in range(450):  # deeper than the native walk goes (MAX_DEPTH = 400 in src/flavor.rs)
        x = Py27Dict({"k": x}) if i % 2 else [x]
    handed_off = 0
    py27dict_deepcopy = Py27Dict.__deepcopy__

    def counting(self: Py27Dict, memo: dict[int, Any]) -> Any:
        nonlocal handed_off
        handed_off += 1
        return py27dict_deepcopy(self, memo)  # type: ignore[no-untyped-call]

    monkeypatch.setattr(Py27Dict, "__deepcopy__", counting)
    got = FLAVOR.deepcopy(x)  # at the default recursion limit
    # The native walk copies depths 0-399 itself and hands the object at depth 400 to copy.deepcopy,
    # with everything under it: the 25 Py27Dicts built at odd i <= 49.
    assert handed_off == 25
    monkeypatch.undo()
    # The check recurses at every level: the reference copy.deepcopy, canon, and == on canon's output,
    # which nests two or three containers per level (about 1,100 in all). On 3.10 and 3.11, == on
    # nested containers counts against the Python recursion limit (3.12 gave C recursion its own), so
    # at the default limit of 1000 it overflowed there. Raise the limit for the check only.
    with recursion_limit_at_least(10_000):
        assert canon(got) == canon(copy.deepcopy(x))


def test_counters() -> None:
    FLAVOR.reset_counters()
    FLAVOR.deepcopy([1])
    assert FLAVOR.counters()["deepcopies"] == 1
    FLAVOR.reset_counters()
    assert set(FLAVOR.counters().values()) == {0}


def test_reordering_table() -> None:
    d = Py27Dict()
    for k in ["get", "in", "responses", "name", "options"]:
        d[k] = k
    del d["get"]
    del d["in"]
    want = copy.deepcopy(d)
    got = FLAVOR.deepcopy(d)
    assert table(got.keylist) == table(want.keylist)
    assert list(got) == list(want)
    assert type(got.keylist) is Py27Keys


def test_a_non_dict_memo_goes_through_copy_deepcopy() -> None:
    class Memo(dict):  # type: ignore[type-arg]
        pass

    assert FLAVOR.deepcopy([1], Memo()) == [1]
    with pytest.raises((TypeError, AttributeError)):
        FLAVOR.deepcopy([1], 5)  # type: ignore[arg-type]

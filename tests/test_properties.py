"""Property tests (aws-sam-translator r45's test_native_paths_properties.py, on the reference flavor).

1. `keys_to_check(predicate)` leaves out exactly the frozen items the predicate passes, asks the predicate
   once per frozen item across copies (the verdict is cached on the item), and hands it what a read of the
   item would give. The predicate here is the reference one: aws-sam-translator's path-item check
   (`get_conditional_contents` + `validate_path_item_is_dict`), which r45 had in Rust and py27dict leaves
   to the caller.
2. A read of a frozen item gives what `copy.deepcopy` of the original would have given: the same structure
   and types, the same Python 2.7 key tables slot for slot, and shared sub-objects shared the same way,
   through random sequences of copies, reads and writes on a document with CowDict paths and its Py27Dict
   twin. The three known gaps are pinned as expected failures in TestKnownGaps.

Seeded `random`, so a failure names its seed and replays.
"""

import copy
import random
from collections import Counter, OrderedDict
from typing import Any

import pytest
from helpers import ATOM_TYPES, ListSub, Obj, canon, table
from py27dict import LAZY
from reference import FLAVOR, Paths, Py27Dict, Py27LongInt, Py27UniStr, adopt_paths


def key(rng: random.Random, k: str) -> Any:
    return Py27UniStr(k) if rng.random() < 0.3 else k


def atom(rng: random.Random) -> Any:
    atoms = ["x", Py27UniStr("y"), "AWS::NoValue", Py27UniStr("AWS::NoValue"), "", 0, 1, -3, 2.5, True, False]
    return rng.choice([*atoms, None, Py27LongInt(2**70)])


# ---------------------------------------------------------------------------------------------------------
# 1. The predicate cache


class Refused(Exception):
    pass


def is_no_value(x: Any) -> bool:
    """aws-sam-translator's is_intrinsic_no_value."""
    if not (x is not None and isinstance(x, dict) and len(x) == 1):
        return False
    k = next(iter(x.keys()))
    if not (isinstance(k, str) and (k in {"Ref", "Condition"} or k.startswith("Fn::"))):
        return False
    return bool(k == "Ref" and x["Ref"] == "AWS::NoValue")


def path_item_passes(item: Any) -> bool:
    """aws-sam-translator's path-item check: get_conditional_contents + validate_path_item_is_dict."""
    try:
        contents = [item]
        if isinstance(item, dict) and "Fn::If" in item:
            args = item["Fn::If"]
            if not isinstance(args, list):
                raise Refused
            contents = [c for c in args[1:] if not is_no_value(c)]
        for c in contents:
            if not isinstance(c, dict):
                raise Refused
    except Refused:
        return False
    return True


class ItemGen:
    """Random path items: dicts, Fn::If with 0-4 arguments and every kind of branch (AWS::NoValue and near
    misses, nested Fn::If, non-dicts), and odd types py27dict keeps opaque."""

    METHOD_KEYS = ["get", "post", "Ref", "Condition", "Fn::Sub", "x-amazon-apigateway-any-method"]

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng

    def mapping(self, depth: int, cls: Any = None) -> Any:
        rng = self.rng
        cls = cls or rng.choice([dict, Py27Dict])
        d = cls()
        for k in rng.sample(self.METHOD_KEYS, rng.randint(0, 3)):
            d[key(rng, k)] = self.value(depth - 1)
        return d

    def value(self, depth: int) -> Any:
        r = self.rng.random()
        if depth <= 0 or r < 0.5:
            return atom(self.rng)
        if r < 0.8:
            return self.mapping(depth)
        return [self.value(depth - 1) for _ in range(self.rng.randint(0, 2))]

    def no_value(self) -> Any:
        rng = self.rng
        ref, nv = key(rng, "Ref"), rng.choice(["AWS::NoValue", Py27UniStr("AWS::NoValue")])
        if rng.random() < 0.5:
            return rng.choice([dict, Py27Dict])({ref: nv})
        return rng.choice(
            [
                lambda: {ref: nv, "x": 1},  # two keys: not an intrinsic
                lambda: {ref: "Other"},
                lambda: {ref: [nv]},
                lambda: {"Condition": nv},
                lambda: nv,  # the bare string
            ]
        )()

    def odd(self, depth: int) -> Any:
        return self.rng.choice(
            [
                lambda: OrderedDict(get=self.value(depth - 1)),
                lambda: ListSub([self.value(depth - 1)]),
                lambda: (1, "a"),
                lambda: {1, 2},
                lambda: b"bytes",
                lambda: Obj(self.value(depth - 1)),
                lambda: {("tuple", "key"): 1},  # a dict with a key that is not an atom
            ]
        )()

    def branch(self, depth: int) -> Any:
        r = self.rng.random()
        if r < 0.3:
            return self.mapping(depth)
        if r < 0.5:
            return self.no_value()
        if r < 0.6 and depth > 0:
            return self.fn_if(depth - 1)
        if r < 0.75:
            return atom(self.rng)
        if r < 0.85:
            return [self.value(depth - 1)]
        return self.odd(depth)

    def fn_if(self, depth: int) -> Any:
        rng = self.rng
        d = rng.choice([dict, Py27Dict])()
        if rng.random() < 0.2:
            d["get"] = {}
        k = key(rng, "Fn::If")
        if rng.random() < 0.85:
            n = rng.choice([0, 1, 2, 3, 3, 3, 3, 4])
            args = [rng.choice(["Cond", Py27UniStr("Cond"), 1, None, {"Fn::Not": []}])] if n else []
            args += [self.branch(depth) for _ in range(n - 1)]
            d[k] = args
        else:  # Fn::If whose value is not a list
            d[k] = rng.choice([lambda: "Cond", lambda: {"a": 1}, lambda: ("C", {}, {}), lambda: ListSub(["C", {}])])()
        if rng.random() < 0.15:
            d["post"] = {}
        return d

    def path_item(self) -> Any:
        r = self.rng.random()
        if r < 0.5:
            return self.fn_if(2)
        if r < 0.75:
            return self.mapping(2)
        if r < 0.85:
            return atom(self.rng)
        if r < 0.9:
            return [self.value(1)]
        return self.odd(2)


def modelled(x: Any) -> bool:
    """Whether py27dict models x natively (else it keeps it opaque, and a read deep-copies it again)."""
    t = type(x)
    if t in ATOM_TYPES:
        return True
    if t is list:
        return all(modelled(v) for v in x)
    if t is dict or t is Py27Dict:
        key_types = (str, Py27UniStr) if t is Py27Dict else ATOM_TYPES
        return all(type(k) in key_types and modelled(v) for k, v in dict.items(x))
    return False


def kinds(item: Any) -> set[str]:
    """Coarse labels for coverage counts."""
    if not isinstance(item, dict):
        return {"not a dict"}
    if "Fn::If" not in item:
        return {"dict"}
    args = item["Fn::If"]
    if type(args) is not list:
        return {"Fn::If, not a list"}
    tags = {f"Fn::If/{len(args)}"}
    for b in args[1:]:
        if isinstance(b, dict) and len(b) == 1 and b.get("Ref") == "AWS::NoValue":
            tags.add("Fn::If with AWS::NoValue")
        if isinstance(b, dict) and "Fn::If" in b:
            tags.add("nested Fn::If")
        if b == "AWS::NoValue":
            tags.add("bare AWS::NoValue string")
    return tags


def test_predicate_cache_matches_the_reference_predicate() -> None:
    seed, batches, per_batch = 4545, 120, 50  # 6,000 items
    rng = random.Random(seed)
    gen = ItemGen(rng)
    counts: dict[str, int] = {}

    def count(label: str) -> None:
        counts[label] = counts.get(label, 0) + 1

    for batch in range(batches):
        items = [gen.path_item() for _ in range(per_batch)]
        doc = Py27Dict()
        doc["paths"] = Py27Dict()
        for i, item in enumerate(items):
            doc["paths"][f"/p{i}"] = item
        adopt_paths(doc)
        paths = copy.deepcopy(doc)["paths"]  # every item frozen
        assert type(paths) is Paths, batch
        assert all(dict.__getitem__(paths, k) is LAZY for k in dict.keys(paths)), batch
        seen: Counter[str] = Counter()  # what the predicate was handed (it is not told the key)

        def predicate(obj: Any) -> bool:
            seen[repr(canon(obj))] += 1
            return path_item_passes(obj)

        to_check = paths.keys_to_check(predicate)
        assert seen.total() == per_batch, batch  # once per frozen item
        # a second copy shares the verdicts: the predicate is not asked again
        again = copy.deepcopy(paths)
        assert again.keys_to_check(predicate) == [k for k in again if k in set(to_check)]  # its own order
        assert seen.total() == per_batch, batch
        for i, item in enumerate(items):
            k = f"/p{i}"
            where = f"seed {seed} batch {batch} {k}: {item!r}"
            want = path_item_passes(item)
            assert (k not in to_check) == want, where
            if modelled(item):  # the predicate saw what a read gives: a deep copy of the original
                c = repr(canon(copy.deepcopy(item)))
                assert seen[c] > 0, where
                seen[c] -= 1
            assert path_item_passes(paths[k]) == want, where  # and so does a read
            count("items")
            count(f"{'modelled' if modelled(item) else 'opaque'}, {'passes' if want else 'refused'}")
            for tag in kinds(item):
                count(tag)
            if type(item) is Py27Dict:
                count("Py27Dict")
    assert counts["items"] == batches * per_batch, counts
    for label, least in {
        "modelled, passes": 1500,
        "modelled, refused": 1000,
        "opaque, passes": 50,
        "opaque, refused": 50,
        "Fn::If with AWS::NoValue": 300,
        "nested Fn::If": 200,
        "bare AWS::NoValue string": 100,
        "Fn::If/3": 1000,
        "Fn::If/4": 100,
        "Fn::If/2": 100,
        "Fn::If, not a list": 100,
        "not a dict": 500,
        "Py27Dict": 1000,
    }.items():
        assert counts.get(label, 0) >= least, f"{label}: {counts}"


# ---------------------------------------------------------------------------------------------------------
# 2. A read equals a deepcopy

KEYS = [
    "get",
    "post",
    "put",
    "options",
    "parameters",
    "responses",
    "security",
    "x-amazon-apigateway-integration",
    "x-amazon-apigateway-authtype",
    "type",
    "name",
    "x-amazon-apigateway-authorizer",
    "in",
]
PATHS = [f"/p{i}" for i in range(14)] + ["/", "/{proxy+}", "/users/{id}"]


def value(rng: random.Random, depth: int) -> Any:
    r = rng.random()
    if depth <= 0 or r < 0.3:
        return atom(rng)
    if r < 0.55:
        return py27dict(rng, depth)
    if r < 0.75:
        d: dict[Any, Any] = {key(rng, k): value(rng, depth - 1) for k in rng.sample(KEYS, rng.randint(0, 4))}
        if rng.random() < 0.05:
            d[7] = "int key"
        return d
    if r < 0.93:
        return [value(rng, depth - 1) for _ in range(rng.randint(0, 3))]
    return opaque(rng, depth)


def plain_value(rng: random.Random, depth: int) -> Any:
    """Atoms, plain lists and plain dicts only: what an opaque object may hold here (TestKnownGaps)."""
    r = rng.random()
    if depth <= 0 or r < 0.5:
        return atom(rng)
    if r < 0.75:
        return {k: plain_value(rng, depth - 1) for k in rng.sample(KEYS, rng.randint(0, 3))}
    return [plain_value(rng, depth - 1) for _ in range(rng.randint(0, 3))]


def opaque(rng: random.Random, depth: int) -> Any:
    """An object py27dict keeps opaque, holding no Py27Dict."""
    return rng.choice(
        [
            lambda: OrderedDict(a=plain_value(rng, depth - 1)),
            lambda: ListSub([plain_value(rng, depth - 1)]),
            lambda: (1, "t"),
            lambda: Obj(plain_value(rng, depth - 1)),
        ]
    )()


def py27dict(rng: random.Random, depth: int) -> Py27Dict:
    """A Py27Dict with keys that collide in the 8-slot table, and deletes: its deepcopy may reorder it."""
    d = Py27Dict()
    for k in rng.sample(KEYS, rng.randint(0, 8)):
        d[key(rng, k)] = value(rng, depth - 1)
    for _ in range(rng.randint(0, 2)):
        keys = list(d.keys())
        if keys:
            del d[rng.choice(keys)]
    return d


def item(rng: random.Random) -> Any:
    r = rng.random()
    if r < 0.6:
        return py27dict(rng, 3)
    if r < 0.75:
        return {k: value(rng, 2) for k in rng.sample(KEYS, rng.randint(0, 3))}
    if r < 0.85:
        return {"Fn::If": ["C", py27dict(rng, 2), {"Ref": "AWS::NoValue"}]}
    return value(rng, 2)


def build(seed: int, what: str) -> Any:
    """The same objects for the same seed: each twin gets its own, built alike."""
    rng = random.Random(seed)
    return {"item": item, "value": lambda r: value(r, 2), "plain": lambda r: plain_value(r, 2)}[what](rng)


MODELLED = (dict, Py27Dict, list)


def make_doc(seed: int) -> Py27Dict:
    rng = random.Random(seed)
    doc = Py27Dict()
    doc["swagger"] = "2.0"
    doc["pre"] = []  # before "paths" in storage order: deepcopy reaches it first
    doc["paths"] = Py27Dict()
    for k in rng.sample(PATHS, rng.randint(1, 12)):
        doc["paths"][key(rng, k)] = item(rng)
    for _ in range(rng.randint(0, 2)):
        keys = list(doc["paths"].keys())
        if len(keys) > 1:
            del doc["paths"][rng.choice(keys)]
    doc["post"] = value(rng, 2)
    return doc


def same(plain: Any, cow: Any, where: str) -> None:
    assert canon(plain) == canon(cow), where


class Twins:
    """A document with Py27Dict paths and the same document with CowDict paths, edited alike."""

    def __init__(self, seed: int) -> None:
        self.plain = make_doc(seed)
        self.cow = make_doc(seed)
        adopt_paths(self.cow)
        self.fallbacks = 0
        self.frozen_reads = 0

    def copy(self, times: int = 1) -> None:
        for _ in range(times):
            self.plain = copy.deepcopy(self.plain)
            self.cow = copy.deepcopy(self.cow)
        if type(self.cow["paths"]) is Py27Dict:
            # the CowDict gave up (shared containers): copied as a Py27Dict. Adopt it again.
            self.fallbacks += 1
            adopt_paths(self.cow)
        assert type(self.cow["paths"]) is Paths

    def read(self, k: Any) -> tuple[Any, Any]:
        paths = self.cow["paths"]
        if dict.__getitem__(paths, k) is LAZY:
            self.frozen_reads += 1
        return self.plain["paths"][k], paths[k]


def locate(rng: random.Random, plain: Any, cow: Any) -> tuple[Any, Any]:
    """A random container inside a path item, the same one in each twin (decided on the plain one)."""
    while True:
        if type(plain) not in MODELLED:  # never into an opaque object's contents (TestKnownGaps)
            return plain, cow
        if isinstance(plain, dict):
            subs = [k for k in plain if type(plain[k]) in (*MODELLED, OrderedDict, ListSub)]
        else:
            subs = [i for i, v in enumerate(plain) if type(v) in (*MODELLED, OrderedDict, ListSub)]
        if not subs or rng.random() < 0.4:
            return plain, cow
        k = rng.choice(subs)
        plain, cow = plain[k], cow[k]


def step(rng: random.Random, tw: Twins, where: str) -> str:
    """One random operation on both twins."""
    op = rng.choices(
        ["copy", "copy2", "read", "write", "delete", "pop", "setdefault", "update", "inner", "wrap", "share"],
        [24, 4, 15, 10, 6, 4, 4, 4, 16, 4, 4],
    )[0]
    keys = list(tw.plain["paths"].keys())
    assert keys == list(tw.cow["paths"].keys()), where
    seed = rng.randrange(1 << 30)
    if op in ("copy", "copy2"):
        tw.copy(1 if op == "copy" else 2)
    elif op == "read" and keys:
        p, n = tw.read(rng.choice(keys))
        same(p, n, f"{where}: read")
    elif op == "write":
        k = rng.choice([*keys, rng.choice(PATHS)])
        tw.plain["paths"][k] = build(seed, "item")
        tw.cow["paths"][k] = build(seed, "item")
    elif op == "delete" and len(keys) > 1:
        k = rng.choice(keys)
        del tw.plain["paths"][k]
        del tw.cow["paths"][k]
    elif op == "pop":
        k = rng.choice([*keys, "/missing"])
        p, n = tw.plain["paths"].pop(k, None), tw.cow["paths"].pop(k, None)
        same(p, n, f"{where}: pop")
    elif op == "setdefault":
        k = rng.choice(PATHS)
        for doc in (tw.plain, tw.cow):
            got = doc["paths"].setdefault(k, Py27Dict())
            if isinstance(got, dict):
                got["post"] = build(seed, "value" if type(got) in MODELLED else "plain")
    elif op == "update":
        ks = rng.sample(PATHS, 2)
        for doc in (tw.plain, tw.cow):
            doc["paths"].update({ks[0]: build(seed, "item"), ks[1]: build(seed + 1, "item")})
    elif op == "inner" and keys:
        p, n = tw.read(rng.choice(keys))
        p, n = locate(rng, p, n)
        what = "value" if type(p) in MODELLED else "plain"
        if isinstance(p, dict):
            k = rng.choice(list(p.keys()) + KEYS) if p else rng.choice(KEYS)
            if k in p and rng.random() < 0.4:
                del p[k]
                del n[k]
            else:
                p[k] = build(seed, what)
                n[k] = build(seed, what)
        elif isinstance(p, list):
            if p and rng.random() < 0.3:
                p.pop()
                n.pop()
            else:
                p.append(build(seed, what))
                n.append(build(seed, what))
    elif op == "wrap" and keys:
        k = rng.choice(keys)
        for doc in (tw.plain, tw.cow):
            doc["paths"][k] = {"Fn::If": ["C", doc["paths"][k], {"Ref": "AWS::NoValue"}]}
    elif op == "share" and keys:
        # One new plain container (or Py27Dict) in two places, the same in each twin: two items, one item
        # twice, or one item and "pre" (which deepcopy reaches before "paths").
        a, b = rng.choice(keys), rng.choice(keys)
        kind = rng.choice(["list", "dict", "Py27Dict", "Py27Dict of atoms"])
        to_pre = rng.random() < 0.3
        for doc in (tw.plain, tw.cow):
            shared = {
                "list": lambda: [1, {"z": 2}],
                "dict": lambda: {"z": [3]},
                "Py27Dict": lambda: Py27Dict({"z": [4]}),
                "Py27Dict of atoms": lambda: Py27Dict({"z": 5, "in": Py27UniStr("u")}),
            }[kind]()
            pa, pb = doc["paths"][a], doc["paths"][b]
            if to_pre:
                doc["pre"] = shared
                pb = None
            if type(pa) in MODELLED[:2]:
                pa["s1"] = shared
            if type(pb) in MODELLED[:2]:
                pb["s2"] = shared
    else:
        return "skip"
    # Compare what a deepcopy of each twin holds, read in full (the twins themselves stay as they are).
    same(copy.deepcopy(tw.plain), copy.deepcopy(tw.cow), f"{where}: after {op}")
    return op


def test_random_sequences() -> None:
    base, sequences, steps = 2045, 2000, 10
    counts = {"sequences": 0, "fallbacks": 0, "frozen reads": 0}
    FLAVOR.reset_counters()
    for s in range(sequences):
        seed = base * 100_000 + s
        rng = random.Random(seed)
        tw = Twins(seed)
        same(tw.plain, tw.cow, f"seed {seed}: adopted")
        for i in range(steps):
            op = step(rng, tw, f"seed {seed} step {i}")
            counts[op] = counts.get(op, 0) + 1
        same(tw.plain, tw.cow, f"seed {seed}: end")  # the twins themselves, read in full
        counts["sequences"] += 1
        counts["fallbacks"] += tw.fallbacks
        counts["frozen reads"] += tw.frozen_reads
    native = FLAVOR.counters()
    assert counts["sequences"] == sequences
    for label, least in {
        "copy": 3000,
        "read": 2000,
        "inner": 2000,
        "write": 1500,
        "share": 600,
        "fallbacks": 300,
        "frozen reads": 2500,
    }.items():
        assert counts.get(label, 0) >= least, f"{label}: {counts}"
    assert native["reads"] >= counts["frozen reads"]  # plus the reads canon() makes
    assert native["fallbacks"] >= counts["fallbacks"]
    assert native["rederived"] > 0


class TestKnownGaps:
    """What copy.deepcopy does and a read of a frozen item does not. Each test states the deepcopy
    behaviour and is a strict expected failure until CowDict matches it; the random sequences above stay
    out of these cases.

    G1. A plain container shared between an item and a part of the document deepcopy reaches after the
        CowDict is no longer shared in the copy: the copy checks the memo for containers copied before,
        and cannot register the ones it freezes.
    G2. An object py27dict keeps opaque (anything but exact dict, list, the flavor's dict type with atom
        str/int keys, and atoms) is deep-copied on its own at the freeze and at each read, so its sharing
        with anything else is lost.
    G3. A flavor dict inside an opaque object is re-added twice (freeze and read) where a deepcopy re-adds
        it once, so a table that a re-add reorders comes out in another order.
    """

    @staticmethod
    def docs(make: Any) -> tuple[Any, Any]:
        plain, cow = make(), make()
        adopt_paths(cow)
        return copy.deepcopy(plain), copy.deepcopy(cow)

    @pytest.mark.xfail(strict=True, reason="G3")
    def test_py27dict_inside_an_opaque_object_keeps_deepcopys_table(self) -> None:
        def make() -> Py27Dict:
            d = Py27Dict()  # 3 keys with home slot 5, past two dummies: a re-add reorders them
            for k in ["get", "in", "responses", "name", "options"]:
                d[k] = k
            del d["get"]
            del d["in"]
            doc = Py27Dict()
            doc["paths"] = Py27Dict({"/a": {"x": ListSub([d])}})
            return doc

        plain, cow = self.docs(make)
        assert table(cow["paths"]["/a"]["x"][0].keylist) == table(plain["paths"]["/a"]["x"][0].keylist)

    @pytest.mark.xfail(strict=True, reason="G1")
    def test_shared_with_a_part_copied_after_paths(self) -> None:
        def make() -> Py27Dict:
            doc = Py27Dict()
            shared = [1]
            doc["paths"] = Py27Dict({"/a": {"s": shared}, "/b": {}})
            doc["after"] = shared  # deepcopy reaches it after "paths": not in the memo yet
            return doc

        plain, cow = self.docs(make)
        assert plain["paths"]["/a"]["s"] is plain["after"]
        assert cow["paths"]["/a"]["s"] is cow["after"]

    @pytest.mark.xfail(strict=True, reason="G2")
    def test_opaque_object_shared_by_two_items(self) -> None:
        def make() -> Py27Dict:
            doc = Py27Dict()
            shared = OrderedDict(x=1)
            doc["paths"] = Py27Dict({"/a": {"o": shared}, "/b": {"o": shared}})
            return doc

        plain, cow = self.docs(make)
        assert plain["paths"]["/a"]["o"] is plain["paths"]["/b"]["o"]
        assert cow["paths"]["/a"]["o"] is cow["paths"]["/b"]["o"]

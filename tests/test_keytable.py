"""KeyTable and py27_hash against the reference Py27Keys, slot for slot."""

import ctypes
import random

import pytest
from py27dict import Flavor, KeyTable, py27_hash
from reference import FLAVOR, Py27Dict, Py27Keys, Py27LongInt, Py27UniStr, hash27

NAMES = [f"k{i}" for i in range(40)] + ["type", "in", "name", "get", "post", "", "\u00e9", "\U0001f600"]
KEYS = [*NAMES, *(Py27UniStr(n) for n in NAMES[:10]), 0, 1, -1, 7, 2**63, -(2**70), Py27LongInt(2**70), True]


def ref_slots(keys: Py27Keys) -> list[tuple[int, object]]:
    return [(i, None if v is Py27Keys.DUMMY else v) for i, v in sorted(keys.keyorder.items())]


def native_slots(t: KeyTable) -> list[tuple[int, object]]:
    return t.slots()


def same_types(a: list[tuple[int, object]], b: list[tuple[int, object]]) -> bool:
    return [type(v) for _, v in a] == [type(v) for _, v in b]


# "p\u0790\U0004f7bc": its 64-bit hash ends in 32 one bits, so its C long is -1 on Windows.
@pytest.mark.parametrize(
    "key",
    [
        *["", "a", "get", "/p1", "\u00e9t\u00e9", "\U0001f600x", "\ud800a", "p\u0790\U0004f7bc"],
        *[0, 1, -1, -2, 2**31, -(2**31) - 1, 2**61 - 1, 2**70, True],
    ],
)
def test_hash_matches_py27hash(key: object) -> None:
    assert py27_hash(key) == ctypes.c_size_t(hash27(key)).value  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("key", "wide", "narrow"),
    [
        ("get", 13143490727865502791, 118508615),
        ("a", 12416037344, -468864544),
        ("p\u0790\U0004f7bc", 3008991114767106047, -1),
    ],
)
def test_str_hash_follows_the_c_long_width(key: str, wide: int, narrow: int) -> None:
    """py27hash returns a str hash as ctypes.c_long: 64 bits on Linux and macOS, 32 on Windows."""
    want = wide if ctypes.sizeof(ctypes.c_long) == 8 else narrow
    assert py27_hash(key) == ctypes.c_size_t(want).value


def test_hash_refuses_other_types() -> None:
    for bad in (1.5, b"x", None, ("a",)):
        with pytest.raises(TypeError):
            py27_hash(bad)  # type: ignore[arg-type]


def test_random_edits_match_py27keys() -> None:
    rng = random.Random(27)
    for _ in range(400):
        ref, nat = Py27Keys(), KeyTable()
        present: list[object] = []
        for _ in range(rng.randrange(1, 90)):
            op = rng.random()
            if op < 0.6 or not present:
                k = rng.choice(KEYS)
                ref.add(k)
                nat.add(k)
                present.append(k)
            elif op < 0.85:
                k = rng.choice(present)
                ref.remove(k)
                nat.remove(k)
                present = [p for p in present if p != k]
            else:
                ks = rng.sample(KEYS, rng.randrange(0, 12))
                ref.merge(ks)
                nat.merge(ks)
                present += ks
            assert native_slots(nat) == ref_slots(ref)
            assert (nat.size, nat.fill, nat.mask) == (ref.size, ref.fill, ref.mask)
            assert same_types(native_slots(nat), ref_slots(ref))
        assert nat.keys() == ref.keys()
        assert len(nat) == len(ref.keys())
        for k in KEYS[:20]:
            assert (k in nat) == (k in ref.keys())
        # a re-add is what Py27Keys.__deepcopy__ builds
        r = nat.readd()
        want = Py27Keys()
        for k in ref.keys():
            want.add(k)
        assert native_slots(r) == ref_slots(want)
        assert r.same(r.readd()) == (ref_slots(want) == ref_slots(_readd(want)))


def _readd(keys: Py27Keys) -> Py27Keys:
    out = Py27Keys()
    for k in keys.keys():
        out.add(k)
    return out


def test_large_tables_double() -> None:
    ref, nat = Py27Keys(), KeyTable()
    for i in range(60_000):
        ref.add(f"/p{i}")
        nat.add(f"/p{i}")
    assert (nat.size, nat.fill, nat.mask) == (ref.size, ref.fill, ref.mask)
    assert nat.keys() == ref.keys()


def test_flavor_reads_and_builds_tables() -> None:
    d = Py27Dict()
    for k in ["x-amazon-apigateway-authtype", "type", "name", "x-amazon-apigateway-authorizer", "in"]:
        d[Py27UniStr(k)] = 1
    del d["type"]
    t = FLAVOR.read_table(d.keylist)
    assert t is not None
    assert t.slots() == ref_slots(d.keylist)
    back = FLAVOR.make_table(t)
    assert type(back) is Py27Keys
    assert back.keyorder == d.keylist.keyorder
    assert back.keyorder[4] is Py27Keys.DUMMY
    assert (back.size, back.fill, back.mask) == (d.keylist.size, d.keylist.fill, d.keylist.mask)


def test_flavor_refuses_tables_it_cannot_hold() -> None:
    keys = Py27Keys()
    keys.add("a")
    keys.add(1.5)  # not a str or int
    assert FLAVOR.read_table(keys) is None
    keys = Py27Keys()
    keys.add(("t",))
    assert FLAVOR.read_table(keys) is None
    not_atom = type("S", (str,), {})("a")  # a str subclass that is not a registered atom
    keys = Py27Keys()
    keys.add(not_atom)
    assert FLAVOR.read_table(keys) is None
    keys = Py27Keys()
    keys.add("a")
    keys.size = 5  # corrupt
    assert FLAVOR.read_table(keys) is None
    keys = Py27Keys()
    keys.mask = 2**40 - 1  # corrupt: refused before any allocation
    assert FLAVOR.read_table(keys) is None
    assert FLAVOR.read_table({}) is None


def test_flavor_arguments() -> None:
    with pytest.raises(TypeError):
        Flavor(list, Py27Keys)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="dummy"):
        Flavor(Py27Dict, object)
    with pytest.raises(TypeError):
        Flavor(Py27Dict, Py27Keys, atoms=[1])  # type: ignore[list-item]
    f = Flavor(Py27Dict, Py27Keys, dummy=Py27Keys.DUMMY, keys_attr="keylist", atoms=[Py27UniStr])
    assert f.dict_type is Py27Dict and f.keys_type is Py27Keys and f.dummy is Py27Keys.DUMMY
    assert f.keys_attr == "keylist" and f.atoms == (Py27UniStr,)
    assert f.is_atom(Py27UniStr("x")) and f.is_atom(None) and not f.is_atom(Py27LongInt(1))
    assert "Py27Dict" in repr(f)


def test_keytable_refuses_unhashable_keys() -> None:
    t = KeyTable()
    with pytest.raises(TypeError):
        t.add(1.5)  # type: ignore[arg-type]
    t.remove(1.5)  # not there: nothing changes
    assert 1.5 not in t
    assert repr(KeyTable(["a"])) == "KeyTable(['a'])"

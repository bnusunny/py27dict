"""CowDict behaves like the Py27Dict it stands for, through every copy and edit (aws-sam-translator r45's
NativePaths and r46's CowPaths tests, on the reference flavor)."""

import copy
import json
from typing import Any

import pytest
from helpers import canon
from py27dict import LAZY, CowDict
from reference import FLAVOR, Paths, Py27Dict, Py27LongInt, Py27UniStr, adopt_paths


def reordering_dict() -> Py27Dict:
    """A 5-key Py27Dict whose deepcopy has a different key order."""
    d = Py27Dict()
    for k in ["x-amazon-apigateway-authtype", "type", "name", "x-amazon-apigateway-authorizer", "in"]:
        d[k] = k
    return d


def api_doc() -> Py27Dict:
    doc = Py27Dict()
    doc["swagger"] = "2.0"
    doc["paths"] = Py27Dict()
    doc["paths"]["/a"] = Py27Dict()
    doc["paths"]["/a"]["get"] = reordering_dict()
    doc["paths"]["/b"] = {"plain": [1, Py27UniStr("u"), None, {"x": True}], "n": Py27LongInt(2**70)}
    doc["list"] = [reordering_dict(), [], 1.5]
    return doc


def pair() -> tuple[Any, Any]:
    plain, cow = api_doc(), api_doc()
    adopt_paths(cow)
    return plain, cow


def edit(doc: Any, step: int) -> None:
    paths = doc["paths"]
    if step == 0:
        paths["/a"]["get"]["new"] = Py27Dict()
    elif step == 1:
        paths["/c"] = Py27Dict({Py27UniStr("x"): [1, 2]})
    elif step == 2:
        del paths["/b"]
    elif step == 3:
        paths["/b"] = {"again": True}
    elif step == 4:
        paths.setdefault("/d", Py27Dict())["post"] = reordering_dict()
    elif step == 5:
        paths.pop("/c")
    elif step == 6:
        paths["/a"] = {"Fn::If": ["C", paths["/a"], {"Ref": "AWS::NoValue"}]}


def all_lazy(paths: Any) -> bool:
    return all(dict.__getitem__(paths, k) is LAZY for k in dict.keys(paths))


def test_adopt() -> None:
    plain, cow = pair()
    assert type(cow["paths"]) is Paths
    assert isinstance(cow["paths"], Py27Dict)
    assert canon(plain) == canon(cow)
    # what cannot be adopted stays as it is
    other = Py27Dict({"a": 1})
    other.extra = 1  # type: ignore[attr-defined]
    assert Paths.adopt(other) is other
    assert Paths.adopt({"a": 1}) == {"a": 1}
    bad_key = Py27Dict({1.5: 1})
    assert Paths.adopt(bad_key) is bad_key


def test_copies_and_edits_match_py27dict() -> None:
    plain, cow = pair()
    for step in range(7):
        plain, cow = copy.deepcopy(plain), copy.deepcopy(cow)
        assert type(cow["paths"]) is Paths
        assert canon(plain) == canon(cow), step
        edit(plain, step)
        edit(cow, step)
        assert canon(plain) == canon(cow), step
        # copies of copies, nothing read in between
        plain, cow = copy.deepcopy(copy.deepcopy(plain)), copy.deepcopy(copy.deepcopy(cow))
        assert canon(plain) == canon(cow), step


def test_unread_items_are_shared_and_read_ones_are_fresh() -> None:
    _, cow = pair()
    c = copy.deepcopy(cow)
    d = copy.deepcopy(c)
    assert all_lazy(c["paths"]) and all_lazy(d["paths"])
    eid = c["paths"]._store.entry_id("/b")
    assert eid is not None
    assert eid == d["paths"]._store.entry_id("/b")  # unread in c: shared
    b1 = c["paths"]["/b"]
    assert b1 is c["paths"]["/b"]  # one object once read
    assert b1 is not cow["paths"]["/b"]
    assert d["paths"]["/b"] is not b1
    c["paths"]["/b"]["plain"].append("changed")
    assert len(d["paths"]["/b"]["plain"]) == 4
    assert len(copy.deepcopy(d)["paths"]["/b"]["plain"]) == 4
    # a read item in the source is frozen into the copy, not shared with it
    e = copy.deepcopy(c)
    c["paths"]["/b"]["plain"].append("again")
    assert len(e["paths"]["/b"]["plain"]) == 5


def test_counters_count_reads_and_copies() -> None:
    _, cow = pair()
    FLAVOR.reset_counters()
    c = copy.deepcopy(cow)  # freezes both (adopted items are real objects)
    d = copy.deepcopy(c)  # nothing read: shares; "/a" holds a reordering table, so it is rederived
    d["paths"]["/b"]
    n = FLAVOR.counters()
    assert n["copies"] == 2
    assert n["frozen"] == 2
    assert n["reads"] == 1
    assert n["rederived"] == 1  # "/a": its deep copy re-adds the reordering table
    assert n["shared_copies"] == 0
    e = copy.deepcopy(copy.deepcopy(Paths({"/x": {"a": [1]}})))
    assert FLAVOR.counters()["shared_copies"] == 1
    assert e["/x"] == {"a": [1]}


def test_keys_to_check() -> None:
    doc = Py27Dict()
    doc["paths"] = Py27Dict()
    p = doc["paths"]
    p["/ok"] = Py27Dict()
    p["/str"] = "not a dict"
    p["/if-ok"] = {"Fn::If": ["C", Py27Dict(), {"Ref": "AWS::NoValue"}]}
    p["/if-bad"] = {"Fn::If": ["C", "x", {"Ref": "AWS::NoValue"}]}
    p["/if-not-list"] = {"Fn::If": "x"}
    adopt_paths(doc)
    calls: list[Any] = []

    def passes(item: Any) -> bool:
        calls.append(item)
        if not isinstance(item, dict):
            return False
        cond = item.get("Fn::If")
        if cond is None:
            return True
        return isinstance(cond, list) and all(isinstance(b, dict) for b in cond[1:])

    c = copy.deepcopy(doc)
    want = [k for k in c["paths"] if k not in ("/ok", "/if-ok")]
    assert c["paths"].keys_to_check(passes) == want
    assert len(calls) == 5
    assert all_lazy(c["paths"])  # the predicate saw fresh objects; the items stay frozen
    # the verdicts are cached on the frozen items, which copies share
    d = copy.deepcopy(c)
    assert d["paths"].keys_to_check(passes) == want
    assert c["paths"].keys_to_check(passes) == want
    assert len(calls) == 5
    c["paths"]["/ok"]  # read: the check must see it again
    assert "/ok" in c["paths"].keys_to_check(passes)
    assert "/ok" not in d["paths"].keys_to_check(passes)
    # a copy that freezes the read item rebuilds its list: the refused items stay reported without being
    # asked again, and only the newly frozen "/ok" is asked about
    e = copy.deepcopy(c)
    assert e["paths"].keys_to_check(passes) == [k for k in e["paths"] if k not in ("/ok", "/if-ok")]
    assert len(calls) == 6
    # another predicate object is asked again
    assert d["paths"].keys_to_check(lambda item: True) == []
    # an exception propagates, and nothing is cached
    e = copy.deepcopy(copy.deepcopy(Paths({"/x": {}})))

    def boom(item: Any) -> bool:
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        e.keys_to_check(boom)
    assert e.keys_to_check(passes) == []


def test_shared_plain_containers_fall_back_to_a_deepcopy() -> None:
    plain, cow = pair()
    for doc in (plain, cow):
        shared = [Py27LongInt(2**70)]
        doc["paths"]["/a"]["get"]["s"] = shared
        doc["paths"]["/b"]["s"] = shared
    FLAVOR.reset_counters()
    plain, cow = copy.deepcopy(plain), copy.deepcopy(cow)
    assert FLAVOR.counters()["fallbacks"] == 1
    assert type(cow["paths"]) is Py27Dict
    assert cow["paths"]["/a"]["get"]["s"] is cow["paths"]["/b"]["s"]
    assert plain["paths"]["/a"]["get"]["s"] is plain["paths"]["/b"]["s"]
    assert canon(plain) == canon(cow)


def test_shared_py27dicts_fall_back_to_a_deepcopy() -> None:
    # copy.deepcopy memoizes what Py27Dict.__deepcopy__ returns: a Py27Dict in two items, or in an item
    # and a part of the document copied before "paths", stays shared, even with no plain container inside
    # it to make the copy fall back (aws-sam-translator r45 c50212b1).
    for where in ("items", "before"):
        plain, cow = pair()
        for doc in (plain, cow):
            shared = Py27Dict({"Fn::Sub": "a,b", "n": Py27LongInt(2**70)})
            doc["paths"]["/a"]["get"]["s"] = shared
            if where == "items":
                doc["paths"]["/b"]["s"] = shared
            else:
                doc["swagger"] = shared  # before "paths" in storage order
        plain, cow = copy.deepcopy(plain), copy.deepcopy(cow)

        def other(d: Any, where: str = where) -> Any:
            return d["paths"]["/b"]["s"] if where == "items" else d["swagger"]

        assert plain["paths"]["/a"]["get"]["s"] is other(plain), where
        assert cow["paths"]["/a"]["get"]["s"] is other(cow), where
        assert canon(plain) == canon(cow), where


def test_container_already_in_the_memo_falls_back() -> None:
    docs = []
    for _ in range(2):
        shared = [1]
        doc = Py27Dict()
        doc["info"] = [shared]  # copied before "paths" (storage order)
        doc["paths"] = Py27Dict()
        doc["paths"]["/b"] = {"s": shared}
        doc["paths"]["/c"] = {}
        docs.append(doc)
    plain, cow = docs
    adopt_paths(cow)
    assert list(dict.keys(cow)) == ["info", "paths"]
    plain, cow = copy.deepcopy(plain), copy.deepcopy(cow)
    assert cow["info"][0] is cow["paths"]["/b"]["s"]
    assert plain["info"][0] is plain["paths"]["/b"]["s"]
    assert canon(plain) == canon(cow)


def test_serialization() -> None:
    plain, cow = pair()
    cow, plain = copy.deepcopy(cow), copy.deepcopy(plain)
    assert str(plain) == str(cow)
    assert repr(plain["paths"]) == repr(cow["paths"])
    assert json.dumps(plain) == json.dumps(cow)
    assert plain == cow
    assert cow["paths"] == plain["paths"]
    assert len(cow["paths"]) == 2
    assert "/a" in cow["paths"]
    assert cow["paths"].get("/zz", 7) == 7


def test_mapping_methods_match_py27dict() -> None:
    plain, cow = pair()
    plain, cow = copy.deepcopy(plain)["paths"], copy.deepcopy(cow)["paths"]
    assert cow.keys() == plain.keys()
    assert list(cow) == list(plain)
    assert canon(cow.values()) == canon(plain.values())
    assert canon(cow.items()) == canon(plain.items())
    for d in (plain, cow):
        d.update({"/u": 1, "/v": 2}, w=3)
        d.update([("/x", 4)])
    assert canon(cow) == canon(plain)
    assert cow.popitem() == plain.popitem()
    assert cow.pop("/missing", 5) == plain.pop("/missing", 5) == 5
    assert canon(cow.copy()) == canon(plain.copy())
    assert type(cow.copy()) is Py27Dict
    cow.clear()
    plain.clear()
    assert canon(cow) == canon(plain)
    assert cow.popitem() is None


def test_keys_the_table_cannot_hold_are_refused() -> None:
    p = Paths({"/a": 1})
    with pytest.raises(TypeError, match="str or int"):
        p[1.5] = 2
    assert dict(p) == {"/a": 1} and p.keys() == ["/a"]
    with pytest.raises(TypeError):
        p.update({"/b": 1, (1,): 2})
    assert p.keys() == ["/a"]  # nothing merged


def test_int_and_unistr_keys() -> None:
    plain, cow = Py27Dict(), Paths()
    for d in (plain, cow):
        for k in [Py27UniStr("/u"), 3, Py27LongInt(2**70), True, "/s"]:
            d[k] = [k]
    doc_p, doc_c = Py27Dict({"paths": plain}), Py27Dict({"paths": cow})
    assert canon(copy.deepcopy(doc_p)) == canon(copy.deepcopy(doc_c))
    assert cow.keys() == plain.keys()


def test_cowdict_needs_a_flavor() -> None:
    with pytest.raises(AttributeError):
        CowDict()

"""Tools that walk a module's globals or a public class's members never meet LAZY.

LAZY raises on any use but `is`, so it must not be a global of any py27dict module, or an attribute of a
public class: pydoc, help() and inspect.getmembers() call isinstance() and repr() on what they find, and so
do API scans such as aws-sam-translator's bin/public_interface.py. `py27dict.LAZY` still works (0.1.0 had
it as a module global), through the package's module `__getattr__`.
"""

import importlib
import inspect
import io
import pkgutil
import pydoc
from types import ModuleType

import py27dict
import pytest
from py27dict import Lazy

MODULES = [py27dict] + [importlib.import_module(m.name) for m in pkgutil.walk_packages(py27dict.__path__, "py27dict.")]
IDS = [m.__name__ for m in MODULES]
PUBLIC = [getattr(py27dict, name) for name in py27dict.__all__ if name != "__version__"]


class Unrelated:
    """isinstance() against a class the value is not an instance of falls back to `value.__class__`."""


def test_every_module_is_found() -> None:
    assert {"py27dict", "py27dict._cow", "py27dict._native"} <= set(IDS)


@pytest.mark.parametrize("module", MODULES, ids=IDS)
def test_pydoc_renders_the_module(module: ModuleType) -> None:
    text = pydoc.render_doc(module, renderer=pydoc.plaintext)
    assert module.__name__ in text
    assert module.__name__ in pydoc.html.document(module)


def test_help() -> None:
    out = io.StringIO()
    helper = pydoc.Helper(input=io.StringIO(), output=out)
    helper.help(py27dict)
    for obj in PUBLIC:
        helper.help(obj)
    text = out.getvalue()
    assert "Help on package py27dict" in text
    assert "class CowDict" in text
    assert "class Lazy" in text


@pytest.mark.parametrize("module", MODULES, ids=IDS)
def test_dir_and_getmembers(module: ModuleType) -> None:
    assert "LAZY" not in dir(module)
    names = [name for name, _ in inspect.getmembers(module)]
    assert names == sorted(dir(module))
    for predicate in (inspect.isclass, inspect.isfunction, inspect.isroutine, inspect.ismodule):
        inspect.getmembers(module, predicate)
    # aws-sam-translator's bin/public_interface.py predicate
    inspect.getmembers(module, lambda obj: inspect.ismethod(obj) or inspect.isfunction(obj))


@pytest.mark.parametrize("module", MODULES, ids=IDS)
def test_isinstance_scan_of_the_globals(module: ModuleType) -> None:
    for name, value in vars(module).items():
        assert not isinstance(value, (Unrelated, Lazy)), name
        assert type(value) is not Lazy, name


@pytest.mark.parametrize("cls", [obj for obj in PUBLIC if inspect.isclass(obj)], ids=lambda c: c.__name__)
def test_public_classes_hold_no_lazy(cls: type) -> None:
    for name, value in inspect.getmembers(cls):
        assert not isinstance(value, Unrelated), name


def test_lazy_is_still_reachable() -> None:
    from py27dict import LAZY

    assert py27dict.LAZY is LAZY
    assert type(LAZY) is Lazy
    assert "LAZY" not in vars(py27dict)
    assert "LAZY" not in py27dict.__all__
    with pytest.raises(AttributeError, match="has no attribute 'NOPE'"):
        py27dict.NOPE
    assert not hasattr(py27dict, "NOPE")

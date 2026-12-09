//! `Flavor`: the Python types one Python-2.7-ordered dict implementation is made of (its dict type, its
//! key-table type, the leaf types `copy.deepcopy` returns as they are), registered once, so this module
//! can read and build them without importing the package that defines them.

use std::ptr::addr_of_mut;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::Arc;

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple, PyType};
use pyo3::{ffi, intern};

use crate::keys::{make_key, Key};
use crate::table::Table;

/// How deep the native walks (freeze, materialize, deepcopy) go before handing the rest to
/// `copy.deepcopy` (or giving up on freezing): well inside the C stack of any thread.
pub const MAX_DEPTH: u32 = 400;

pub fn tp(o: &Bound<'_, PyAny>) -> *mut ffi::PyTypeObject {
    unsafe { ffi::Py_TYPE(o.as_ptr()) }
}

fn tp_of(t: &Py<PyType>) -> *mut ffi::PyTypeObject {
    t.as_ptr() as *mut ffi::PyTypeObject
}

pub fn is_exact_list(o: &Bound<'_, PyAny>) -> bool {
    tp(o) == addr_of_mut!(ffi::PyList_Type)
}

pub fn is_exact_dict(o: &Bound<'_, PyAny>) -> bool {
    tp(o) == addr_of_mut!(ffi::PyDict_Type)
}

macro_rules! counters {
    ($($name:ident: $doc:literal),* $(,)?) => {
        #[derive(Default)]
        pub struct Counters { $(#[doc = $doc] pub $name: AtomicU64,)* }
        impl Counters {
            fn items(&self) -> Vec<(&'static str, u64)> {
                vec![$((stringify!($name), self.$name.load(Relaxed)),)*]
            }
            fn reset(&self) { $(self.$name.store(0, Relaxed);)* }
        }
    };
}

counters! {
    reads: "frozen items materialized for a read (`CowDict.__getitem__`)",
    check_reads: "frozen items materialized for a `keys_to_check` predicate",
    checks: "predicate calls",
    copies: "`CowDict` deep copies",
    shared_copies: "deep copies that shared every frozen item in O(1) (nothing read since the last)",
    fallbacks: "deep copies that fell back to a whole deep copy (shared or memoized containers)",
    frozen: "items frozen",
    rederived: "frozen items whose deep copy is not themselves, rebuilt natively at a copy",
    deepcopies: "`Flavor.deepcopy` calls",
}

pub fn bump(c: &AtomicU64, n: u64) {
    c.fetch_add(n, Relaxed);
}

/// The types of one Python 2.7 dict implementation, such as aws-sam-translator's
/// `Py27Dict`/`Py27Keys`/`Py27UniStr`/`Py27LongInt` (or py27hash's).
///
/// The contract the registered types must keep (what `copy.deepcopy` does with them, which this module
/// reproduces natively):
///
/// - `dict_type` is a dict subclass whose instances keep their key table in the one instance attribute
///   `keys_attr`, and whose `__deepcopy__` builds `cls.__new__(cls)`, deep-copies each instance
///   attribute in `__dict__` order, then each storage item in storage order (key, then value) and
///   writes it past `__setitem__`. An instance with any other attribute is left to `copy.deepcopy`.
/// - `keys_type` instances hold `keyorder` (a dict of slot index to key, or to `dummy` for a deleted
///   key), `size`, `fill` and `mask`, as py27hash's key list does; `keys_type()` builds an empty one;
///   its `__deepcopy__` re-adds the keys one by one in iteration order.
/// - `atoms` are types (by exact type) that `copy.deepcopy` returns unchanged, besides str, int,
///   float, bool and None. A str or int subclass among them may be a key; it must hash and compare as
///   its base type.
#[pyclass(module = "py27dict._native", frozen)]
pub struct Flavor {
    dict_type: Py<PyType>,
    keys_type: Py<PyType>,
    keys_attr: Py<PyString>,
    dummy: Py<PyAny>,
    atoms: Vec<Py<PyType>>,
    deepcopy_fn: Py<PyAny>,
    pub counters: Counters,
}

impl Flavor {
    /// An object `copy.deepcopy` returns as it is, by exact type.
    pub fn is_atom(&self, o: &Bound<'_, PyAny>) -> bool {
        let t = tp(o);
        t == addr_of_mut!(ffi::PyUnicode_Type)
            || t == addr_of_mut!(ffi::PyLong_Type)
            || t == addr_of_mut!(ffi::PyFloat_Type)
            || t == addr_of_mut!(ffi::PyBool_Type)
            || o.is_none()
            || self.atoms.iter().any(|a| t == tp_of(a))
    }

    pub fn is_dict_type(&self, o: &Bound<'_, PyAny>) -> bool {
        tp(o) == tp_of(&self.dict_type)
    }

    pub fn dict_type<'py>(&self, py: Python<'py>) -> &Bound<'py, PyType> {
        self.dict_type.bind(py)
    }

    pub fn keys_attr<'py>(&self, py: Python<'py>) -> &Bound<'py, PyString> {
        self.keys_attr.bind(py)
    }

    pub fn py_deepcopy<'py>(
        &self,
        o: &Bound<'py, PyAny>,
        memo: Option<&Bound<'py, PyDict>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let f = self.deepcopy_fn.bind(o.py());
        match memo {
            Some(m) => f.call1((o, m)),
            None => f.call1((o,)),
        }
    }

    /// A key usable in a frozen or native table: a str or int that is also an atom (so a deep copy of
    /// the table keeps the very key object).
    pub fn atom_key(&self, o: &Bound<'_, PyAny>) -> PyResult<Option<Arc<Key>>> {
        if !self.is_atom(o) {
            return Ok(None);
        }
        make_key(o)
    }

    /// The key table of an instance of `dict_type` whose only attribute is it, slot for slot; None when
    /// the instance has other attributes, the table is not exactly `keys_type`, or a key is not an atom
    /// str/int.
    pub fn table_of(&self, o: &Bound<'_, PyAny>) -> PyResult<Option<Table<Key>>> {
        let py = o.py();
        let attrs = o.getattr(intern!(py, "__dict__"))?;
        let attrs = attrs.cast::<PyDict>()?;
        if attrs.len() != 1 {
            return Ok(None);
        }
        let Some(kl) = attrs.get_item(self.keys_attr.bind(py))? else {
            return Ok(None);
        };
        self.read_keys(&kl)
    }

    /// A `keys_type` object as a table, slot for slot (None: see `table_of`).
    pub fn read_keys(&self, kl: &Bound<'_, PyAny>) -> PyResult<Option<Table<Key>>> {
        let py = kl.py();
        if tp(kl) != tp_of(&self.keys_type) {
            return Ok(None);
        }
        let mask: u64 = kl.getattr(intern!(py, "mask"))?.extract()?;
        let size: usize = kl.getattr(intern!(py, "size"))?.extract()?;
        let fill: usize = kl.getattr(intern!(py, "fill"))?.extract()?;
        let order = kl.getattr(intern!(py, "keyorder"))?;
        let Ok(order) = order.cast::<PyDict>() else {
            return Ok(None);
        };
        let dummy = self.dummy.bind(py);
        let mut entries = Vec::with_capacity(order.len());
        for (i, v) in order.iter() {
            let Ok(i) = i.extract::<u64>() else {
                return Ok(None);
            };
            if v.is(dummy) {
                entries.push((i, None));
            } else {
                match self.atom_key(&v)? {
                    Some(k) => entries.push((i, Some(k))),
                    None => return Ok(None),
                }
            }
        }
        let Some(len) = mask.checked_add(1) else {
            return Ok(None);
        };
        Ok(Table::from_parts(len, entries, size, fill))
    }

    /// A new `keys_type` object holding this very table.
    pub fn make_keys<'py>(&self, py: Python<'py>, t: &Table<Key>) -> PyResult<Bound<'py, PyAny>> {
        let k = self.keys_type.bind(py).call0()?;
        let order = PyDict::new(py);
        let dummy = self.dummy.bind(py);
        for (i, key) in t.entries() {
            match key {
                Some(key) => order.set_item(i, key.obj.bind(py))?,
                None => order.set_item(i, dummy)?,
            }
        }
        k.setattr(intern!(py, "keyorder"), order)?;
        k.setattr(intern!(py, "size"), t.size())?;
        k.setattr(intern!(py, "fill"), t.fill())?;
        k.setattr(intern!(py, "mask"), t.mask())?;
        Ok(k)
    }

    /// `copy.deepcopy(o, memo)`, natively for exact lists and dicts, `dict_type` instances (see the
    /// contract) and atoms; anything else, and anything deeper than MAX_DEPTH, through `copy.deepcopy`
    /// itself with the same memo.
    fn deepcopy_in<'py>(
        &self,
        o: &Bound<'py, PyAny>,
        memo: &Bound<'py, PyDict>,
        depth: u32,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = o.py();
        if self.is_atom(o) {
            return Ok(o.clone());
        }
        let id = o.as_ptr() as usize;
        if let Some(y) = memo.get_item(id)? {
            return Ok(y);
        }
        if depth >= MAX_DEPTH {
            return self.py_deepcopy(o, Some(memo));
        }
        if is_exact_list(o) {
            // copy._deepcopy_list: the new list goes into the memo before its items are copied
            let y = PyList::empty(py);
            memo.set_item(id, &y)?;
            for x in o.cast::<PyList>()?.iter() {
                y.append(self.deepcopy_in(&x, memo, depth + 1)?)?;
            }
            keep_alive(o, memo)?;
            return Ok(y.into_any());
        }
        if is_exact_dict(o) {
            // copy._deepcopy_dict: `y[deepcopy(key)] = deepcopy(value)` evaluates the value first
            let y = PyDict::new(py);
            memo.set_item(id, &y)?;
            for (k, v) in o.cast::<PyDict>()?.iter() {
                let v = self.deepcopy_in(&v, memo, depth + 1)?;
                let k = self.deepcopy_in(&k, memo, depth + 1)?;
                y.set_item(k, v)?;
            }
            keep_alive(o, memo)?;
            return Ok(y.into_any());
        }
        if self.is_dict_type(o) {
            let attrs = o.getattr(intern!(py, "__dict__"))?;
            let attrs = attrs.cast::<PyDict>()?;
            let kl = attrs.get_item(self.keys_attr.bind(py))?;
            let table = match (&kl, attrs.len()) {
                (Some(kl), 1) => self.read_keys(kl)?,
                _ => None,
            };
            if let (Some(kl), Some(table)) = (kl, table) {
                let cls = self.dict_type.bind(py);
                let result = cls.call_method1(intern!(py, "__new__"), (cls,))?;
                // the key table: deepcopy(keylist, memo), memoized like any object
                let kid = kl.as_ptr() as usize;
                let new_kl = match memo.get_item(kid)? {
                    Some(c) => c,
                    None => {
                        let c = self.make_keys(py, &table.readd())?;
                        memo.set_item(kid, &c)?;
                        keep_alive(&kl, memo)?;
                        c
                    }
                };
                result.setattr(self.keys_attr.bind(py), new_kl)?;
                // the storage, past __setitem__: key first, then value (argument order)
                for (k, v) in o.cast::<PyDict>()?.iter() {
                    let k = self.deepcopy_in(&k, memo, depth + 1)?;
                    let v = self.deepcopy_in(&v, memo, depth + 1)?;
                    set_storage(&result, &k, &v)?;
                }
                // copy.deepcopy memoizes what __deepcopy__ returned, after it returned
                memo.set_item(id, &result)?;
                keep_alive(o, memo)?;
                return Ok(result);
            }
        }
        self.py_deepcopy(o, Some(memo))
    }
}

/// `copy._keep_alive`: the memo keeps every copied original alive, so no id in it is reused.
fn keep_alive<'py>(o: &Bound<'py, PyAny>, memo: &Bound<'py, PyDict>) -> PyResult<()> {
    let mid = memo.as_ptr() as usize;
    match memo.get_item(mid)? {
        Some(l) => l.cast::<PyList>()?.append(o)?,
        None => memo.set_item(mid, PyList::new(o.py(), [o])?)?,
    }
    Ok(())
}

/// `dict.__setitem__(d, k, v)` on a dict subclass, past its own `__setitem__`.
pub fn set_storage(
    d: &Bound<'_, PyAny>,
    k: &Bound<'_, PyAny>,
    v: &Bound<'_, PyAny>,
) -> PyResult<()> {
    if unsafe { ffi::PyDict_SetItem(d.as_ptr(), k.as_ptr(), v.as_ptr()) } != 0 {
        return Err(PyErr::fetch(d.py()));
    }
    Ok(())
}

#[pymethods]
impl Flavor {
    #[new]
    #[pyo3(signature = (dict_type, keys_type, *, dummy=None, keys_attr="keylist", atoms=None))]
    fn new(
        py: Python<'_>,
        dict_type: Bound<'_, PyType>,
        keys_type: Bound<'_, PyType>,
        dummy: Option<Bound<'_, PyAny>>,
        keys_attr: &str,
        atoms: Option<Bound<'_, PyAny>>,
    ) -> PyResult<Self> {
        if !dict_type.is_subclass_of::<PyDict>()? {
            return Err(PyTypeError::new_err("dict_type must be a subclass of dict"));
        }
        let dummy = match dummy {
            Some(d) => d,
            None => keys_type.getattr("DUMMY").map_err(|_| {
                PyValueError::new_err("pass dummy=, the keyorder marker of a deleted key")
            })?,
        };
        let mut atom_types = Vec::new();
        if let Some(atoms) = atoms {
            for a in atoms.try_iter()? {
                let a = a?;
                let t = a
                    .cast::<PyType>()
                    .map_err(|_| PyTypeError::new_err("atoms must be types"))?;
                atom_types.push(t.clone().unbind());
            }
        }
        Ok(Flavor {
            dict_type: dict_type.unbind(),
            keys_type: keys_type.unbind(),
            keys_attr: PyString::intern(py, keys_attr).unbind(),
            dummy: dummy.unbind(),
            atoms: atom_types,
            deepcopy_fn: py.import("copy")?.getattr("deepcopy")?.unbind(),
            counters: Counters::default(),
        })
    }

    #[getter(dict_type)]
    fn get_dict_type(&self, py: Python<'_>) -> Py<PyType> {
        self.dict_type.clone_ref(py)
    }

    #[getter(keys_type)]
    fn get_keys_type(&self, py: Python<'_>) -> Py<PyType> {
        self.keys_type.clone_ref(py)
    }

    #[getter(keys_attr)]
    fn get_keys_attr(&self, py: Python<'_>) -> Py<PyString> {
        self.keys_attr.clone_ref(py)
    }

    #[getter(dummy)]
    fn get_dummy(&self, py: Python<'_>) -> Py<PyAny> {
        self.dummy.clone_ref(py)
    }

    #[getter(atoms)]
    fn get_atoms<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        PyTuple::new(py, self.atoms.iter().map(|a| a.bind(py)))
    }

    /// Whether `copy.deepcopy` returns `obj` itself (str, int, float, bool, None and the atoms, by exact
    /// type).
    #[pyo3(name = "is_atom")]
    fn py_is_atom(&self, obj: &Bound<'_, PyAny>) -> bool {
        self.is_atom(obj)
    }

    /// The key table of a `keys_type` object, or None when a key is not an atom str/int or the object is
    /// not exactly `keys_type`.
    fn read_table(&self, keys: &Bound<'_, PyAny>) -> PyResult<Option<crate::KeyTable>> {
        Ok(self.read_keys(keys)?.map(crate::KeyTable::from_table))
    }

    /// A new `keys_type` object with this very table, slot for slot.
    fn make_table<'py>(
        &self,
        py: Python<'py>,
        table: &crate::KeyTable,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.make_keys(py, table.table())
    }

    /// `copy.deepcopy(obj, memo)`, natively for exact dicts and lists, `dict_type` objects and atoms (the
    /// same objects, sharing and key tables slot for slot), and through `copy.deepcopy` for anything else.
    #[pyo3(signature = (obj, memo=None))]
    fn deepcopy<'py>(
        &self,
        obj: &Bound<'py, PyAny>,
        memo: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        bump(&self.counters.deepcopies, 1);
        let memo = match memo {
            None => PyDict::new(obj.py()),
            Some(m) if m.is_none() => PyDict::new(obj.py()),
            Some(m) => match m.cast::<PyDict>() {
                Ok(d) => d.clone(),
                Err(_) => return self.deepcopy_fn.bind(obj.py()).call1((obj, m)),
            },
        };
        self.deepcopy_in(obj, &memo, 0)
    }

    /// Event counts since the last reset (for tests and diagnostics).
    fn counters<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        for (k, v) in self.counters.items() {
            d.set_item(k, v)?;
        }
        Ok(d)
    }

    fn reset_counters(&self) {
        self.counters.reset();
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        Ok(format!(
            "Flavor({}, {})",
            self.dict_type.bind(py).qualname()?,
            self.keys_type.bind(py).qualname()?
        ))
    }
}

//! py27dict's native module, `py27dict._native`.
//!
//! - [`KeyTable`]: CPython 2.7's dict key table, with py27hash's hashing of str and int keys.
//! - [`Flavor`]: the registered Python types of one Python 2.7 dict implementation, and a native
//!   `copy.deepcopy` for them.
//! - [`Store`]: the native half of `py27dict.CowDict` (frozen items shared copy-on-write).

mod flavor;
mod hash;
mod keys;
mod node;
mod store;
mod table;

use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::PyList;

use crate::keys::{key_id, make_key, Key};
use crate::table::Table;

pub use crate::flavor::Flavor;
pub use crate::store::Store;

fn key_or_type_error(o: &Bound<'_, PyAny>) -> PyResult<std::sync::Arc<Key>> {
    make_key(o)?.ok_or_else(|| PyTypeError::new_err("Python 2.7 key tables take str and int keys"))
}

/// The Python 2.7 hash py27hash gives a str or int key, as `ctypes.c_size_t(Hash.hash(key)).value`
/// gives it on this platform (a str hash goes through a 32-bit C long on Windows).
#[pyfunction]
fn py27_hash(key: &Bound<'_, PyAny>) -> PyResult<u64> {
    key_id(key)?
        .map(|(_, h)| h)
        .ok_or_else(|| PyTypeError::new_err("py27_hash takes a str or an int"))
}

/// A CPython 2.7 dict key table: which slot each key takes, so that `keys()` is Python 2.7's order.
/// Keys are str and int objects (subclasses are hashed and compared as their base type).
#[pyclass(module = "py27dict._native")]
pub struct KeyTable {
    table: Table<Key>,
}

impl KeyTable {
    pub fn from_table(table: Table<Key>) -> Self {
        KeyTable { table }
    }

    pub fn table(&self) -> &Table<Key> {
        &self.table
    }
}

#[pymethods]
impl KeyTable {
    #[new]
    #[pyo3(signature = (keys=None))]
    fn new(keys: Option<&Bound<'_, PyAny>>) -> PyResult<Self> {
        let mut t = KeyTable {
            table: Table::new(),
        };
        if let Some(keys) = keys {
            for k in keys.try_iter()? {
                t.table.add(key_or_type_error(&k?)?);
            }
        }
        Ok(t)
    }

    fn add(&mut self, key: &Bound<'_, PyAny>) -> PyResult<()> {
        self.table.add(key_or_type_error(key)?);
        Ok(())
    }

    /// Removes `key` (a key that is not there changes nothing).
    fn remove(&mut self, key: &Bound<'_, PyAny>) -> PyResult<()> {
        if let Some(k) = make_key(key)? {
            self.table.remove(&k);
        }
        Ok(())
    }

    /// PyDict_Merge's key handling: presize for `len(keys)` more keys, then add each.
    fn merge(&mut self, keys: &Bound<'_, PyAny>) -> PyResult<()> {
        let mut ks = Vec::new();
        for k in keys.try_iter()? {
            ks.push(key_or_type_error(&k?)?);
        }
        self.table.merge(ks);
        Ok(())
    }

    /// The keys in Python 2.7 order.
    fn keys<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        PyList::new(py, self.table.keys().map(|k| k.obj.bind(py)))
    }

    /// The table a deep copy builds: the keys re-added one by one in this table's order.
    fn readd(&self) -> KeyTable {
        KeyTable {
            table: self.table.readd(),
        }
    }

    /// Slot for slot the same table (keys by `==`, dummies, size, fill and mask).
    fn same(&self, other: &KeyTable) -> bool {
        self.table.same(&other.table)
    }

    /// The used slots in index order: `(index, key)`, with None as the key of a deleted slot.
    fn slots<'py>(&self, py: Python<'py>) -> Vec<(usize, Option<Py<PyAny>>)> {
        self.table
            .entries()
            .map(|(i, k)| (i, k.map(|k| k.obj.clone_ref(py))))
            .collect()
    }

    #[getter]
    fn size(&self) -> usize {
        self.table.size()
    }

    #[getter]
    fn fill(&self) -> usize {
        self.table.fill()
    }

    #[getter]
    fn mask(&self) -> u64 {
        self.table.mask()
    }

    fn __len__(&self) -> usize {
        self.table.size()
    }

    fn __contains__(&self, key: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(match make_key(key)? {
            Some(k) => self.table.contains(&k),
            None => false,
        })
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        Ok(format!("KeyTable({})", self.keys(py)?.repr()?))
    }
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(py27_hash, m)?)?;
    m.add_class::<KeyTable>()?;
    m.add_class::<Flavor>()?;
    m.add_class::<Store>()?;
    Ok(())
}

//! Keys of a Python 2.7 key table: `str` and `int` objects (and their subclasses), with the hash
//! py27hash gives them and Python's `==` between them.

use std::sync::Arc;

use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};

use crate::hash::{code_point_hash, ssize_as_size_t, str_hash};
use crate::table::TableKey;

/// What `==` compares: a str by its code points, an int by its value. A str never equals an int, and
/// `True == 1` (both are `Int(1)`), as in Python.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub enum KeyId {
    Str(Arc<str>),
    /// A str that is not valid UTF-8 (it holds a lone surrogate): its code points.
    Wide(Arc<[u32]>),
    Int(i64),
    /// An int outside i64, by its decimal digits.
    BigInt(Arc<str>),
}

/// A key: the object itself (the one a table keeps and hands back), what `==` compares, and its hash.
pub struct Key {
    pub obj: Py<PyAny>,
    pub id: KeyId,
    pub h: u64,
}

impl TableKey for Key {
    fn key_hash(&self) -> u64 {
        self.h
    }
    fn same_key(&self, other: &Self) -> bool {
        self.id == other.id
    }
}

/// `o` as a key, or None when it is not a str or an int.
///
/// - str (and subclasses): py27hash's `Hash.shash` over the code points, whose `ctypes.c_long` is 32
///   bits on Windows (see `hash`).
/// - int (and subclasses, bool included): Python 3's `hash(o)`, as py27hash's `Hash.hash` returns it,
///   as `ctypes.c_size_t`.
pub fn key_id(o: &Bound<'_, PyAny>) -> PyResult<Option<(KeyId, u64)>> {
    let p = o.as_ptr();
    if unsafe { ffi::PyUnicode_Check(p) } != 0 {
        let s = o.cast::<PyString>()?;
        return Ok(Some(match s.to_str() {
            Ok(t) => (KeyId::Str(Arc::from(t)), str_hash(t)),
            Err(_) => {
                // A lone surrogate: read the code points through UTF-32.
                let b = s.call_method1(
                    pyo3::intern!(o.py(), "encode"),
                    ("utf-32-le", "surrogatepass"),
                )?;
                let b = b.cast::<PyBytes>()?.as_bytes();
                let cps: Vec<u32> = b
                    .chunks_exact(4)
                    .map(|c| u32::from_le_bytes([c[0], c[1], c[2], c[3]]))
                    .collect();
                let h = code_point_hash(cps.iter().copied());
                (KeyId::Wide(Arc::from(cps)), h)
            }
        }));
    }
    if unsafe { ffi::PyLong_Check(p) } != 0 {
        let h = ssize_as_size_t(o.hash()?);
        let id = match o.extract::<i64>() {
            Ok(v) => KeyId::Int(v),
            Err(_) => {
                // operator.index gives the exact int, whose str() is its digits (a subclass may
                // override __repr__/__str__, as Py27LongInt does).
                let exact =
                    unsafe { Bound::from_owned_ptr_or_err(o.py(), ffi::PyNumber_Index(p))? };
                KeyId::BigInt(Arc::from(exact.str()?.to_str()?))
            }
        };
        return Ok(Some((id, h)));
    }
    Ok(None)
}

pub fn make_key(o: &Bound<'_, PyAny>) -> PyResult<Option<Arc<Key>>> {
    Ok(key_id(o)?.map(|(id, h)| {
        Arc::new(Key {
            obj: o.clone().unbind(),
            id,
            h,
        })
    }))
}

//! Python 2.7 string hashing, as py27hash's `Hash.shash` computes it (CPython 2.7 `string_hash`, over
//! code points), reduced as `ctypes.c_size_t(ctypes.c_long(x).value).value` reduces it.
//!
//! `Hash.shash` keeps the low 64 bits of the sum and returns `ctypes.c_long(x).value`, so the hash
//! follows the platform's C `long`: 64 bits on Linux and macOS, 32 bits (signed) on Windows, as CPython
//! 2.7 itself was. py27hash's tables then take `ctypes.c_size_t(...)` of it, which sign-extends a
//! negative 32-bit value to the width of `size_t` (64 bits on 64-bit Windows).

use std::os::raw::c_long;

/// `ctypes.c_size_t(ctypes.c_long(x).value).value`: `x` truncated to a signed C `long`, then taken
/// modulo 2 to the width of `size_t`.
pub fn c_long_as_size_t(x: u64) -> u64 {
    x as c_long as usize as u64
}

/// `ctypes.c_size_t(v).value` for a Python 3 `hash()` value (a `Py_hash_t`, which is `Py_ssize_t`).
pub fn ssize_as_size_t(v: isize) -> u64 {
    v as usize as u64
}

/// The hash of a string given as its code points.
pub fn code_point_hash(cps: impl Iterator<Item = u32> + Clone) -> u64 {
    let mut it = cps.clone();
    let Some(first) = it.next() else {
        return 0;
    };
    let mut x: u64 = u64::from(first) << 7;
    let mut len: u64 = 0;
    for c in cps {
        x = 1_000_003u64.wrapping_mul(x) ^ u64::from(c);
        len += 1;
    }
    // Python then maps -1 to -2, but it tests the masked, non-negative 64-bit value, which is never
    // -1: a C long of -1 (all its bits set) stays -1, here as everywhere.
    c_long_as_size_t(x ^ len)
}

pub fn str_hash(s: &str) -> u64 {
    code_point_hash(s.chars().map(u32::from))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `wide` on a 64-bit C long, else `narrow` (a 64-bit `size_t` value) as `size_t` takes it.
    fn on_this_platform(wide: u64, narrow: u64) -> u64 {
        if std::mem::size_of::<c_long>() == 8 {
            wide
        } else {
            narrow as usize as u64
        }
    }

    /// py27hash's Hash.hash and ctypes.c_size_t, computed in Python with `ctypes.c_long` as
    /// `ctypes.c_int64` (Linux, macOS: `wide`) and as `ctypes.c_int32` (Windows: `narrow`). The
    /// narrow values match what py27hash gives on Windows in CI (run 48250529960).
    const CASES: [(&str, u64, u64); 7] = [
        ("", 0, 0),
        ("a", 12_416_037_344, 18_446_744_073_240_687_072),
        ("get", 13_143_490_727_865_502_791, 118_508_615),
        ("/p1", 2_415_623_133_384_335_941, 18_446_744_073_585_222_213),
        (
            "x-amazon-apigateway-integration",
            11_271_268_369_173_863_242,
            817_126_218,
        ),
        ("\u{e9}t\u{e9}", 14_329_970_690_367_393_031, 1_629_195_527),
        (
            "\u{1F600}x",
            16_449_634_694_804_038_266,
            18_446_744_073_117_917_818,
        ),
    ];

    #[test]
    fn matches_py27hash() {
        for (s, wide, narrow) in CASES {
            assert_eq!(str_hash(s), on_this_platform(wide, narrow), "{s:?}");
        }
    }

    #[test]
    fn c_long_follows_the_platform() {
        for (_, wide, narrow) in CASES {
            assert_eq!(c_long_as_size_t(wide), on_this_platform(wide, narrow));
        }
        // the low 32 bits all set: c_long(x) is -1 on Windows, and py27hash keeps it (no -1 -> -2)
        let x = 0x1234_5678_FFFF_FFFFu64;
        assert_eq!(c_long_as_size_t(x), on_this_platform(x, u64::MAX));
        assert_eq!(ssize_as_size_t(-1), usize::MAX as u64);
        assert_eq!(ssize_as_size_t(5), 5);
    }

    #[test]
    fn code_points_and_str_agree() {
        assert_eq!(code_point_hash([0xD800u32, 0x61].into_iter()), {
            // a lone surrogate cannot be a Rust str: check the formula by hand
            let mut x: u64 = 0xD800 << 7;
            x = 1_000_003u64.wrapping_mul(x) ^ 0xD800;
            x = 1_000_003u64.wrapping_mul(x) ^ 0x61;
            c_long_as_size_t(x ^ 2)
        });
    }
}

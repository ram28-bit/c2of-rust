//! Rust interface skeleton for the toy math library.

pub const LIMIT: i32 = 100;

/// A 2-D integer point.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Point {
    pub x: i32,
    pub y: i32,
}

/// Absolute value.
pub fn abs_val(x: i32) -> i32 {
    unimplemented!()
}

pub fn clamp(x: i32, lo: i32, hi: i32) -> i32 {
    unimplemented!()
}

pub fn clamp_abs(x: i32, hi: i32) -> i32 {
    unimplemented!()
}

pub fn is_even(n: i32) -> bool {
    unimplemented!()
}

pub fn is_odd(n: i32) -> bool {
    unimplemented!()
}

pub fn manhattan(a: Point, b: Point) -> i32 {
    unimplemented!()
}

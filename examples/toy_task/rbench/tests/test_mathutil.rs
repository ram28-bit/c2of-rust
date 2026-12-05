use toy::*;

#[test]
fn test_abs_val() {
    assert_eq!(abs_val(-5), 5);
    assert_eq!(abs_val(7), 7);
}

#[test]
fn test_clamp() {
    assert_eq!(clamp(15, 0, 10), 10);
    assert_eq!(clamp(-3, 0, 10), 0);
}

#[test]
fn test_clamp_abs() {
    assert_eq!(clamp_abs(-50, 10), 10);
}

#[test]
fn test_parity() {
    assert!(is_even(10));
    assert!(is_odd(7));
    assert!(!is_even(3));
}

#[test]
fn test_manhattan() {
    assert_eq!(manhattan(Point { x: 0, y: 0 }, Point { x: 3, y: -4 }), 7);
}

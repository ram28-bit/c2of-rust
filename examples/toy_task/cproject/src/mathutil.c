#include "mathutil.h"

/* absolute value */
int abs_val(int x) {
    return x < 0 ? -x : x;
}

int clamp(int x, int lo, int hi) {
    if (x < lo) return lo;
    if (x > hi) return hi;
    return x;
}

/* depends on abs_val and clamp */
int clamp_abs(int x, int hi) {
    return clamp(abs_val(x), 0, hi);
}

int is_even(int n) {
    if (n == 0) return 1;
    return is_odd(n < 0 ? -n - 1 : n - 1);
}

int is_odd(int n) {
    if (n == 0) return 0;
    return is_even(n < 0 ? -n - 1 : n - 1);
}

int manhattan(Point a, Point b) {
    return abs_val(a.x - b.x) + abs_val(a.y - b.y);
}

#ifndef MATHUTIL_H
#define MATHUTIL_H
#define LIMIT 100
typedef struct Point { int x; int y; } Point;
int abs_val(int x);
int clamp(int x, int lo, int hi);
int clamp_abs(int x, int hi);
int is_even(int n);
int is_odd(int n);
int manhattan(Point a, Point b);
#endif

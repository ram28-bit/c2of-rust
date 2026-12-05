"""RQ3 failure taxonomy."""
from __future__ import annotations
from typing import Optional

from .verifier import VerificationResult

FAILURE_CATEGORIES = ("borrow_checker", "lifetime_error", "type_signature_mismatch", "unsafe_or_ffi_required",
                      "test_assertion_failure", "timeout_or_budget_exceeded", "other_compile_error")

BORROW = {"E0382", "E0499", "E0502", "E0505", "E0506", "E0507", "E0381", "E0384", "E0594", "E0596", "E0503"}
LIFETIME = {"E0106", "E0597", "E0515", "E0716", "E0621", "E0495", "E0499_lt", "E0310", "E0311", "E0373", "E0521"}
TYPES = {"E0308", "E0277", "E0061", "E0053", "E0050", "E0599", "E0609", "E0614", "E0605", "E0606", "E0369", "E0282",
         "E0283", "E0560", "E0063", "E0023", "E0026", "E0027", "E0004", "E0425_ty"}
UNSAFE = {"E0133"}


def classify_failure(result: Optional[VerificationResult], budget_exhausted: bool = False, used_unsafe: bool = False,
                     signature_violation: bool = False, no_code: bool = False) -> str:
    if budget_exhausted or (result is not None and result.timed_out):
        return "timeout_or_budget_exceeded"
    if used_unsafe:
        return "unsafe_or_ffi_required"
    if signature_violation:
        return "type_signature_mismatch"
    if result is None or no_code:
        return "other_compile_error"
    if not result.compile_ok:
        codes = [c for c in result.error_codes() if c]
        for c in codes:                     # first diagnostic wins (rustc reports root causes first)
            if c in UNSAFE:
                return "unsafe_or_ffi_required"
            if c in LIFETIME:
                return "lifetime_error"
            if c in BORROW:
                return "borrow_checker"
            if c in TYPES:
                return "type_signature_mismatch"
        msg = " ".join(d.message for d in result.diagnostics).lower()
        if "raw pointer" in msg or "libc" in msg:
            return "unsafe_or_ffi_required"
        if "lifetime" in msg:
            return "lifetime_error"
        if "borrow" in msg or "moved" in msg:
            return "borrow_checker"
        if "mismatched types" in msg:
            return "type_signature_mismatch"
        return "other_compile_error"
    if result.tests_ok is False:
        return "test_assertion_failure"
    return "other_compile_error"


import re as _re


def classify_from_score(score: dict, budget_exhausted: bool = False) -> str:
    """Repo-level final failure category (used for every method so RQ3 is comparable). 'pass' if all tests pass."""
    if score.get("integrity_violations"):
        return "type_signature_mismatch"
    if score.get("all_tests_pass"):
        return "pass"
    if score.get("timed_out") or (budget_exhausted and not score.get("compiled")):
        return "timeout_or_budget_exceeded"
    if not score.get("compiled"):
        codes = []
        for d in score.get("diagnostics", []):
            m = _re.search(r"error\[(E\d{4})\]", d)
            if m:
                codes.append(m.group(1))
        for c in codes:
            if c in UNSAFE:
                return "unsafe_or_ffi_required"
            if c in LIFETIME:
                return "lifetime_error"
            if c in BORROW:
                return "borrow_checker"
            if c in TYPES:
                return "type_signature_mismatch"
        return "other_compile_error"
    if budget_exhausted and score.get("verified_units", 0) < score.get("function_units_total", 0):
        return "timeout_or_budget_exceeded"
    return "test_assertion_failure"

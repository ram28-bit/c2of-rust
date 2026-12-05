"""Uniform end-of-run scorer applied identically to EVERY method (ours and all baselines).

verified function unit  :=  workspace compiles AND the unit's Rust fn is implemented (not todo!/unimplemented!)
                            AND every test whose name mentions the unit passes.
Non-function units (types/consts) are provided by the skeleton in CRUST-Bench, so they are not counted.
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional

from analyzer.c_parser import CProject
from analyzer.rust_skeleton import RustSkeleton, norm
from .verifier import Verifier, VerificationResult


@dataclass
class RepoScore:
    compiled: bool = False
    tests_total: int = 0
    tests_passed: int = 0
    all_tests_pass: bool = False
    e2e_pass_rate: float = 0.0
    function_units_total: int = 0
    verified_units: int = 0
    implemented_units: int = 0
    verified_unit_ids: List[str] = field(default_factory=list)
    failed_tests: List[str] = field(default_factory=list)
    diagnostics: List[str] = field(default_factory=list)
    integrity_violations: List[str] = field(default_factory=list)
    timed_out: bool = False

    def to_dict(self):
        return asdict(self)


def tests_for_unit(unit_name: str, test_names: List[str]) -> List[str]:
    n = norm(unit_name)
    if len(n) < 3:
        return []
    return [t for t in test_names if n in norm(t)]


def score_workspace(workspace, project: CProject, verifier: Verifier) -> RepoScore:
    sc = RepoScore()
    sc.integrity_violations = workspace.integrity_violations()
    fn_units = [u for u in project.units.values() if u.kind == "function"]
    sc.function_units_total = len(fn_units)
    res: VerificationResult = verifier.verify_full()
    sc.compiled = res.compile_ok
    sc.timed_out = res.timed_out
    sc.diagnostics = [d.short() for d in res.diagnostics[:10]]
    sc.tests_total, sc.tests_passed, sc.failed_tests = res.tests_run, res.tests_passed, list(res.failed_tests)
    sc.all_tests_pass = bool(res.compile_ok and res.tests_ok and res.tests_run > 0 and not res.failed_tests
                             and not sc.integrity_violations)
    sc.e2e_pass_rate = (res.tests_passed / res.tests_run) if res.tests_run else 0.0
    if sc.integrity_violations:
        sc.e2e_pass_rate, sc.all_tests_pass = 0.0, False       # tampering voids the score
        return sc
    skel = RustSkeleton(workspace.path)
    for u in fn_units:
        hits = skel.lookup(u)
        implemented = bool(hits) and not any(h.item.is_stub for h in hits if h.item.kind == "fn")
        if implemented:
            sc.implemented_units += 1
        if not (res.compile_ok and implemented):
            continue
        rust_name = hits[0].item.name
        by_call = set(workspace.tests_for_names([rust_name], [u.name]))
        mapped = [t for t in res.test_results if t in by_call or t in tests_for_unit(u.name, [t])]
        if all(res.test_results[t] for t in mapped):
            sc.verified_units += 1
            sc.verified_unit_ids.append(u.unit_id)
    return sc

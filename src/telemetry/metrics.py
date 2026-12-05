"""Efficiency metrics aggregated from telemetry.jsonl (+ results.json for verified-unit counts)."""
from __future__ import annotations
import json
import os
import statistics
from collections import defaultdict
from typing import Any, Dict, List, Optional

from .logger import read_records


def _verified_units(run_dir: str) -> Optional[int]:
    p = os.path.join(run_dir, "results.json")
    if not os.path.exists(p):
        return None
    with open(p) as fh:
        res = json.load(fh)
    n = 0
    for repo in (res.get("repos") or {}).values():
        n += int(repo.get("verified_units", 0))
    return n


def compute_efficiency_metrics(run_id: str, runs_dir: str = "runs", verified_units: Optional[int] = None,
                               records: Optional[List[Dict[str, Any]]] = None, total_units: Optional[int] = None) -> Dict[str, Any]:
    run_dir = os.path.join(runs_dir, run_id)
    recs = records if records is not None else read_records(os.path.join(run_dir, "telemetry.jsonl"))
    if verified_units is None:
        verified_units = _verified_units(run_dir)
    s = lambda k: sum(r.get(k, 0) or 0 for r in recs)
    unc, rd, wr, out = (s("billed_uncached_input_tokens"), s("billed_cache_read_tokens"),
                        s("billed_cache_write_tokens"), s("billed_output_tokens"))
    total_tokens, total_usd = unc + rd + wr + out, s("usd_cost")
    denom_in = unc + rd + wr
    per_unit_turns: Dict[Any, int] = defaultdict(int)
    units = set()
    for r in recs:
        key = (r.get("repo_name"), r.get("unit_id"))
        units.add(key)
        per_unit_turns[key] += 1
    turns = list(per_unit_turns.values())
    if total_units is None:
        total_units = len(units)
    tier2_calls = sum(1 for r in recs if r.get("tier") in ("tier2", "repair"))
    return {
        "run_id": run_id,
        "n_calls": len(recs),
        "billed_tokens": {"uncached_input": unc, "cache_read": rd, "cache_write": wr, "output": out, "total": total_tokens},
        "total_usd": total_usd,
        "effective_cost_equivalent_tokens": s("effective_cost_equivalent_tokens"),
        "verified_units": verified_units,
        "tokens_per_verified_unit": (total_tokens / verified_units) if verified_units else None,
        "usd_per_verified_unit": (total_usd / verified_units) if verified_units else None,
        "cache_hit_rate": (rd / denom_in) if denom_in else 0.0,
        "mean_turns_per_unit": statistics.mean(turns) if turns else 0.0,
        "median_turns_per_unit": statistics.median(turns) if turns else 0.0,
        "tier2_calls": tier2_calls,
        "units_with_calls": len(units),
        "escalation_rate": (tier2_calls / total_units) if total_units else 0.0,
        "simulated": any(r.get("simulated") for r in recs),
    }

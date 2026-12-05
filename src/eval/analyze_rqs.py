"""RQ1-RQ3 + measurement-gap analysis.

    python -m eval.analyze_rqs --runs-dir runs --out reports

Reads runs/*/results.json + telemetry.jsonl and writes CSV, Markdown (report.md) and LaTeX (tables.tex).
"""
from __future__ import annotations
import argparse
import csv
import json
import os
import statistics
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from harness.taxonomy import FAILURE_CATEGORIES
from telemetry.logger import read_records
from telemetry.metrics import compute_efficiency_metrics
from telemetry.pricing import PricingTable

OURS = "ours_budget_harness"
BASELINES = ["baseline_gen_repair", "baseline_c2saferrust", "baseline_single_agent"]


# ----------------------------------------------------------------------------- loading
def load_runs(runs_dir: str) -> List[Dict[str, Any]]:
    runs = []
    for d in sorted(os.listdir(runs_dir)) if os.path.isdir(runs_dir) else []:
        rp = os.path.join(runs_dir, d, "results.json")
        if not os.path.exists(rp):
            continue
        res = json.load(open(rp))
        recs = read_records(os.path.join(runs_dir, d, "telemetry.jsonl"))
        repos = res.get("repos", {})
        fn_total = sum(int(r.get("function_units_total", 0)) for r in repos.values())
        verified = sum(int(r.get("verified_units", 0)) for r in repos.values())
        m = compute_efficiency_metrics(res["run_id"], runs_dir, verified_units=verified, records=recs, total_units=fn_total or None)
        run = {
            "run_id": res["run_id"], "experiment": res.get("experiment", ""), "method": res.get("method", ""),
            "group": res.get("group", ""), "budget_usd": res.get("budget_usd"), "status": res.get("status", ""),
            "repos": repos, "records": recs, "metrics": m, "n_repos": len(repos), "fn_total": fn_total, "verified": verified,
            "unit_pass_rate": (verified / fn_total) if fn_total else 0.0,
            "repo_pass_rate": (sum(1 for r in repos.values() if r.get("all_tests_pass")) / len(repos)) if repos else 0.0,
            "mean_e2e": (statistics.mean(r.get("e2e_pass_rate", 0.0) for r in repos.values()) if repos else 0.0),
            "usd_per_repo": (m["total_usd"] / len(repos)) if repos else 0.0,
        }
        runs.append(run)
    return runs


def fmt(x, nd=4):
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


# ----------------------------------------------------------------------------- RQ1
def interp_cost_at(points: List[Tuple[float, float]], target: float) -> Optional[float]:
    """points = [(usd_per_repo, pass_rate)]; linear interpolation of cost needed to reach `target` pass rate."""
    pts = sorted(points)
    # enforce monotone pass rate (best achieved at or below that cost)
    mono, best = [], -1.0
    for c, p in pts:
        best = max(best, p)
        mono.append((c, best))
    if not mono or mono[-1][1] < target - 1e-12:
        return None
    prev = None
    for c, p in mono:
        if p >= target - 1e-12:
            if prev is None or p == prev[1]:
                return c
            (c0, p0) = prev
            return c0 + (c - c0) * (target - p0) / (p - p0)
        prev = (c, p)
    return None


def rq1(runs: List[Dict[str, Any]]) -> Tuple[List[Dict], List[Dict]]:
    rows, parity = [], []
    by_exp: Dict[str, List[Dict]] = defaultdict(list)
    for r in runs:
        by_exp[r["experiment"]].append(r)
    for exp, rs in sorted(by_exp.items()):
        for r in sorted(rs, key=lambda x: (x["budget_usd"] or 0, x["method"])):
            b = r["metrics"]["billed_tokens"]
            rows.append({
                "experiment": exp, "budget_usd_per_repo": r["budget_usd"], "method": r["method"], "status": r["status"][:30],
                "repos": r["n_repos"], "unit_pass_rate": r["unit_pass_rate"], "repo_pass_rate": r["repo_pass_rate"],
                "verified_units": r["verified"], "uncached_input": b["uncached_input"], "cache_read": b["cache_read"],
                "cache_write": b["cache_write"], "output": b["output"], "total_tokens": b["total"], "usd": r["metrics"]["total_usd"],
                "tokens_per_verified_unit": r["metrics"]["tokens_per_verified_unit"],
                "usd_per_verified_unit": r["metrics"]["usd_per_verified_unit"], "cache_hit_rate": r["metrics"]["cache_hit_rate"],
                "simulated": r["metrics"]["simulated"]})
        # parity-matched comparison ours vs each baseline
        ours = [x for x in rs if x["method"] == OURS]
        for base in BASELINES:
            bs = [x for x in rs if x["method"] == base and x["n_repos"]]
            if not ours or not bs:
                continue
            o_pts = [(x["usd_per_repo"], x["unit_pass_rate"]) for x in ours]
            b_pts = [(x["usd_per_repo"], x["unit_pass_rate"]) for x in bs]
            target = min(max(p for _, p in o_pts), max(p for _, p in b_pts))
            sweep = len(ours) > 1 and len(bs) > 1
            if sweep and target > 0:
                co, cb = interp_cost_at(o_pts, target), interp_cost_at(b_pts, target)
                method = "interpolated_over_budget_sweep"
            else:       # single operating point: compare cost per verified unit (already parity-normalising)
                o, b = ours[-1], bs[-1]
                co = o["metrics"]["usd_per_verified_unit"]
                cb = b["metrics"]["usd_per_verified_unit"]
                target = None
                method = "single_point_usd_per_verified_unit"
            row = {"experiment": exp, "ours": OURS, "baseline": base, "match": method,
                   "parity_unit_pass_rate": target, "ours_cost": co, "baseline_cost": cb,
                   "usd_savings_pct": (1 - co / cb) if (co is not None and cb) else None}
            # token savings (split) at the largest budget point
            o, b = max(ours, key=lambda x: x["budget_usd"] or 0), max(bs, key=lambda x: x["budget_usd"] or 0)
            for k in ("uncached_input", "cache_read", "output", "cache_write"):
                ov = (o["metrics"]["billed_tokens"][k] / o["verified"]) if o["verified"] else None
                bv = (b["metrics"]["billed_tokens"][k] / b["verified"]) if b["verified"] else None
                row[f"tokens_saved_per_verified_unit_{k}"] = (bv - ov) if (ov is not None and bv is not None) else None
            parity.append(row)
    return rows, parity


# ----------------------------------------------------------------------------- RQ2
def rq2(runs: List[Dict[str, Any]]) -> List[Dict]:
    out = []
    for r in runs:
        if r["method"] != OURS or not r["n_repos"]:
            continue
        units = [u for repo in r["repos"].values() for u in repo.get("units", []) if u.get("kind") == "function"]
        n = len(units) or 1
        t1 = sum(1 for u in units if u["status"] == "VERIFIED_TIER1" and u.get("repair_attempts", 0) == 0)
        t2_ok = sum(1 for u in units if u["status"] == "VERIFIED_TIER2")
        escalated = sum(1 for u in units if u.get("repair_attempts", 0) > 0)
        recs = r["records"]
        t2 = [x for x in recs if x["tier"] in ("tier2", "repair")]
        tot_tok = sum(x["total_billed_tokens"] for x in recs) or 1
        tot_usd = sum(x["usd_cost"] for x in recs) or 1e-12
        inp = lambda xs: sum(x["billed_uncached_input_tokens"] + x["billed_cache_read_tokens"] + x["billed_cache_write_tokens"] for x in xs)
        t2_in = inp(t2)
        per_unit_t2: Dict[str, int] = defaultdict(int)
        for x in t2:
            per_unit_t2[(x["repo_name"], x["unit_id"])] += 1
        t2_usd = sum(x["usd_cost"] for x in t2)
        out.append({
            "experiment": r["experiment"], "budget_usd_per_repo": r["budget_usd"], "group": r["group"],
            "function_units": len(units), "tier1_pass_rate": t1 / n, "tier2_escalation_rate": escalated / n,
            "tier2_resolved": t2_ok, "net_pass_rate_lift": t2_ok / n,
            "tier2_share_of_tokens": sum(x["total_billed_tokens"] for x in t2) / tot_tok, "tier2_share_of_usd": t2_usd / tot_usd,
            "tier2_prefix_cache_hit_rate": (sum(x["billed_cache_read_tokens"] for x in t2) / t2_in) if t2_in else 0.0,
            "mean_repair_turns_per_escalated_unit": statistics.mean(per_unit_t2.values()) if per_unit_t2 else 0.0,
            "usd_per_extra_verified_unit": (t2_usd / t2_ok) if t2_ok else None,
            "simulated": r["metrics"]["simulated"]})
    return sorted(out, key=lambda x: (x["experiment"], x["budget_usd_per_repo"] or 0))


# ----------------------------------------------------------------------------- RQ3
def rq3(runs: List[Dict[str, Any]]) -> Tuple[List[Dict], List[Dict]]:
    unit_rows, repo_rows = [], []
    for r in runs:
        if not r["n_repos"]:
            continue
        uc: Dict[str, int] = defaultdict(int)
        for repo in r["repos"].values():
            for u in repo.get("units", []):
                if u.get("status") == "FAILED":
                    uc[u.get("failure_category") or "other_compile_error"] += 1
        if any(repo.get("units") for repo in r["repos"].values()):
            unit_rows.append({"experiment": r["experiment"], "budget_usd_per_repo": r["budget_usd"], "method": r["method"],
                              **{c: uc.get(c, 0) for c in FAILURE_CATEGORIES}, "total_failed_units": sum(uc.values())})
        rc: Dict[str, int] = defaultdict(int)
        for repo in r["repos"].values():
            rc[repo.get("final_failure_category", "other_compile_error")] += 1
        repo_rows.append({"experiment": r["experiment"], "budget_usd_per_repo": r["budget_usd"], "method": r["method"], "pass": rc.get("pass", 0),
                          **{c: rc.get(c, 0) for c in FAILURE_CATEGORIES}})
    key = lambda x: (x["experiment"], x["budget_usd_per_repo"] or 0, x["method"])
    return sorted(unit_rows, key=key), sorted(repo_rows, key=key)


# ----------------------------------------------------------------------------- open-weight cost ratio
def cost_ratio(runs: List[Dict[str, Any]]) -> List[Dict]:
    out = []
    frontier = {(r["budget_usd"], r["method"]): r for r in runs if r["group"] == "frontier" and r["n_repos"]}
    for r in runs:
        if r["group"] in ("frontier", "") or not r["n_repos"]:
            continue
        f = frontier.get((r["budget_usd"], r["method"]))
        if not f:
            continue
        ru, fu = r["metrics"]["total_usd"], f["metrics"]["total_usd"]
        rv, fv = r["metrics"]["usd_per_verified_unit"], f["metrics"]["usd_per_verified_unit"]
        out.append({"experiment": r["experiment"], "vs": f["experiment"], "method": r["method"], "budget_usd_per_repo": r["budget_usd"],
                    "open_usd": ru, "frontier_usd": fu, "run_cost_ratio": (ru / fu) if fu else None,
                    "open_usd_per_verified_unit": rv, "frontier_usd_per_verified_unit": fv,
                    "per_verified_unit_ratio": (rv / fv) if (rv is not None and fv) else None,
                    "open_unit_pass_rate": r["unit_pass_rate"], "frontier_unit_pass_rate": f["unit_pass_rate"],
                    "within_7_to_9_pct_estimate": (None if not fu else 0.07 <= ru / fu <= 0.09)})
    return out


# ----------------------------------------------------------------------------- measurement gap
def measurement_gap(runs: List[Dict[str, Any]], pricing: Optional[PricingTable]) -> List[Dict]:
    out = []
    for r in runs:
        recs = r["records"]
        if not recs:
            continue
        off_all = sum(x.get("offline_est_input_tokens", 0) + x.get("offline_est_output_tokens", 0) for x in recs)
        first = sum(x.get("offline_est_input_tokens", 0) + x.get("offline_est_output_tokens", 0) for x in recs if x["turn_index"] == 0)
        billed = sum(x["total_billed_tokens"] for x in recs)
        eff = sum(x["effective_cost_equivalent_tokens"] for x in recs)
        usd = sum(x["usd_cost"] for x in recs)
        naive_usd = None
        if pricing is not None:
            try:
                naive_usd = sum(pricing.get(x["model_id"]).uncached_input_per_1m * x.get("offline_est_input_tokens", 0) / 1e6 +
                                pricing.get(x["model_id"]).output_per_1m * x.get("offline_est_output_tokens", 0) / 1e6
                                for x in recs if x["turn_index"] == 0)
            except KeyError:
                naive_usd = None
        out.append({"experiment": r["experiment"], "budget_usd_per_repo": r["budget_usd"], "method": r["method"],
                    "offline_tokens_first_pass_only": first, "offline_tokens_all_calls": off_all, "billed_tokens": billed,
                    "effective_cost_equivalent_tokens": round(eff, 1),
                    "billed_vs_first_pass_ratio": (billed / first) if first else None,
                    "effective_vs_billed_ratio": (eff / billed) if billed else None,
                    "naive_usd_first_pass_uncached": naive_usd, "actual_usd": usd,
                    "naive_usd_error_pct": ((naive_usd - usd) / usd) if (naive_usd is not None and usd) else None,
                    "simulated": r["metrics"]["simulated"]})
    return sorted(out, key=lambda x: (x["experiment"], x["budget_usd_per_repo"] or 0, x["method"]))


# ----------------------------------------------------------------------------- output
def write_csv(path: str, rows: List[Dict]):
    if not rows:
        return
    keys = list(rows[0].keys())
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def md_table(rows: List[Dict], cols: Optional[List[str]] = None, pct_cols=()) -> str:
    if not rows:
        return "_no data_\n"
    cols = cols or list(rows[0].keys())
    f = lambda c, v: pct(v) if c in pct_cols else fmt(v, 4)
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for r in rows:
        lines.append("| " + " | ".join(f(c, r.get(c)) for c in cols) + " |")
    return "\n".join(lines) + "\n"


def tex_table(rows: List[Dict], cols: List[str], caption: str, label: str, pct_cols=()) -> str:
    if not rows:
        return f"% {label}: no data\n"
    esc = lambda s: str(s).replace("_", r"\_").replace("%", r"\%")
    f = lambda c, v: esc(pct(v)) if c in pct_cols else esc(fmt(v, 3))
    body = "\n".join(" & ".join(f(c, r.get(c)) for c in cols) + r" \\" for r in rows)
    return ("\\begin{table}[t]\n\\centering\\small\n\\resizebox{\\columnwidth}{!}{%\n\\begin{tabular}{" + "l" * len(cols) + "}\n\\toprule\n"
            + " & ".join(esc(c) for c in cols) + " \\\\\n\\midrule\n" + body + "\n\\bottomrule\n\\end{tabular}}\n"
            + "\\caption{" + esc(caption) + "}\n\\label{" + label + "}\n\\end{table}\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs-dir", default="runs")
    ap.add_argument("--out", default="reports")
    ap.add_argument("--pricing", default="config/pricing.yaml")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    runs = load_runs(a.runs_dir)
    if not runs:
        raise SystemExit(f"no runs with results.json under {a.runs_dir}")
    pricing = PricingTable.from_yaml(a.pricing) if os.path.exists(a.pricing) else None
    r1, par = rq1(runs)
    r2 = rq2(runs)
    r3u, r3r = rq3(runs)
    cr = cost_ratio(runs)
    gap = measurement_gap(runs, pricing)
    for name, rows in (("rq1_efficiency", r1), ("rq1_parity", par), ("rq2_escalation", r2), ("rq3_unit_failures", r3u),
                       ("rq3_repo_failures", r3r), ("open_weight_cost_ratio", cr), ("measurement_gap", gap)):
        write_csv(os.path.join(a.out, f"{name}.csv"), rows)
    sim = any(r["metrics"]["simulated"] for r in runs)
    md = ["# Budget-aware C->Rust harness: results\n"]
    if sim:
        md.append("> **WARNING: some runs used the offline mock provider. Their token counts and costs are SIMULATED and must not be reported as results.**\n")
    md += ["## RQ1 - tokens & cost at parity\n", md_table(r1, ["experiment", "budget_usd_per_repo", "method", "repos", "unit_pass_rate", "repo_pass_rate",
                                                            "uncached_input", "cache_read", "cache_write", "output", "usd", "tokens_per_verified_unit",
                                                            "usd_per_verified_unit", "cache_hit_rate"], ("unit_pass_rate", "repo_pass_rate", "cache_hit_rate")),
           "\n### Parity-matched savings (ours vs baseline)\n", md_table(par, None, ("usd_savings_pct", "parity_unit_pass_rate")),
           "\n## RQ2 - escalation economics\n", md_table(r2, None, ("tier1_pass_rate", "tier2_escalation_rate", "net_pass_rate_lift", "tier2_share_of_tokens",
                                                             "tier2_share_of_usd", "tier2_prefix_cache_hit_rate")),
           "\n## RQ3 - remaining failures\n\n### Unit level (methods with per-unit outcomes)\n", md_table(r3u),
           "\n### Repository level (final state; all methods)\n", md_table(r3r),
           "\n## Open-weight vs frontier cost ratio (tests the ~7-9% estimate)\n", md_table(cr),
           "\n## Measurement-gap diagnostic (offline tokenizer vs billed)\n", md_table(gap, None, ("naive_usd_error_pct",))]
    open(os.path.join(a.out, "report.md"), "w").write("\n".join(md))
    tex = [tex_table(r1, ["experiment", "method", "unit_pass_rate", "total_tokens", "usd", "tokens_per_verified_unit", "usd_per_verified_unit", "cache_hit_rate"],
                     "RQ1: billed tokens and cache-adjusted cost.", "tab:rq1", ("unit_pass_rate", "cache_hit_rate")),
           tex_table(par, ["experiment", "baseline", "match", "parity_unit_pass_rate", "ours_cost", "baseline_cost", "usd_savings_pct"],
                     "RQ1: parity-matched savings.", "tab:rq1parity", ("usd_savings_pct", "parity_unit_pass_rate")),
           tex_table(r2, ["experiment", "tier1_pass_rate", "tier2_escalation_rate", "net_pass_rate_lift", "tier2_share_of_usd", "tier2_prefix_cache_hit_rate"],
                     "RQ2: Tier-2 escalation economics.", "tab:rq2", ("tier1_pass_rate", "tier2_escalation_rate", "net_pass_rate_lift", "tier2_share_of_usd", "tier2_prefix_cache_hit_rate")),
           tex_table(r3r, ["experiment", "method", "pass"] + list(FAILURE_CATEGORIES), "RQ3: repository-level final failure categories.", "tab:rq3"),
           tex_table(gap, ["experiment", "method", "offline_tokens_first_pass_only", "billed_tokens", "effective_cost_equivalent_tokens", "naive_usd_error_pct"],
                     "Measurement gap: offline estimates vs. billed.", "tab:gap", ("naive_usd_error_pct",))]
    open(os.path.join(a.out, "tables.tex"), "w").write("\n".join(tex))
    print(f"wrote {a.out}/report.md, tables.tex and {7} CSVs from {len(runs)} runs")


if __name__ == "__main__":
    main()

"""Benchmark runner:  python -m eval.run_benchmark --experiment frontier_only --n-repos 10"""
from __future__ import annotations
import argparse
import copy
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional

import yaml

from analyzer.prompt_template import load_prompts
from harness.task import discover_tasks, load_task
from harness.verifier import CargoNotFound, Verifier
from telemetry.llm_client import LLMClient, MockAdapter, default_adapters
from telemetry.logger import TelemetryLogger
from telemetry.pricing import PricingTable
from .baselines import METHODS, MethodContext, MethodUnavailable
from .dataset import build_manifest, load_manifest


def load_experiments(path: str) -> Dict[str, Any]:
    with open(path) as fh:
        return yaml.safe_load(fh)


def resolve(cfg: Dict[str, Any], name: str, budget_usd: Optional[float]) -> Dict[str, Any]:
    exp = copy.deepcopy(cfg.get("defaults", {}))
    for k, v in cfg["experiments"][name].items():
        if k == "unit" and isinstance(v, dict):
            exp["unit"] = {**exp.get("unit", {}), **v}
        else:
            exp[k] = v
    if budget_usd is not None:
        exp["max_repo_budget_usd"] = budget_usd
    exp["name"] = name
    return exp


def make_run_id(experiment: str, method: str, budget_usd: Optional[float], sweep: bool) -> str:
    return f"{experiment}__{method}" + (f"__b{budget_usd:g}" if sweep and budget_usd is not None else "")


def run_one(experiment: str, method_name: str, exp: Dict[str, Any], tasks, args, pricing: PricingTable, prompts, sweep: bool) -> Dict[str, Any]:
    run_id = make_run_id(experiment, method_name, exp.get("max_repo_budget_usd"), sweep)
    res_path = os.path.join(args.runs_dir, run_id, "results.json")
    prior: Dict[str, Any] = {}
    if os.path.exists(res_path) and not args.force:
        prior = json.load(open(res_path)).get("repos", {})
    logger = TelemetryLogger(run_id, args.runs_dir, experiment, method_name)
    adapters = default_adapters()
    if args.mock:
        from .mock_policy import ToyMockResponder
        mk = exp.get("mock", {})
        resp = ToyMockResponder(os.path.join(args.mock_solutions), mk.get("tier1_fail"), mk.get("always_fail"))
        adapters = {k: MockAdapter(resp) for k in ("openai", "anthropic", "openai_compatible")}
    llm = LLMClient(pricing, logger, None, adapters)
    ctx = MethodContext(llm=llm, prompts=prompts, run_id=run_id, workspace_root=args.workspace_root, exp=exp,
                        cargo=args.cargo, c2rust=args.c2rust, log=(lambda m: print(m, file=sys.stderr)))
    method = METHODS[method_name]()
    repos: Dict[str, Any] = dict(prior)
    status = "ok"
    for t in tasks:
        if t.name in repos and not args.force:
            print(f"  [skip] {run_id}/{t.name} (already done)")
            continue
        print(f"  [run ] {run_id}/{t.name}")
        try:
            r = method.run_repo(t, ctx)
            repos[t.name] = r.to_dict()
        except MethodUnavailable as e:
            status = f"unavailable: {e}"
            print(f"  [warn] {method_name}: {e}")
            break
        except CargoNotFound as e:
            raise SystemExit(f"error: {e}")
        except Exception as e:  # one bad repo must not kill the experiment
            repos[t.name] = {"repo_name": t.name, "method": method_name, "error": f"{type(e).__name__}: {e}",
                             "verified_units": 0, "function_units_total": 0, "e2e_pass_rate": 0.0, "all_tests_pass": False,
                             "spent_usd": 0.0, "spent_tokens": 0, "units": [], "final_failure_category": "other_compile_error"}
            print(f"  [fail] {t.name}: {type(e).__name__}: {e}", file=sys.stderr)
        _write(res_path, run_id, experiment, method_name, exp, repos, status)
    _write(res_path, run_id, experiment, method_name, exp, repos, status)
    logger.close()
    return {"run_id": run_id, "status": status, "repos": len(repos)}


def _write(path, run_id, experiment, method, exp, repos, status):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump({"run_id": run_id, "experiment": experiment, "method": method, "status": status,
                   "group": exp.get("group", ""), "budget_usd": exp.get("max_repo_budget_usd"),
                   "tier1": exp.get("tier1"), "tier2": exp.get("tier2"), "baseline_model": exp.get("baseline_model"),
                   "unit_caps": exp.get("unit"), "max_repair_attempts": exp.get("max_repair_attempts"),
                   "repos": repos}, fh, indent=2)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run budget-aware C->Rust harness and baselines on CRUST-Bench.")
    ap.add_argument("--experiment", action="append", help="experiment name(s) from experiments.yaml (default: all except mock_demo)")
    ap.add_argument("--methods", help="comma-separated subset of methods")
    ap.add_argument("--config", default="configs/experiments.yaml")
    ap.add_argument("--pricing", default="config/pricing.yaml")
    ap.add_argument("--prompts", default="prompts")
    ap.add_argument("--data-dir", default="data/crust_bench")
    ap.add_argument("--manifest", default="configs/crust_subset_manifest.json")
    ap.add_argument("--n-repos", type=int, default=10)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--rebuild-manifest", action="store_true")
    ap.add_argument("--runs-dir", default="runs")
    ap.add_argument("--workspace-root", default="workspaces")
    ap.add_argument("--cargo", default="cargo")
    ap.add_argument("--c2rust", default="c2rust")
    ap.add_argument("--force", action="store_true", help="re-run repos already present in results.json")
    ap.add_argument("--mock", action="store_true", help="offline scripted models on the bundled toy task (telemetry is SIMULATED)")
    ap.add_argument("--mock-solutions", default="examples/toy_task/mock_solutions.json")
    a = ap.parse_args(argv)

    cfg = load_experiments(a.config)
    pricing = PricingTable.from_yaml(a.pricing)
    prompts = load_prompts(a.prompts)
    if a.mock:
        a.data_dir, a.manifest = "examples", os.path.join(a.runs_dir, "mock_manifest.json")
        a.experiment = a.experiment or ["mock_demo"]
    manifest = build_manifest(a.data_dir, a.n_repos, a.manifest, a.seed, a.rebuild_manifest)
    tasks = [load_task(m.path, m.name) for m in manifest]
    print(f"{len(tasks)} repositories in subset ({a.manifest})")
    exps = a.experiment or [e for e in cfg["experiments"] if e != "mock_demo"]
    methods = a.methods.split(",") if a.methods else cfg.get("methods", list(METHODS))
    for m in methods:
        if m not in METHODS:
            raise SystemExit(f"unknown method {m}; choose from {list(METHODS)}")
    # fail fast if there is no toolchain (except the mock path, whose test-double cargo may be passed explicitly)
    try:
        Verifier(".", a.cargo)
    except CargoNotFound as e:
        raise SystemExit(f"error: {e}")
    summary = []
    for name in exps:
        sweep = cfg["experiments"][name].get("budget_sweep")
        levels = sweep or [None]
        for b in levels:
            exp = resolve(cfg, name, b)
            for m in methods:
                print(f"== {name} / {m} / budget={exp.get('max_repo_budget_usd')}")
                summary.append(run_one(name, m, exp, tasks, a, pricing, prompts, bool(sweep)))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

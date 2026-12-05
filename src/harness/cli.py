"""`python -m harness.cli --task <dir>` : run the two-tier harness on a single task."""
from __future__ import annotations
import argparse
import json
import os
import time

import yaml

from analyzer.prompt_template import load_prompts
from telemetry.budget import BudgetController, UnitBudget
from telemetry.llm_client import LLMClient
from telemetry.logger import TelemetryLogger
from telemetry.pricing import PricingTable
from .migrator import MigrationConfig, TwoTierMigrator
from .task import load_task
from .verifier import Verifier


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--tier1", required=True)
    ap.add_argument("--tier2")
    ap.add_argument("-K", "--max-repair", type=int, default=1)
    ap.add_argument("--max-usd", type=float, default=1.0)
    ap.add_argument("--max-tokens", type=int, default=400000)
    ap.add_argument("--max-input", type=int, default=12000)
    ap.add_argument("--max-output", type=int, default=2048)
    ap.add_argument("--pricing", default="config/pricing.yaml")
    ap.add_argument("--prompts", default="prompts")
    ap.add_argument("--runs-dir", default="runs")
    ap.add_argument("--cargo", default="cargo")
    ap.add_argument("--run-id", default=None)
    a = ap.parse_args(argv)
    run_id = a.run_id or time.strftime("cli_%Y%m%d_%H%M%S")
    task = load_task(a.task)
    ub = UnitBudget(a.max_input, a.max_output)
    budget = BudgetController(a.max_usd, a.max_tokens, ub)
    pricing = PricingTable.from_yaml(a.pricing)
    logger = TelemetryLogger(run_id, a.runs_dir, "cli", "ours_budget_harness")
    llm = LLMClient(pricing, logger, budget)
    cfg = MigrationConfig(a.tier1, a.tier2, a.max_repair, ub)
    m = TwoTierMigrator(task, llm, load_prompts(a.prompts), cfg, lambda p: Verifier(p, a.cargo), run_id, budget=budget)
    res = m.run()
    out = os.path.join(a.runs_dir, run_id, "results.json")
    with open(out, "w") as fh:
        json.dump({"run_id": run_id, "method": cfg.method_name, "repos": {task.name: res.to_dict()}}, fh, indent=2)
    print(json.dumps({k: res.to_dict()[k] for k in ("repo_name", "verified_units", "function_units_total", "e2e_pass_rate",
                                                     "all_tests_pass", "spent_usd", "spent_tokens")}, indent=2))
    print("results ->", out)


if __name__ == "__main__":
    main()

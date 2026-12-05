from __future__ import annotations
from harness.migrator import MigrationConfig, RepoResult, TwoTierMigrator
from telemetry.budget import UnitBudget
from .base import Method, MethodContext


class OursBudgetHarness(Method):
    name = "ours_budget_harness"

    def run_repo(self, task, ctx: MethodContext) -> RepoResult:
        e = ctx.exp
        budget = ctx.repo_budget(whole_repo=False)
        cfg = MigrationConfig(tier1_model=e["tier1"], tier2_model=e.get("tier2"),
                              max_repair_attempts=int(e.get("max_repair_attempts", 1)),
                              unit_budget=budget.unit_budget, allow_unsafe=bool(e.get("allow_unsafe", False)),
                              method_name=self.name)
        m = TwoTierMigrator(task, ctx.llm, ctx.prompts, cfg, ctx.verifier_factory(), ctx.run_id, ctx.workspace_root,
                            budget=budget, log=ctx.log)
        return m.run()

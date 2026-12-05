from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

from analyzer.prompt_template import PromptTemplate
from harness.migrator import RepoResult
from harness.verifier import Verifier
from telemetry.budget import BudgetController, UnitBudget
from telemetry.llm_client import LLMClient


class MethodUnavailable(RuntimeError):
    """Raised when an external dependency of a baseline (e.g. the c2rust binary) is missing."""


@dataclass
class MethodContext:
    llm: LLMClient                              # un-budgeted client; each method binds its own per-repo budget
    prompts: Dict[str, PromptTemplate]
    run_id: str
    workspace_root: str
    exp: Dict[str, Any]                         # resolved experiment settings
    cargo: str = "cargo"
    log: Callable[[str], None] = print
    c2rust: str = "c2rust"

    def verifier_factory(self):
        return lambda path: Verifier(path, self.cargo, float(self.exp.get("compile_timeout", 60)),
                                     float(self.exp.get("test_timeout", 120)), bool(self.exp.get("cargo_offline", False)))

    def repo_budget(self, whole_repo: bool) -> BudgetController:
        """Same repository ceilings for every method; per-call caps differ (per-unit vs whole-repo prompts)."""
        e = self.exp
        if whole_repo:
            ub = UnitBudget(int(e.get("baseline_max_input_tokens", 200000)), int(e.get("baseline_max_output_tokens", 8192)))
        else:
            ub = UnitBudget(int(e["unit"]["max_input_tokens"]), int(e["unit"]["max_output_tokens"]))
        return BudgetController(e.get("max_repo_budget_usd"), e.get("max_repo_total_tokens"), ub)


class Method:
    name = "method"

    def run_repo(self, task, ctx: MethodContext) -> RepoResult:  # pragma: no cover - interface
        raise NotImplementedError

"""Hard budget enforcement (per-unit caps + per-repository ceilings)."""
from __future__ import annotations
import threading
from dataclasses import dataclass
from typing import Optional


class BudgetExhaustedError(RuntimeError):
    def __init__(self, message: str, scope: str = "repo", spent_usd: float = 0.0, spent_tokens: int = 0):
        super().__init__(message)
        self.scope, self.spent_usd, self.spent_tokens = scope, spent_usd, spent_tokens


@dataclass
class UnitBudget:
    max_input_tokens: int = 12000
    max_output_tokens: int = 2048


class BudgetController:
    """Tracks cumulative spend for ONE repository. Create one controller per (method, repo)."""

    def __init__(self, max_repo_budget_usd: Optional[float] = None, max_repo_total_tokens: Optional[int] = None,
                 unit_budget: Optional[UnitBudget] = None):
        self.max_repo_budget_usd = max_repo_budget_usd
        self.max_repo_total_tokens = max_repo_total_tokens
        self.unit_budget = unit_budget or UnitBudget()
        self.spent_usd = 0.0
        self.spent_tokens = 0
        self.calls = 0
        self._lock = threading.Lock()

    # --- pre-flight -------------------------------------------------------------------------
    def clamp_output(self, requested: Optional[int]) -> int:
        cap = self.unit_budget.max_output_tokens
        return min(requested, cap) if requested else cap

    def check_before_call(self, est_input_tokens: int, max_output_tokens: int, price=None) -> None:
        """Raise BudgetExhaustedError if the worst-case cost of this call would breach a ceiling.

        Worst case = all input at the uncached rate + the full max_output_tokens at the output rate.
        """
        with self._lock:
            if self.max_repo_total_tokens is not None:
                if self.spent_tokens + est_input_tokens + max_output_tokens > self.max_repo_total_tokens:
                    raise BudgetExhaustedError(
                        f"token ceiling: spent {self.spent_tokens} + worst-case {est_input_tokens + max_output_tokens} "
                        f"> {self.max_repo_total_tokens}", "repo_tokens", self.spent_usd, self.spent_tokens)
            if self.max_repo_budget_usd is not None and price is not None:
                worst = (est_input_tokens * price.uncached_input_per_1m + max_output_tokens * price.output_per_1m) / 1e6
                if self.spent_usd + worst > self.max_repo_budget_usd:
                    raise BudgetExhaustedError(
                        f"USD ceiling: spent ${self.spent_usd:.5f} + worst-case ${worst:.5f} > ${self.max_repo_budget_usd:.5f}",
                        "repo_usd", self.spent_usd, self.spent_tokens)

    def record(self, usd: float, tokens: int) -> None:
        with self._lock:
            self.spent_usd += usd
            self.spent_tokens += tokens
            self.calls += 1

    # --- reporting ----------------------------------------------------------------------------
    @property
    def remaining_usd(self) -> Optional[float]:
        return None if self.max_repo_budget_usd is None else max(0.0, self.max_repo_budget_usd - self.spent_usd)

    @property
    def remaining_tokens(self) -> Optional[int]:
        return None if self.max_repo_total_tokens is None else max(0, self.max_repo_total_tokens - self.spent_tokens)

    def summary(self) -> str:
        u = "unbounded" if self.max_repo_budget_usd is None else f"${self.max_repo_budget_usd:.4f}"
        t = "unbounded" if self.max_repo_total_tokens is None else f"{self.max_repo_total_tokens:,} tokens"
        return f"max {u} / {t} for this repository"

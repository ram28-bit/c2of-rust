"""Two-tier, leaves-first, budget-aware C->Rust migration orchestrator."""
from __future__ import annotations
import time
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional

from analyzer.c_parser import CProject, parse_c_project
from analyzer.context_builder import ContextBuilder
from analyzer.dep_graph import DependencyGraph, build_dependency_graph
from analyzer.models import TranslationUnit
from analyzer.prompt_template import PromptTemplate
from analyzer.rust_skeleton import RustSkeleton, snake
from telemetry.budget import BudgetController, BudgetExhaustedError, UnitBudget
from telemetry.llm_client import LLMClient, LLMRequest, user_msg
from .scoring import RepoScore, score_workspace
from .taxonomy import classify_failure, classify_from_score
from .verifier import Verifier, VerificationResult
from .workspace import Workspace, extract_rust_code

VERIFIED_TIER1, VERIFIED_TIER2, SKELETON_PROVIDED, FAILED = "VERIFIED_TIER1", "VERIFIED_TIER2", "SKELETON_PROVIDED", "FAILED"


@dataclass
class MigrationConfig:
    tier1_model: str
    tier2_model: Optional[str] = None           # None => single-tier (repairs, if any, reuse tier1_model)
    max_repair_attempts: int = 1                # K
    unit_budget: UnitBudget = field(default_factory=UnitBudget)
    allow_unsafe: bool = False
    max_diag_chars: int = 3000
    method_name: str = "ours_budget_harness"


@dataclass
class UnitOutcome:
    unit_id: str
    group_id: str
    kind: str
    status: str = FAILED
    tier_resolved: Optional[str] = None         # tier1 | tier2 | None
    repair_attempts: int = 0
    evidence: str = ""                          # tests | compile_only | skeleton
    failure_category: Optional[str] = None
    topo_depth: int = 0
    budget_truncated: bool = False
    pruned_tokens: int = 0
    notes: List[str] = field(default_factory=list)


@dataclass
class RepoResult:
    repo_name: str
    method: str
    outcomes: List[UnitOutcome]
    score: RepoScore
    spent_usd: float = 0.0
    spent_tokens: int = 0
    budget_exhausted: bool = False
    seconds: float = 0.0
    n_units: int = 0
    extra: Dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        d = {"repo_name": self.repo_name, "method": self.method, "spent_usd": self.spent_usd,
             "spent_tokens": self.spent_tokens, "budget_exhausted": self.budget_exhausted,
             "seconds": round(self.seconds, 2), "n_units": self.n_units,
             "units": [asdict(o) for o in self.outcomes], "score": self.score.to_dict(), **self.extra}
        d["final_failure_category"] = classify_from_score(self.score.to_dict(), self.budget_exhausted)
        d["verified_units"] = self.score.verified_units
        d["function_units_total"] = self.score.function_units_total
        d["e2e_pass_rate"] = self.score.e2e_pass_rate
        d["all_tests_pass"] = self.score.all_tests_pass
        d["online_verified_units"] = sum(1 for o in self.outcomes if o.status in (VERIFIED_TIER1, VERIFIED_TIER2) and o.kind == "function")
        return d


class TwoTierMigrator:
    def __init__(self, task, llm: LLMClient, prompts: Dict[str, PromptTemplate], cfg: MigrationConfig,
                 verifier_factory=None, run_id: str = "run", workspace_root: str = "workspaces",
                 budget: Optional[BudgetController] = None, log=print):
        self.task, self.llm, self.prompts, self.cfg, self.log = task, llm, prompts, cfg, log
        self.ws = Workspace(task, run_id, workspace_root)
        self.project: CProject = parse_c_project(self.ws.path + "/c_src")
        self.dg: DependencyGraph = build_dependency_graph(self.project)
        self.skeleton = RustSkeleton(self.ws.path)                 # pristine: frozen prefix + dependency signatures
        self.t1 = prompts["tier1_unit_translation"]
        self.t2 = prompts["tier2_escalation_repair"]
        self.ctx = ContextBuilder(self.project, self.dg, self.skeleton, self.t1, task.name)
        _ = self.ctx.skeleton_text                                 # freeze the cacheable prefix before any splice
        self.budget = budget or llm.budget or BudgetController(unit_budget=cfg.unit_budget)
        self.llm = llm.with_budget(self.budget)
        self.verifier = (verifier_factory or (lambda p: Verifier(p)))(self.ws.path)

    # ---------------------------------------------------------------- helpers
    def _filters(self, units: List[TranslationUnit]) -> List[str]:
        names = []
        for u in units:
            hits = self.skeleton.lookup(u)
            names.append(hits[0].item.name if hits else snake(u.name))
        # precise: tests that actually call these functions; fall back to name substring
        tests = self.ws.tests_for_names(names, [u.name for u in units])
        return tests or sorted(set(names))

    def _default_file(self, units: List[TranslationUnit]) -> str:
        for u in units:
            hits = self.skeleton.lookup(u)
            if hits:
                return hits[0].file
        return "src/lib.rs"

    def _complete(self, payload, model: str, tier: str, turn: int) -> str:
        req = LLMRequest(model_id=model, system=payload.system_prefix,
                         messages=[user_msg([(payload.skeleton_prefix, True), (payload.suffix, False)])],
                         max_output_tokens=payload.output_token_cap, repo_name=self.task.name, unit_id=payload.unit_id,
                         tier=tier, turn_index=turn, budget_truncated=payload.budget_truncated, method_name=self.cfg.method_name)
        return self.llm.complete(req).text

    # ---------------------------------------------------------------- main loop
    def run(self) -> RepoResult:
        t0 = time.time()
        outcomes: List[UnitOutcome] = []
        exhausted = False
        ub = self.cfg.unit_budget
        for group in self.dg.schedule:
            members = [self.project.units[m] for m in group.unit_ids]
            targets = [u for u in members if u.kind == "function" or not self.skeleton.has_declaration(u)]
            base = {u.unit_id: UnitOutcome(u.unit_id, group.group_id, u.kind, topo_depth=group.topo_depth) for u in members}
            for u in members:
                if u not in targets:
                    base[u.unit_id].status, base[u.unit_id].evidence = SKELETON_PROVIDED, "skeleton"
            if not targets:
                outcomes += list(base.values())
                continue
            if exhausted:
                self.ws.stub_functions(targets)
                for u in targets:
                    o = base[u.unit_id]
                    o.status, o.failure_category = FAILED, "timeout_or_budget_exceeded"
                    o.notes.append("skipped: repository budget exhausted")
                outcomes += list(base.values())
                continue
            try:
                self._process_group(group.group_id, members, targets, base, ub)
            except BudgetExhaustedError as e:
                exhausted = True
                self.log(f"[budget] {e}")
                for u in targets:
                    o = base[u.unit_id]
                    if o.status != FAILED or not o.failure_category:
                        o.status, o.failure_category = FAILED, "timeout_or_budget_exceeded"
                        o.notes.append(str(e))
            outcomes += list(base.values())
        score = score_workspace(self.ws, self.project, self.verifier)
        return RepoResult(self.task.name, self.cfg.method_name, outcomes, score, self.budget.spent_usd,
                          self.budget.spent_tokens, exhausted, time.time() - t0, len(self.project.units),
                          extra={"n_calls": self.budget.calls})

    def _process_group(self, gid: str, members, targets, base: Dict[str, UnitOutcome], ub: UnitBudget) -> None:
        cfg = self.cfg
        filters = self._filters(targets)
        default_file = self._default_file(targets)
        pristine: Dict[str, str] = {}

        def mark(status, tier, evidence, attempts):
            for u in targets:
                o = base[u.unit_id]
                o.status, o.tier_resolved, o.evidence, o.repair_attempts = status, tier, evidence, attempts

        def fail(category, notes=""):
            self.ws.restore(pristine)
            self.ws.stub_functions(targets)
            for u in targets:
                o = base[u.unit_id]
                o.status, o.failure_category, o.tier_resolved = FAILED, category, None
                if notes:
                    o.notes.append(notes)

        def attempt(code: Optional[str]):
            """splice + verify. Returns (verification, category_if_failed)."""
            if not code:
                return None, "other_compile_error", "model returned no ```rust block"
            sr = self.ws.splice(code, default_file, allow_unsafe=cfg.allow_unsafe)
            if not sr.ok:
                cat = classify_failure(None, used_unsafe=sr.used_unsafe and "unsafe" in sr.reason,
                                       signature_violation=("signature" in sr.reason or "removed" in sr.reason or "protected" in sr.reason))
                return None, cat, f"splice rejected: {sr.reason}"
            for rel, txt in sr.backups.items():
                pristine.setdefault(rel, txt)
            v = self.verifier.verify_unit(filters)
            if v.passed:
                return v, None, ""
            return v, classify_failure(v), v.prompt_text(cfg.max_diag_chars)

        # ---- Tier 1
        p1 = self.ctx.build_unit_context(gid, ub.max_input_tokens, ub.max_output_tokens, self.t1)
        for u in targets:
            base[u.unit_id].budget_truncated, base[u.unit_id].pruned_tokens = p1.budget_truncated, p1.pruned_tokens
        text = self._complete(p1, cfg.tier1_model, "tier1", 0)
        code = extract_rust_code(text)
        v, cat, diag = attempt(code)
        if v is not None and v.passed:
            mark(VERIFIED_TIER1, "tier1", v.evidence, 0)
            return
        candidate = code or text

        # ---- Tier 2 (only after a Tier-1 failure), bounded by K
        K = max(0, cfg.max_repair_attempts)
        model2 = cfg.tier2_model or cfg.tier1_model
        tier_label = "tier2" if cfg.tier2_model else "repair"
        last_cat = cat
        for k in range(1, K + 1):
            extra = {"failed_rust_candidate": candidate, "compiler_and_test_errors": diag,
                     "repair_turn": k, "max_repair_turns": K}
            p2 = self.ctx.build_unit_context(gid, ub.max_input_tokens, ub.max_output_tokens, self.t2, extra)
            try:
                text2 = self._complete(p2, model2, tier_label, k)
            except BudgetExhaustedError:
                fail("timeout_or_budget_exceeded", "budget exhausted before repair")
                raise
            code2 = extract_rust_code(text2)
            v, cat2, diag2 = attempt(code2)
            if v is not None and v.passed:
                mark(VERIFIED_TIER2, "tier2" if cfg.tier2_model else "tier1", v.evidence, k)
                return
            candidate, diag, last_cat = (code2 or text2), diag2, cat2
        # ---- graceful stub fallback
        fail(last_cat or "other_compile_error", diag[:300])
        for u in targets:
            base[u.unit_id].repair_attempts = K

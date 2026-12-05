# Budget-Aware C-to-Rust Migration Harness — Complete Prompt Pack

This archive contains all **Engineering Build Prompts** (to construct the codebase with an AI coding agent such as Claude Code, Cursor, or Windsurf) and **Runtime System/User Prompts** (embedded inside the harness and baselines) for evaluating a **budget-aware, two-tier, cache-aligned C-to-Rust migration harness** on **CRUST-Bench**.

## Research Objectives Covered
1. **RQ1 (Token & Cost Savings at Parity):** Measure exact billed tokens (uncached input, cache read, cache write, output) and cache-adjusted USD cost per verified unit at equal functional pass-rate parity against:
   - `baseline_gen_repair` (Generate-then-repair loop)
   - `baseline_c2saferrust` (C2Rust + reverse-topological AST slicing + LLM unsafe-to-safe refactoring)
   - `baseline_single_agent` (Tool-using coding agent given the exact same total budget)
2. **RQ2 (Escalation Cost vs. Gain):** Quantify Tier-2 frontier escalation overhead (token share, prefix-cache behavior, repair turn count) relative to unit and full-repo pass-rate gains over Tier-1 (including open-weight models such as Qwen2.5-Coder / DeepSeek-V3).
3. **RQ3 (Remaining Failure Taxonomy):** Categorize residual verification failures (`borrow_checker`, `type_signature_mismatch`, `lifetime_error`, `unsafe_required`, `test_assertion_failure`, `budget_exceeded`).

---

## Directory Structure

```text
c2rust_budget_harness_prompts/
├── README.md
├── 01_build_prompts/
│   ├── 01_scaffold_and_dependency_analyzer.md
│   ├── 02_cache_aware_billing_telemetry.md
│   ├── 03_two_tier_migration_orchestrator.md
│   └── 04_crust_bench_eval_and_baselines.md
├── 02_runtime_prompts/
│   ├── tier1_unit_translation.txt
│   ├── tier2_escalation_repair.txt
│   ├── baseline_gen_repair.txt
│   ├── baseline_single_agent_system.txt
│   └── baseline_c2saferrust_refactor.txt
└── 03_configs/
    └── pricing.yaml
```

---

## Execution Workflow

### Phase 1: Build the Repository (Sequential Coding-Agent Prompts)
Feed the files in `01_build_prompts/` one by one to your coding agent inside an empty project repository:
1. **`01_scaffold_and_dependency_analyzer.md`**: Creates `src/analyzer/` to parse C projects into discrete units, resolve cycles via SCCs, emit a leaves-first schedule, slice Rust interface skeletons, and enforce per-unit context token budgets.
2. **`02_cache_aware_billing_telemetry.md`**: Creates `src/telemetry/` to capture exact API billing tokens (including provider prompt-cache hits/writes) across OpenAI, Anthropic, and OpenAI-compatible open-weight endpoints (vLLM/OpenRouter).
3. **`03_two_tier_migration_orchestrator.md`**: Creates `src/harness/` implementing bottom-up translation, isolated `cargo check`/`cargo test` verification, conditional Tier-2 escalation, `todo!()` fallback stubbing, and failure classification.
4. **`04_crust_bench_eval_and_baselines.md`**: Creates `src/eval/` implementing the stratified CRUST-Bench runner, the three budget-matched baselines, open-weight vs. frontier model matrices, and RQ1–RQ3 summary table generators.

### Phase 2: Runtime Prompt Templates
Place the templates in `02_runtime_prompts/` under `prompts/` in your generated repository. Notice how `tier1_unit_translation.txt` and `tier2_escalation_repair.txt` share an identical **System Prefix** and **Repo-Level Rust Interface Skeleton Prefix** to maximize provider prefix-cache hits across units and escalations.

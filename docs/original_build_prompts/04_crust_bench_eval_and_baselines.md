# Build Prompt 04: CRUST-Bench Evaluation Suite & Baseline Runners

## Objective
Build the benchmark evaluation orchestrator (`src/eval/run_benchmark.py`) and research question analysis pipeline (`src/eval/analyze_rqs.py`) to evaluate our budget-aware harness on a stratified subset of **CRUST-Bench** against three baselines under matched budget constraints.

## Requirements

1. **Stratified CRUST-Bench Subset Loader (`src/eval/dataset.py`)**:
   - Load CRUST-Bench tasks from a configurable local checkout (`data/crust_bench/`).
   - Provide a deterministic stratified sampler (`select_subset(n_repos, seed=42)`) that balances repositories across:
     - Codebase size / unit count (small: 3–8 units, medium: 9–20 units, large: 21+ units)
     - C complexity features (pointer-heavy data structures, manual memory management, string/buffer parsing, algorithmic/numeric routines)
   - Save the exact manifest (`configs/crust_subset_manifest.json`) so all baselines run on identical tasks.

2. **Four Comparable Runners (`src/eval/baselines/`)**:
   All runners must route every LLM call through `src/telemetry/` so cache-aware billing and turn counts are recorded identically:
   - **`ours_budget_harness`**: Leaves-first schedule, signature-only dependency context, per-unit token caps, conditional Tier-2 escalation.
   - **`baseline_gen_repair`**: Translates whole files or full repo in one pass (`prompts/baseline_gen_repair.txt`), runs `cargo check`/`cargo test`, and feeds full compiler/test errors back in an iterative repair loop until tests pass or the matched total repository token/USD budget is exhausted.
   - **`baseline_c2saferrust`**: Wraps C2SaferRust's public pipeline:
     1. Run `c2rust transpile` (0 LLM tokens, logged as pre-processing step).
     2. Perform reverse-topological AST slicing of the unsafe C2Rust output.
     3. Invoke the LLM (`prompts/baseline_c2saferrust_refactor.txt`) via our `src/telemetry/` client to refactor each unsafe slice into safe Rust, verifying with `cargo check`/`cargo test` under the same budget ceiling.
   - **`baseline_single_agent`**: Gives a tool-using coding agent (`prompts/baseline_single_agent_system.txt`) access to `list_files`, `read_file`, `write_file`, and `run_cargo_test` tools with the exact same total repository token/dollar budget ceiling as `ours_budget_harness`.

3. **Model Matrix & Open-Weight Comparison (`configs/experiments.yaml`)**:
   - Configure experiment grids supporting:
     - Frontier-only Tier-1 + Tier-2 (e.g., Haiku/GPT-4o-mini -> Sonnet/GPT-4o)
     - Open-weight Tier-1 + Frontier Tier-2 (e.g., `Qwen2.5-Coder-32B` or `DeepSeek-V3` -> Frontier Tier-2)
     - Open-weight-only single-tier control
   - Automatically compute the cost ratio (`open_weight_run_usd / frontier_run_usd`) to test whether the ~7–9% open-weight cost estimate holds under actual cache-aware billing and real turn counts.

4. **Research Question Analysis & Reporting (`src/eval/analyze_rqs.py`)**:
   - Read `runs/*/telemetry.jsonl` and `runs/*/results.json` to generate CSV + publication-ready Markdown/LaTeX tables answering:
     - **RQ1 (Savings at Equal Parity):** Interpolate/match functional pass rates across methods and report billed tokens saved (split by uncached input, cache read, output) and USD saved per verified unit.
     - **RQ2 (Escalation Economics):** Report Tier-1 pass rate, Tier-2 escalation rate, Tier-2 share of total billed tokens/cost, prefix-cache hit rate during escalation, and net pass-rate lift.
     - **RQ3 (Failure Taxonomy):** Cross-tabulate remaining failure categories across baselines and open-weight vs. frontier tiers.
     - **Measurement Gap Diagnostic:** Compare offline tokenizer token counts against actual billed & cache-discounted tokens to quantify the distortion from ignoring cache pricing and turn count.

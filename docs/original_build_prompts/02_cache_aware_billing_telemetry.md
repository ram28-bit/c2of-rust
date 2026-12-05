# Build Prompt 02: Cache-Aware API Billing Telemetry & Budget Controller

## Objective
Build a unified LLM client and billing telemetry layer (`src/telemetry/`) that logs **actual API billing fields** (including prompt cache reads and cache writes) rather than offline tokenizer estimates, and enforces per-unit and per-repository budgets.

## Requirements

1. **Unified Provider Adapter (`src/telemetry/llm_client.py`)**:
   - Support:
     - **OpenAI API** (`prompt_tokens`, `completion_tokens`, `prompt_tokens_details.cached_tokens`).
     - **Anthropic API** (`input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`), automatically attaching `cache_control: {"type": "ephemeral"}` breakpoints to the static system prefix and the repo-level Rust skeleton prefix.
     - **OpenAI-Compatible Open-Weight Endpoints** (vLLM, OpenRouter, Together, DeepSeek, Qwen-Coder), normalizing cached-token fields when reported and cleanly defaulting to `0` when prefix caching is unsupported.
   - Load runtime prompt templates from `prompts/` (`tier1_unit_translation.txt`, `tier2_escalation_repair.txt`, etc.).

2. **Exact Billing Telemetry Logger (`src/telemetry/logger.py`)**:
   - Persist every single LLM API call immediately (append-only JSONL + SQLite mirror at `runs/{run_id}/telemetry.jsonl` and `runs/{run_id}/telemetry.db`) with schema:
     - `call_id`, `timestamp_utc`, `run_id`, `experiment_name`, `method_name`
     - `repo_name`, `unit_id`, `tier` (`"tier1"`, `"tier2"`, `"repair"`, or `"agent"`), `model_id`, `provider`, `turn_index`
     - `billed_uncached_input_tokens`
     - `billed_cache_read_tokens`
     - `billed_cache_write_tokens`
     - `billed_output_tokens`
     - `total_billed_tokens`
     - `usd_cost`
     - `latency_ms`, `budget_truncated`, `finish_reason`

3. **Configurable Cache-Aware Pricing (`config/pricing.yaml` & `src/telemetry/pricing.py`)**:
   - Compute `usd_cost` using per-1M-token rates for `uncached_input`, `cache_read`, `cache_write`, and `output` for every configured frontier and open-weight model.
   - Include a clear separation between raw token counts and cache-adjusted effective tokens (`effective_cost_equivalent_tokens`) so your paper can show how cache discounts and turn count alter cost conclusions compared to naive tokenizer counts.

4. **Hard Budget Controller (`src/telemetry/budget.py`)**:
   - Enforce per-unit `max_input_tokens` and `max_output_tokens` (passing `max_tokens` to the API and truncating context beforehand).
   - Track cumulative spend/tokens per repository against `max_repo_budget_usd` and `max_repo_total_tokens`.
   - Raise a typed `BudgetExhaustedError` cleanly before dispatching a call that would breach the repository ceiling.

5. **Efficiency Metrics Aggregator (`src/telemetry/metrics.py`)**:
   - Implement `compute_efficiency_metrics(run_id)` returning:
     - Billed tokens broken down by `uncached_input`, `cache_read`, `cache_write`, and `output`.
     - **Tokens per verified unit**: `total_billed_tokens / verified_units_count`.
     - **Cache-adjusted USD per verified unit**: `total_usd_cost / verified_units_count`.
     - **Cache hit rate**: `cache_read_tokens / (uncached_input_tokens + cache_read_tokens + cache_write_tokens)`.
     - Mean/median turn count per unit and escalation rate (`tier2_calls / total_units`).

6. **Tests (`tests/test_telemetry.py`)**:
   - Mock OpenAI, Anthropic, and vLLM usage payloads (with and without cache hits) and verify exact cost calculation, JSONL/SQLite persistence, `BudgetExhaustedError` triggers, and `tokens_per_verified_unit` aggregation.

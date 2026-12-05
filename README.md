# Budget-Aware C-to-Rust Migration Harness

> **Research prototype.** Read [Verification status](#verification-status) and [Known issues](#known-issues) before running a study.

This repository translates C libraries into Rust one unit at a time, dependencies first. Mutually recursive units are translated together as a group. A first-tier model translates each unit or group, and the result is checked with `cargo check` and `cargo test`. Only failures are escalated to a second-tier model, which gets a bounded number of repair attempts. A unit that still fails is replaced by a `todo!()` stub that keeps its signature, so the rest of the crate can still build.

Candidate code cannot change the tests, the build files or the public signatures of the Rust skeleton; such candidates are reverted. Every model call is logged with the token counts its provider reports, and every repository run is capped in USD and in total tokens. The repository also includes an evaluation suite for CRUST-Bench, which runs the harness and three baselines under the same ceilings and produces tables for three research questions.

## Requirements

| Requirement | Needed for |
|---|---|
| Python 3.10 or newer, and `pip install -r requirements.txt` | Everything |
| GNU `make` | The `make` targets (each command can also be run directly) |
| Rust toolchain (`cargo`, via [rustup](https://rustup.rs)) | Real compilation and tests; not needed for `make test` or `make demo` |
| `c2rust` | The `baseline_c2saferrust` method |
| API keys for the providers in your experiments | Live study runs |
| `tiktoken` (optional) | Offline token estimates; otherwise a character-count heuristic is used |
| Linux, macOS or WSL | The test suite runs a Python script in place of `cargo`, which requires a POSIX environment |

## Quick start

```bash
pip install -r requirements.txt
make test     # unit and integration tests; no network or Rust toolchain needed
make demo     # offline dry run on a toy task, with scripted models and a cargo test double
```

`make demo` writes run data to `runs/` and the analysis to `reports/report.md`. Its numbers are simulated, and it compiles no Rust. `make toy-real` runs the same toy task with the `cargo` on your PATH; read [Known issues](#known-issues) before using it.

## Running a study

### Configure

Export the credentials for the providers your experiments use:

```bash
export ANTHROPIC_API_KEY=...
export OPENAI_API_KEY=...
export OPENAI_COMPAT_BASE_URL=https://openrouter.ai/api/v1   # or your vLLM endpoint
export OPENAI_COMPAT_API_KEY=...
```

`config/pricing.yaml` lists each model with its provider (`openai`, `anthropic` or `openai_compatible`), which selects the API adapter, and its prices per million tokens. Every model ID used in an experiment needs an entry there. The prices below are examples; check current values.

```yaml
models:
  claude-sonnet-4-5:
    provider: anthropic
    uncached_input_per_1m: 3.00
    cache_read_per_1m: 0.30
    cache_write_per_1m: 3.75
    output_per_1m: 15.00
```

Place CRUST-Bench tasks under `data/crust_bench/`, one directory per task. Each task needs a `cproject/` directory with the C sources and headers, and an `rbench/` directory containing the Rust skeleton crate (`Cargo.toml`, `src/`, `tests/`). The benchmark is not included, and the directory names can be changed in `src/harness/task.py`.

`configs/experiments.yaml` defines the experiments. Each names a first-tier model and a second-tier model (`tier2: null` repairs with the first-tier model), and may define a `budget_sweep`, a list of per-repository budget levels. The `defaults` section sets the per-unit caps (`unit.max_input_tokens`, `unit.max_output_tokens`) and the per-repository ceilings (`max_repo_budget_usd`, `max_repo_total_tokens`).

### Run

```bash
PYTHONPATH=src python3 -m eval.run_benchmark --n-repos 10
PYTHONPATH=src python3 -m eval.analyze_rqs --runs-dir runs --out reports
```

The first command samples a subset of the tasks, stratified by size and dominant C feature, using a fixed seed (42 by default). It saves the subset to `configs/crust_subset_manifest.json` and then runs every experiment (except the offline `mock_demo`) with every method in the configuration. Completed repositories are skipped on re-runs. `scripts/run_all.sh` runs both steps in sequence; set `N` to change the subset size.

| Option | Purpose |
|---|---|
| `--experiment NAME` | Run only this experiment (repeatable) |
| `--methods A,B` | Run only these methods |
| `--n-repos N`, `--seed S` | Size and seed of the subset |
| `--rebuild-manifest` | Re-sample the subset |
| `--force` | Recompute repositories that already have results (see [Known issues](#known-issues)) |
| `--cargo PATH`, `--c2rust PATH` | Locations of the `cargo` and `c2rust` binaries |

The default configuration has a worst-case spend of about $100, because each repository run is capped at the budget levels in `configs/experiments.yaml`. Start with a small run:

```bash
PYTHONPATH=src python3 -m eval.run_benchmark --experiment frontier_only --methods ours_budget_harness --n-repos 2
```

To run the harness on a single task:

```bash
PYTHONPATH=src python3 -m harness.cli --task examples/toy_task \
    --tier1 claude-haiku-4-5 --tier2 claude-sonnet-4-5 --max-usd 0.25
```

This makes live API calls and needs a Rust toolchain.

## Methods

| Method ID | Description |
|---|---|
| `ours_budget_harness` | The harness. Tier-1 translates each unit; Tier-2 repairs failed units, with at most `max_repair_attempts` attempts |
| `baseline_gen_repair` | Generates the whole repository, then repairs it using the compiler and test output |
| `baseline_c2saferrust` | Transpiles with `c2rust`, then uses an LLM to refactor each slice from unsafe to safe Rust. This re-implements the C2SaferRust recipe; it is not the original tool |
| `baseline_single_agent` | A tool-using agent that lists, reads and writes files and runs `cargo test` |

All methods run under the same per-repository USD and token ceilings. The two whole-repository baselines (`baseline_gen_repair` and `baseline_single_agent`) also get larger per-call limits (`baseline_max_input_tokens` and `baseline_max_output_tokens`), because a whole crate does not fit a per-unit cap.

## Outputs and analysis

Each run writes to `runs/<experiment>__<method>[__b<budget>]/`. The budget suffix appears only for experiments with a budget sweep.

| File | Contents |
|---|---|
| `telemetry.jsonl` | One record per model call: billed tokens, cost, latency and tier |
| `telemetry.db` | The same records in SQLite |
| `results.json` | Per-unit and per-repository outcomes, scores and failure categories |

`analyze_rqs` writes `reports/report.md`, `reports/tables.tex` and seven CSV files:

| Output | Contents |
|---|---|
| `rq1_efficiency.csv`, `rq1_parity.csv` | RQ1: tokens and cost per method, and parity-matched savings |
| `rq2_escalation.csv` | RQ2: escalation rate, Tier-2 share of tokens and cost, and Tier-2 cache hit rate |
| `rq3_unit_failures.csv`, `rq3_repo_failures.csv` | RQ3: failure categories for unresolved units and final repository states |
| `open_weight_cost_ratio.csv` | Cost of open-weight runs relative to frontier runs |
| `measurement_gap.csv` | Offline token estimates compared with billed usage |

RQ1 parity matching interpolates cost at matched unit pass rate across a budget sweep. With a single budget, the report compares cost per verified unit instead. Reports that include mock-provider runs are marked as simulated and must not be used as results.

## Design notes

### Protected code

Tests, build files (`Cargo.toml`, `Cargo.lock`, `build.rs` and toolchain files), inline test modules and the public signatures of the skeleton are recorded when a workspace is created. Any candidate that changes them is reverted. The harness rejects candidates that contain `unsafe` unless `allow_unsafe` is set, and `baseline_c2saferrust` rejects them unconditionally. The other baselines are not checked for `unsafe`, and the scorer does not yet measure unsafe usage, so compare safety across methods with care.

### Budgets

Before every call, the budget controller compares the worst case (all input at the uncached rate, plus the full output limit) with the remaining repository allowance, so a run can stop slightly before its ceiling. Output limits apply to every method. Input limits apply only to the harness, which prunes the unit-specific parts of each prompt to fit. The shared interface skeleton is never pruned, and truncated prompts are marked in the telemetry. Baselines are not pruned, so their input is limited only by the repository ceiling.

### Caching

Prompts place stable content (the system prompt and the interface skeleton) before unit-specific content, so provider prompt caches can be reused. Caches are per model, and the two tiers can use different models, so cache behaviour is measured within each tier.

### Costs

Costs are computed from the usage each provider reports, split into uncached input, cache reads, cache writes and output, and priced from `config/pricing.yaml`. Offline token estimates are used only for prompt sizing, pre-call checks and the measurement-gap analysis. Mock-provider runs are flagged as simulated in their telemetry.

## Repository layout

| Path | Contents |
|---|---|
| `src/analyzer/` | C parser, dependency graph and SCCs, leaves-first schedule, Rust skeleton, budget-aware prompt builder |
| `src/telemetry/` | Provider adapters, JSONL and SQLite logging, pricing, budget controller, metrics |
| `src/harness/` | Workspace and splicer with the immutability guard, cargo verifier, two-tier migrator, failure taxonomy, scorer, CLI |
| `src/eval/` | Subset sampler, benchmark runner, RQ analysis, baseline methods, mock policy |
| `prompts/` | Runtime prompt templates |
| `config/pricing.yaml` | Models, providers and prices |
| `configs/experiments.yaml` | Experiments, budgets and budget sweeps |
| `data/crust_bench/` | Place for CRUST-Bench tasks (not included) |
| `examples/toy_task/` | Small C-to-Rust task for smoke tests |
| `tests/` | Unit and integration tests; `tests/fixtures/fake_cargo` is a cargo test double |
| `scripts/` | `run_all.sh`, which runs the study and the analysis |
| `docs/` | `NOTES.md` (deviations and limitations) and the original build prompts |

## Verification status

| Area | Status |
|---|---|
| Unit and integration tests (40) | Passing; the cargo step uses a test double |
| Offline end-to-end pipeline | Covered by tests; scripted models, so numbers are simulated |
| Baseline methods | Exercised only in the offline end-to-end test |
| Real compilation and tests (`make toy-real`, `harness.cli`) | Not yet run with a Rust toolchain |
| Live provider APIs | Not yet run; usage parsing is tested with sample responses |
| CRUST-Bench task layout | Assumed (`cproject/`, `rbench/`); not yet checked against the release |
| `baseline_c2saferrust` | Re-implementation; requires `c2rust`; not yet run |
| Platforms | Linux only so far |

## Known issues

If `make demo` has already run, `make toy-real` reuses its results, because both use the same run names, so the real-cargo run is skipped. Run `rm -rf runs/mock_demo__*` first. Even then, the models are scripted, so token and cost figures stay simulated; only compilation and testing are real.

Telemetry files are append-only. To recompute an experiment from scratch, delete its directories under `runs/` first, for example `rm -rf runs/<experiment>__*`. Using `--force` alone adds new records to the existing ones, which inflates the cost totals.

## Documentation

`docs/NOTES.md` records the deviations from the original design (for example, dependency-free parsers in place of tree-sitter), the reasons for them, and further limitations. The original build prompts are in `docs/original_build_prompts/`.# c2of-rust
# c2of-rust

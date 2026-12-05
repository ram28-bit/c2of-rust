# Design notes, deviations from the prompt pack, and known limitations

## Deviations from the original build prompts (and why)
| Prompt said | Implemented | Reason |
|---|---|---|
| tree-sitter-c / tree-sitter-rust, pydantic, tiktoken | Dependency-free lexical scanners (`analyzer/c_parser.py`, `analyzer/rust_items.py`), stdlib dataclasses, tiktoken optional | Builds/tests with only `networkx` + `pyyaml`; CRUST-Bench C is plain C99. Swap in tree-sitter later behind the same interfaces if you hit parser edge cases (K&R definitions, exotic macros). |
| Vendor SDKs | stdlib `urllib` adapters | One code path for OpenAI / Anthropic / OpenAI-compatible, no SDK version drift. |
| Tier-1 and Tier-2 "share an identical system prefix" (README) | They do **not**: the two system prompts differ and provider prompt caches are per-model | Caching is therefore measured *within a tier* (across units / repair turns). The repo-level skeleton block is byte-identical between tiers, but a different model can never read the other model's cache. RQ2's `tier2_prefix_cache_hit_rate` measures this honestly. |
| Hit rate on Anthropic | Prefix must exceed the model's minimum cacheable length (~1-2k tokens) | Tiny skeletons will show 0 cache writes - that is real behaviour, not a bug. |
| "verified units" for baselines | One uniform end-of-run scorer (`harness/scoring.py`) for *all* methods | Baselines have no unit loop; a function unit is verified iff the crate compiles, the fn is not a stub, and every test that calls it passes. Types/consts are skeleton-provided in CRUST-Bench and are not counted. |
| `unsafe_required` category | `unsafe_or_ffi_required` (+ `other_compile_error` catch-all) | Matches build prompt 03; unmapped rustc codes (E0425 ...) need an honest bucket. |

## Behaviours worth knowing
* Unit tests that only reach a *not-yet-translated* stub (`unimplemented!`/`todo!`) are **deferred**, not counted against the unit; the final end-to-end `cargo test` decides.
* Test <-> unit attribution is by static call analysis of the test bodies (fallback: name substring).
* Candidates containing `unsafe` are rejected (configurable `allow_unsafe`). Candidates that alter any skeleton signature, tests, `Cargo.toml` are rejected and reverted.
* Budget pre-check is worst-case (all input uncached + full `max_output_tokens`), so a run may stop slightly before the ceiling.
* Gen-repair/agent baselines use larger per-call output caps (`baseline_max_output_tokens`) because whole-repo output cannot fit a per-unit cap; they receive the same per-repository USD/token ceilings. The agent baseline gets rolling prompt-cache breakpoints (strong baseline).
* `baseline_c2saferrust` is a re-implementation of the public recipe on this repo's telemetry, not the original tool; it needs the `c2rust` binary and fails soft (`status: unavailable`) when absent.

## What was and was NOT verified when this was generated
* 40 unit/integration tests pass (`make test`), including an end-to-end mock run of all runners and the RQ analysis.
* **No Rust toolchain, no network and no real LLM keys were available**, so the Cargo-driven path was exercised only through `tests/fixtures/fake_cargo` (a test double), the cargo JSON/test-output parsers were written against the documented formats, and the HTTP adapters were tested only for usage normalisation. Run `make toy-real` and a 1-repo real run first; expect small fixes (cargo output format drift, provider quirks).
* CRUST-Bench's real directory layout was not inspected; `harness/task.py` assumes `<task>/cproject` + `<task>/rbench` and is trivially adjustable.
* Mock-provider telemetry is flagged `simulated=true` and the report prints a warning; never publish those numbers.
* `pricing.yaml` rates/model ids are the ones from your pack - update to current provider prices and model names before running.

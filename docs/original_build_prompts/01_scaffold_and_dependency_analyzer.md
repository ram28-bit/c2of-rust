# Build Prompt 01: Repository Scaffold, C Dependency Graph & Rust Skeleton Slicer

## Objective
Build the repository scaffold and core static analysis + context-construction module (`src/analyzer/`) for a budget-aware C-to-Rust migration harness targeting **CRUST-Bench** repositories.

## Requirements

1. **Project Scaffold**:
   - Initialize a clean Python 3.11+ package layout (`pyproject.toml`, `src/analyzer/`, `src/telemetry/`, `src/harness/`, `src/eval/`, `prompts/`, `config/`, `tests/`).
   - Include dependencies: `tree-sitter`, `tree-sitter-c`, `tree-sitter-rust`, `networkx`, `pydantic`, `pyyaml`, `tiktoken`, `pytest`.

2. **C AST Extraction (`src/analyzer/c_parser.py`)**:
   - Parse C source and header files (`src/`, `include/`) using `tree-sitter-c`.
   - Extract discrete translation units with metadata (`unit_id`, `kind` in `{"type_def", "global_var", "function"}`, `name`, `file_path`, `start_line`, `end_line`, `source_code`, `header_declarations`).
   - Resolve preprocessor `#include` dependencies and symbol references (function calls, struct/enum/typedef usages, global variable reads/writes).

3. **Dependency Graph & Leaves-First Schedule (`src/analyzer/dep_graph.py`)**:
   - Build a directed dependency graph `G = (V, E)` where edge `u -> v` means unit `u` depends on unit `v`.
   - Detect strongly connected components (SCCs) using Tarjan's or Kosaraju's algorithm (`networkx.strongly_connected_components`) so mutually recursive functions or mutually dependent structs are grouped into a single composite `TranslationUnitGroup`.
   - Condense the graph into a DAG and produce a deterministic **leaves-first (reverse topological)** migration schedule, recording `topo_depth` for each unit.

4. **CRUST-Bench Rust Interface Skeleton Slicer (`src/analyzer/rust_skeleton.py`)**:
   - Parse the benchmark's target Rust interface skeleton (`src/lib.rs` and submodules) using `tree-sitter-rust`.
   - Map each C unit to its corresponding Rust declaration stub (function signature, struct/enum definition, trait/impl signature, `pub` visibility, and doc comments) while stripping any placeholder bodies (`todo!()`, `unimplemented!()`).
   - Provide `get_dependency_signatures(unit_id)` returning **only** the clean Rust signatures/type definitions of `unit_id`'s direct dependencies—never their implementation bodies.

5. **Budget-Aware Context Builder (`src/analyzer/context_builder.py`)**:
   - Implement `build_unit_context(unit_id, input_token_cap, output_token_cap) -> UnitPromptPayload`.
   - Enforce the context policy:
     - **Always include** the full C source code of `unit_id`.
     - **Include only** the Rust signatures of `unit_id`'s direct dependencies from the Rust skeleton.
     - Keep the static system prompt and repo-level Rust interface skeleton in fixed prefix fields so the LLM client can leverage prefix caching.
   - If the assembled prompt exceeds `input_token_cap`, apply deterministic pruning (first drop transitive/non-referenced header comments, then trim docstrings on dependency signatures) and record `budget_truncated: bool` and `pruned_tokens: int`.

6. **Unit Tests (`tests/test_analyzer.py`)**:
   - Create a multi-file C + Rust-skeleton test fixture containing leaf helpers, mid-level callers, a 2-function mutual recursion cycle, and struct dependencies.
   - Verify deterministic leaves-first ordering, SCC cycle grouping, signature-only dependency extraction, and `budget_truncated` behavior under tight token caps.

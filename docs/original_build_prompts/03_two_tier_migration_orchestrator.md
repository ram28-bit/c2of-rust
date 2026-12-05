# Build Prompt 03: Two-Tier Migration Orchestrator & Cargo Verifier

## Objective
Implement the core two-tier C-to-Rust migration harness (`src/harness/migrator.py` and `src/harness/verifier.py`) combining leaves-first unit translation, isolated Cargo verification, conditional Tier-2 escalation, and automated failure categorization.

## Requirements

1. **Isolated Workspace & Code Splicer (`src/harness/workspace.py`)**:
   - Clone each CRUST-Bench task into an isolated per-run workspace directory (`workspaces/{run_id}/{repo_name}/`).
   - Treat CRUST-Bench's handwritten Rust interface signatures and test suites (`tests/`, `#[cfg(test)]`) as **immutable read-only ground truth** (verify file hashes before running `cargo test` so no model can tamper with tests or public signatures).
   - Implement an AST-aware Rust code splicer (`tree-sitter-rust`) that inserts or replaces a specific unit's implementation inside the target Rust module while preserving all other units and skeleton signatures.

2. **Isolated Cargo Verifier (`src/harness/verifier.py`)**:
   - Run `cargo check --message-format=json` and unit-scoped `cargo test <unit_test_filter> -- --nocapture` inside the isolated workspace with strict subprocess timeouts (e.g., 30s compile, 60s test).
   - Parse compiler diagnostics (`rustc` error codes like `E0382`, `E0308`, `E0597`, `E0106`, span locations, and rendered messages) and test assertion failures into a clean, concise `VerificationResult` object so diagnostics don't bloat Tier-2 prompts.

3. **Two-Tier Escalation Loop (`src/harness/migrator.py`)**:
   - Iterate sequentially through the leaves-first dependency schedule from `src/analyzer/`:
     - **Step 1 (Tier-1 Translation):** Build the signature-scoped unit context with explicit token cap. Call the Tier-1 model (e.g., open-weight model or fast frontier model) using `prompts/tier1_unit_translation.txt`. Extract the Rust code block and splice it into the workspace.
     - **Step 2 (Unit Verification):** Run `Verifier.verify_unit(unit_id)`. If compilation and unit tests pass, mark `unit_id` as `VERIFIED_TIER1` and lock its implementation for downstream callers.
     - **Step 3 (Conditional Tier-2 Escalation):** **ONLY if Step 2 fails**, escalate `unit_id` to the stronger Tier-2 model using `prompts/tier2_escalation_repair.txt` (preserving the static system prefix and repo skeleton prefix for prefix cache reuse, while appending the Tier-1 candidate and structured compiler/test diagnostics).
     - **Step 4 (Bounded Repair):** Allow at most `K` Tier-2 repair attempts (configurable via CLI/config, default `K = 1` or `2`), stopping immediately if `BudgetExhaustedError` is raised.
     - **Step 5 (Graceful Stub Fallback):** If `unit_id` still fails verification after Tier-2, revert its body to `todo!("failed_unit_{unit_id}")` (preserving its exact Rust signature in the skeleton!) and mark it `FAILED`. This ensures downstream parent units that depend on `unit_id`'s signature can still compile and be evaluated independently.

4. **End-to-End Repository Verification & RQ3 Failure Taxonomy**:
   - After all units are processed, run the full CRUST-Bench integration test suite (`cargo test`) to measure end-to-end functional pass rate alongside unit-level verification rate.
   - Classify every failed unit into a structured RQ3 error category (`src/harness/taxonomy.py`):
     - `borrow_checker` (e.g., `E0382`, `E0499`, `E0502`, `E0506`)
     - `lifetime_error` (e.g., `E0106`, `E0597`, `E0515`, `E0716`)
     - `type_signature_mismatch` (e.g., `E0308`, `E0277`, `E0061`)
     - `unsafe_or_ffi_required` (raw pointer dereference / `E0133` / libc dependency)
     - `test_assertion_failure` (compiles cleanly, fails runtime assertion or panic)
     - `timeout_or_budget_exceeded`

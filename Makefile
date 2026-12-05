PY ?= python3
export PYTHONPATH := src

test:
	$(PY) -m unittest discover -s tests -t . -v

demo:            # offline dry-run on the bundled toy task with the fake-cargo test double (SIMULATED telemetry)
	$(PY) -m eval.run_benchmark --mock --cargo $(CURDIR)/tests/fixtures/fake_cargo --methods ours_budget_harness,baseline_gen_repair,baseline_single_agent --workspace-root workspaces
	$(PY) -m eval.analyze_rqs --runs-dir runs --out reports

toy-real:        # same toy task, scripted models, REAL cargo (needs a Rust toolchain)
	$(PY) -m eval.run_benchmark --mock --methods ours_budget_harness,baseline_gen_repair,baseline_single_agent --workspace-root workspaces
	$(PY) -m eval.analyze_rqs --runs-dir runs --out reports

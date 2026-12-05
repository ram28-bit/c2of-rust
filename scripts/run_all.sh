#!/usr/bin/env bash
# Full study: all experiments x all methods on the stratified CRUST-Bench subset, then RQ tables.
set -euo pipefail
export PYTHONPATH=src
N=${N:-10}
python3 -m eval.run_benchmark --n-repos "$N" "$@"
python3 -m eval.analyze_rqs --runs-dir runs --out reports

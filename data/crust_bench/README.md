Place CRUST-Bench task checkouts here, one directory per task:

    data/crust_bench/<task>/cproject/   # C sources (+ headers)
    data/crust_bench/<task>/rbench/     # Rust skeleton crate: Cargo.toml, src/*.rs (unimplemented!() bodies), tests/

Directory names are configurable in src/harness/task.py (C_DIR_NAMES / RUST_DIR_NAMES).

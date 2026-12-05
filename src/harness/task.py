"""A CRUST-Bench task = C project + handwritten Rust interface skeleton (with tests)."""
from __future__ import annotations
import os
from dataclasses import dataclass
from typing import Optional

C_DIR_NAMES = ("cproject", "c_project", "c_src", "c", "csrc")
RUST_DIR_NAMES = ("rbench", "rust_bench", "rust_skeleton", "rust", "skeleton")


@dataclass
class Task:
    name: str
    root: str
    c_dir: str
    rust_dir: str


def _first_existing(root: str, names) -> Optional[str]:
    for n in names:
        p = os.path.join(root, n)
        if os.path.isdir(p):
            return p
    return None


def load_task(root: str, name: Optional[str] = None) -> Task:
    c = _first_existing(root, C_DIR_NAMES)
    r = _first_existing(root, RUST_DIR_NAMES)
    if not c or not r:
        raise FileNotFoundError(
            f"{root}: expected a C dir ({'/'.join(C_DIR_NAMES)}) and a Rust skeleton dir ({'/'.join(RUST_DIR_NAMES)})")
    if not os.path.exists(os.path.join(r, "Cargo.toml")):
        raise FileNotFoundError(f"{r}: Rust skeleton has no Cargo.toml")
    return Task(name or os.path.basename(os.path.abspath(root)), root, c, r)


def discover_tasks(data_dir: str):
    out = []
    if not os.path.isdir(data_dir):
        return out
    for d in sorted(os.listdir(data_dir)):
        p = os.path.join(data_dir, d)
        if os.path.isdir(p):
            try:
                out.append(load_task(p, d))
            except FileNotFoundError:
                continue
    return out

"""Scripted offline 'models' for the toy task (dry-runs / CI). Telemetry produced with these is SIMULATED."""
from __future__ import annotations
import json
import os
import re
from typing import Dict, Iterable, List, Optional, Set

from telemetry.llm_client import LLMRequest, ToolCall


LIB_HEAD = ("pub const LIMIT: i32 = 100;\n\n/// A 2-D integer point.\n#[derive(Debug, Clone, Copy, PartialEq)]\n"
            "pub struct Point {\n    pub x: i32,\n    pub y: i32,\n}\n\n")


class ToyMockResponder:
    """Returns the reference solution; for `tier1_fail` units the first (tier1) attempt is deliberately wrong."""

    def __init__(self, solutions_path: str, tier1_fail: Optional[Iterable[str]] = None, always_fail: Optional[Iterable[str]] = None):
        with open(solutions_path) as fh:
            self.sol: Dict[str, Dict[str, str]] = json.load(fh)
        self.tier1_fail: Set[str] = set(tier1_fail or [])
        self.always_fail: Set[str] = set(always_fail or [])
        self._agent_state: Dict[str, int] = {}

    @staticmethod
    def names_from_unit_id(unit_id: str) -> List[str]:
        body = unit_id[4:] if unit_id.startswith("scc:") else unit_id
        return [p.split("::")[-1] for p in body.split("+")]

    def code_for(self, names: List[str], bad_names: Set[str]) -> str:
        return "\n\n".join(self.sol[n]["bad" if n in bad_names else "good"] for n in names if n in self.sol)

    def __call__(self, req: LLMRequest):
        m = req.method_name
        if m == "baseline_single_agent":
            return self._agent(req)
        if m == "baseline_gen_repair":
            names = list(self.sol)
            first = req.turn_index == 0
            bad = (self.tier1_fail | self.always_fail) if first else self.always_fail
            return "```rust\n// file: src/lib.rs\n" + LIB_HEAD + self.code_for(names, bad) + "\n```"
        names = self.names_from_unit_id(req.unit_id)
        bad = set(self.always_fail)
        if req.tier == "tier1":
            bad |= self.tier1_fail
        return "```rust\n" + self.code_for(names, bad) + "\n```"

    def _agent(self, req: LLMRequest):
        step = self._agent_state.get(req.repo_name, 0)
        self._agent_state[req.repo_name] = step + 1
        if step == 0:
            return "", [ToolCall("t1", "list_files", {"path": "."})]
        if step == 1:
            body = self.code_for(list(self.sol), self.tier1_fail | self.always_fail)
            return "", [ToolCall("t2", "write_file", {"path": "src/lib.rs", "content": LIB_HEAD + body})]
        if step == 2:
            return "", [ToolCall("t3", "run_cargo_test", {"test_filter": ""})]
        return "Done: ran cargo test.", []

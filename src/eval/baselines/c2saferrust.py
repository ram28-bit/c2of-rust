"""baseline_c2saferrust: c2rust transpile (0 LLM tokens) -> reverse-topological slicing -> per-slice LLM unsafe->safe refactor.

This is a re-implementation of the *public C2SaferRust recipe* on top of this repo's telemetry, workspace and verifier
(the original tool is not vendored). It needs the `c2rust` binary (https://github.com/immunant/c2rust) on PATH.
"""
from __future__ import annotations
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from typing import Dict, List, Optional

import networkx as nx

from analyzer.c_parser import parse_c_project
from analyzer.dep_graph import build_dependency_graph
from analyzer.rust_items import flatten, scan_items
from analyzer.rust_skeleton import RustSkeleton, norm
from harness.migrator import (FAILED, VERIFIED_TIER1, VERIFIED_TIER2, RepoResult, UnitOutcome)
from harness.scoring import score_workspace
from harness.taxonomy import classify_failure
from harness.workspace import Workspace, extract_rust_code
from telemetry.budget import BudgetExhaustedError
from telemetry.llm_client import LLMRequest, user_msg
from .base import Method, MethodContext, MethodUnavailable


def run_c2rust(c_root: str, out_dir: str, c2rust: str = "c2rust", timeout: float = 300.0) -> List[str]:
    if shutil.which(c2rust) is None and not os.path.isfile(c2rust):
        raise MethodUnavailable(f"`{c2rust}` not found. Install it (cargo install c2rust) or use --c2rust PATH.")
    cc = os.path.join(c_root, "compile_commands.json")
    tmp_cc = None
    if not os.path.exists(cc):
        entries = []
        incs = [f"-I{d}" for d in ("include", "src", ".") if os.path.isdir(os.path.join(c_root, d))]
        for d, _, files in os.walk(c_root):
            for f in sorted(files):
                if f.endswith(".c"):
                    rel = os.path.relpath(os.path.join(d, f), c_root)
                    entries.append({"directory": os.path.abspath(c_root), "command": f"cc {' '.join(incs)} -c {rel}", "file": rel})
        tmp_cc = os.path.join(out_dir, "compile_commands.json")
        os.makedirs(out_dir, exist_ok=True)
        with open(tmp_cc, "w") as fh:
            json.dump(entries, fh)
        cc = tmp_cc
    subprocess.run([c2rust, "transpile", cc, "-o", os.path.join(out_dir, "rs")], cwd=c_root, check=True,
                   capture_output=True, text=True, timeout=timeout)
    outs = []
    for d, _, files in os.walk(os.path.join(out_dir, "rs")):
        outs += [os.path.join(d, f) for f in sorted(files) if f.endswith(".rs")]
    return sorted(outs)


def slice_reverse_topological(rs_files: List[str]) -> List[Dict[str, str]]:
    """Slice transpiled functions and order callees before callers (SCCs in file order)."""
    slices: Dict[str, Dict[str, str]] = {}
    for f in rs_files:
        text = _slurp(f)
        for it in flatten(scan_items(text)):
            if it.kind == "fn" and it.body_start is not None and it.name not in slices:
                slices[it.name] = {"name": it.name, "code": it.text, "file": f}
    G = nx.DiGraph()
    G.add_nodes_from(slices)
    for n, s in slices.items():
        for ident in set(re.findall(r"[A-Za-z_]\w*", s["code"])):
            if ident in slices and ident != n:
                G.add_edge(n, ident)
    order = []
    C = nx.condensation(G)
    for c in reversed(list(nx.topological_sort(C))):
        order += sorted(C.nodes[c]["members"])
    return [slices[n] for n in order]


class C2SaferRust(Method):
    name = "baseline_c2saferrust"

    def run_repo(self, task, ctx: MethodContext) -> RepoResult:
        t0 = time.time()
        e = ctx.exp
        model = e.get("baseline_model") or e.get("tier2") or e["tier1"]
        tpl = ctx.prompts["baseline_c2saferrust_refactor"]
        budget = ctx.repo_budget(whole_repo=False)
        llm = ctx.llm.with_budget(budget)
        ws = Workspace(task, ctx.run_id, ctx.workspace_root)
        verifier = ctx.verifier_factory()(ws.path)
        project = parse_c_project(ws.path + "/c_src")
        dg = build_dependency_graph(project)
        skeleton = RustSkeleton(ws.path)
        skeleton.bind(project.units, {u: dg.direct_deps(u) for u in project.units})
        skeleton_text = skeleton.interface_text()

        tmp = tempfile.mkdtemp(prefix="c2rust_")
        rs_files = run_c2rust(ws.path + "/c_src", tmp, ctx.c2rust)       # 0 LLM tokens (pre-processing)
        slices = slice_reverse_topological(rs_files)
        by_norm = {norm(u.name): u for u in project.units.values() if u.kind == "function"}
        outcomes: List[UnitOutcome] = []
        exhausted = False
        retries = int(e.get("c2saferrust_max_retries", 1))
        system = tpl.render_system({})
        for sl in slices:
            u = by_norm.get(norm(sl["name"]))
            if u is None:
                continue
            o = UnitOutcome(u.unit_id, u.unit_id, "function", topo_depth=u.topo_depth)
            outcomes.append(o)
            if exhausted:
                o.failure_category = "timeout_or_budget_exceeded"
                ws.stub_functions([u])
                continue
            dep_ids = [d for d in dg.direct_deps(u.unit_id) if project.units[d].kind == "function" or True]
            dep_sigs = skeleton.signatures_for(dep_ids) or "// (no dependencies)"
            diag_block = ""
            hits = skeleton.lookup(u)
            filters = ws.tests_for_names([hits[0].item.name] if hits else [u.name], [u.name]) or ([hits[0].item.name] if hits else [])
            pristine: Dict[str, str] = {}
            ok = False
            cat = "other_compile_error"
            for attempt in range(retries + 1):
                fields = {"rust_interface_skeleton": skeleton_text, "repo_name": task.name, "slice_id": u.unit_id,
                          "dependency_rust_signatures": dep_sigs, "unsafe_c2rust_slice": sl["code"],
                          "optional_compiler_diagnostics_block": diag_block}
                blocks = tpl.render_blocks(fields)
                prefix = "\n\n".join(t for c, t in blocks if c)
                suffix = "\n\n".join(t for c, t in blocks if not c)
                req = LLMRequest(model_id=model, system=system, messages=[user_msg([(prefix, True), (suffix, False)])],
                                 max_output_tokens=budget.unit_budget.max_output_tokens, repo_name=task.name,
                                 unit_id=u.unit_id, tier="tier1" if attempt == 0 else "repair", turn_index=attempt,
                                 method_name=self.name)
                try:
                    text = llm.complete(req).text
                except BudgetExhaustedError as ex:
                    exhausted = True
                    ctx.log(f"[{self.name}] {ex}")
                    cat = "timeout_or_budget_exceeded"
                    break
                code = extract_rust_code(text)
                if not code:
                    diag_block = "### Compiler Diagnostics\nNo ```rust block returned."
                    continue
                sr = ws.splice(code, hits[0].file if hits else "src/lib.rs")
                if not sr.ok:
                    cat = classify_failure(None, used_unsafe="unsafe" in sr.reason, signature_violation=True)
                    diag_block = "### Compiler Diagnostics\n" + sr.reason
                    continue
                for rel, txt in sr.backups.items():
                    pristine.setdefault(rel, txt)
                v = verifier.verify_unit(filters)
                if v.passed:
                    ok = True
                    o.status = VERIFIED_TIER1 if attempt == 0 else VERIFIED_TIER2
                    o.tier_resolved, o.evidence, o.repair_attempts = "tier1", v.evidence, attempt
                    break
                cat = classify_failure(v)
                diag_block = "### Compiler Diagnostics\n```text\n" + v.prompt_text(3000) + "\n```"
            if not ok:
                ws.restore(pristine)
                ws.stub_functions([u])
                o.status, o.failure_category = FAILED, cat
        score = score_workspace(ws, project, verifier)
        shutil.rmtree(tmp, ignore_errors=True)
        return RepoResult(task.name, self.name, outcomes, score, budget.spent_usd, budget.spent_tokens, exhausted,
                          time.time() - t0, len(project.units), extra={"n_calls": budget.calls, "n_slices": len(slices)})


def _slurp(path):
    with open(path, "r", errors="replace") as fh:
        return fh.read()

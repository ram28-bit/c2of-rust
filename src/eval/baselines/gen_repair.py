"""baseline_gen_repair: whole-repo generation, then full-diagnostic repair loop until tests pass or budget is gone."""
from __future__ import annotations
import re
import time
from typing import Dict, List

from analyzer.c_parser import parse_c_project
from analyzer.prompt_template import fill
from analyzer.rust_skeleton import RustSkeleton
from harness.migrator import RepoResult
from harness.scoring import score_workspace
from harness.workspace import Workspace, extract_rust_blocks
from telemetry.budget import BudgetExhaustedError
from telemetry.llm_client import LLMRequest, user_msg
from .base import Method, MethodContext

_FILE = re.compile(r"^\s*//\s*file:\s*(\S+)", re.I)


def read_c_sources(c_root: str) -> str:
    project = parse_c_project(c_root)
    parts = []
    for rel in project.files:
        with open(f"{c_root}/{rel}", errors="replace") as fh:
            parts.append(f"// ===== {rel} =====\n{fh.read()}")
    return "\n\n".join(parts)


class GenRepair(Method):
    name = "baseline_gen_repair"

    def run_repo(self, task, ctx: MethodContext) -> RepoResult:
        t0 = time.time()
        e = ctx.exp
        model = e.get("baseline_model") or e.get("tier2") or e["tier1"]
        tpl = ctx.prompts["baseline_gen_repair"]
        budget = ctx.repo_budget(whole_repo=True)
        llm = ctx.llm.with_budget(budget)
        ws = Workspace(task, ctx.run_id, ctx.workspace_root)
        verifier = ctx.verifier_factory()(ws.path)
        project = parse_c_project(ws.path + "/c_src")
        skeleton = RustSkeleton(ws.path)
        skeleton_text = skeleton.interface_text()
        c_src = read_c_sources(ws.path + "/c_src")
        user_prefix = fill(tpl.blocks[0][1], {"rust_interface_skeleton": skeleton_text, "full_c_source": c_src,
                                              "optional_previous_attempt_and_diagnostics_block": ""}).rstrip()
        system = tpl.render_system({})
        feedback = ""
        last_written: Dict[str, str] = {}
        exhausted, turns = False, 0
        max_turns = int(e.get("gen_repair_max_turns", 8))
        for turn in range(max_turns):
            req = LLMRequest(model_id=model, system=system,
                             messages=[user_msg([(user_prefix, True), (feedback or "(first attempt)", False)])],
                             max_output_tokens=budget.unit_budget.max_output_tokens, repo_name=task.name,
                             unit_id="<repo>", tier="tier2" if turn else "tier1", turn_index=turn, method_name=self.name)
            try:
                resp = llm.complete(req)
            except BudgetExhaustedError as ex:
                exhausted = True
                ctx.log(f"[{self.name}] {ex}")
                break
            turns += 1
            blocks = extract_rust_blocks(resp.text)
            backups: Dict[str, str] = {}
            written: Dict[str, str] = {}
            for b in blocks:
                m = _FILE.match(b)
                rel = m.group(1) if m else "src/lib.rs"
                if not ws.is_writable_path(rel):
                    continue
                backups.setdefault(rel, ws.read(rel))
                ws.write(rel, b)
                written[rel] = b
            if not written:
                feedback = "Previous reply contained no ```rust block with a `// file:` label. Resend the complete code."
                continue
            viol = ws.integrity_violations()
            if viol:
                ws.restore(backups)
                feedback = "Rejected: you changed immutable skeleton items or tests:\n" + "\n".join(viol[:6])
                continue
            last_written.update(written)
            res = verifier.verify_full()
            if res.passed and res.tests_ok:
                break
            feedback = ("### Previous Attempt\n```rust\n" + "\n\n".join(f"// file: {k}\n{v}" for k, v in last_written.items())
                        + "\n```\n\n### Verification Diagnostics (full output)\n```text\n"
                        + res.prompt_text(max_chars=24000, max_diags=60) + "\n```")
        score = score_workspace(ws, project, verifier)
        return RepoResult(task.name, self.name, [], score, budget.spent_usd, budget.spent_tokens, exhausted,
                          time.time() - t0, len(project.units), extra={"n_calls": budget.calls, "turns": turns})

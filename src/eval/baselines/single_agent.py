"""baseline_single_agent: tool-using coding agent under the SAME total repository budget."""
from __future__ import annotations
import os
import time
from typing import Any, Dict, List

from analyzer.c_parser import parse_c_project
from harness.migrator import RepoResult
from harness.scoring import score_workspace
from harness.workspace import Workspace
from telemetry.budget import BudgetExhaustedError
from telemetry.llm_client import LLMRequest, ToolCall, user_msg
from .base import Method, MethodContext

TOOLS = [
    {"name": "list_files", "description": "List files in the workspace (relative path).",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "read_file", "description": "Read a file (optionally a 1-based inclusive line range).",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "start_line": {"type": "integer"},
                                                     "end_line": {"type": "integer"}}, "required": ["path"]}},
    {"name": "write_file", "description": "Write a Rust file under src/ (tests, Cargo.toml and skeleton signatures are read-only).",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["path", "content"]}},
    {"name": "run_cargo_test", "description": "Run cargo check + cargo test (optional test name filter) and return diagnostics.",
     "parameters": {"type": "object", "properties": {"test_filter": {"type": "string"}}, "required": []}},
]
MAX_TOOL_CHARS = 6000


class SingleAgent(Method):
    name = "baseline_single_agent"

    def run_repo(self, task, ctx: MethodContext) -> RepoResult:
        t0 = time.time()
        e = ctx.exp
        model = e.get("baseline_model") or e.get("tier2") or e["tier1"]
        tpl = ctx.prompts["baseline_single_agent_system"]
        budget = ctx.repo_budget(whole_repo=True)
        llm = ctx.llm.with_budget(budget)
        ws = Workspace(task, ctx.run_id, ctx.workspace_root)
        verifier = ctx.verifier_factory()(ws.path)
        project = parse_c_project(ws.path + "/c_src")
        system = tpl.render_system({"total_budget_summary": budget.summary()})
        messages: List[Dict[str, Any]] = [user_msg("Begin. Migrate the C project in c_src/ to safe Rust in src/ and make `cargo test` pass.")]
        exhausted, turns, final = False, 0, ""

        def run_tool(tc: ToolCall) -> str:
            a = tc.arguments
            try:
                if tc.name == "list_files":
                    base = os.path.normpath(os.path.join(ws.path, a.get("path", ".")))
                    if not base.startswith(ws.path) or not os.path.isdir(base):
                        return "error: not a directory inside the workspace"
                    out = []
                    for d, dirs, files in os.walk(base):
                        dirs[:] = sorted(x for x in dirs if x not in ("target", ".git"))
                        out += [os.path.relpath(os.path.join(d, f), ws.path) for f in sorted(files)]
                    return "\n".join(out[:200]) or "(empty)"
                if tc.name == "read_file":
                    p = os.path.normpath(os.path.join(ws.path, a["path"]))
                    if not p.startswith(ws.path) or not os.path.isfile(p):
                        return "error: file not found in workspace"
                    lines = _slurp(p).splitlines()
                    s, en = int(a.get("start_line") or 1), int(a.get("end_line") or len(lines))
                    txt = "\n".join(f"{i + s}: {l}" for i, l in enumerate(lines[s - 1:en]))
                    return txt[:MAX_TOOL_CHARS] + ("\n... [truncated]" if len(txt) > MAX_TOOL_CHARS else "")
                if tc.name == "write_file":
                    rel = os.path.normpath(a["path"]).replace(os.sep, "/")
                    if not ws.is_writable_path(rel):
                        return "error: only existing-style Rust files under src/ may be written"
                    prev = ws.read(rel) if os.path.exists(os.path.join(ws.path, rel)) else ""
                    ws.write(rel, a["content"])
                    viol = ws.integrity_violations()
                    if viol:
                        ws.write(rel, prev)
                        return "error: write rejected and reverted; immutable items changed:\n" + "\n".join(viol[:6])
                    return f"wrote {rel} ({len(a['content'])} chars)"
                if tc.name == "run_cargo_test":
                    r = verifier.verify_full() if not a.get("test_filter") else verifier.verify_unit([a["test_filter"]])
                    head = f"compile_ok={r.compile_ok} tests_run={r.tests_run} passed={r.tests_passed}\n"
                    return (head + (r.prompt_text(MAX_TOOL_CHARS) if not r.passed else "ALL PASSED"))[:MAX_TOOL_CHARS]
                return f"error: unknown tool {tc.name}"
            except Exception as ex:  # tool errors go back to the model, not up the stack
                return f"error: {type(ex).__name__}: {ex}"

        max_turns = int(e.get("agent_max_turns", 40))
        for turn in range(max_turns):
            req = LLMRequest(model_id=model, system=system, messages=messages, tools=TOOLS,
                             max_output_tokens=budget.unit_budget.max_output_tokens, repo_name=task.name,
                             unit_id="<repo>", tier="agent", turn_index=turn, method_name=self.name, rolling_cache=True)
            try:
                resp = llm.complete(req)
            except BudgetExhaustedError as ex:
                exhausted = True
                ctx.log(f"[{self.name}] {ex}")
                break
            turns += 1
            messages.append({"role": "assistant", "text": resp.text, "tool_calls": resp.tool_calls})
            if not resp.tool_calls:
                final = resp.text
                break
            for tc in resp.tool_calls:
                messages.append({"role": "tool", "tool_call_id": tc.id, "name": tc.name, "content": run_tool(tc)})
        score = score_workspace(ws, project, verifier)
        return RepoResult(task.name, self.name, [], score, budget.spent_usd, budget.spent_tokens, exhausted,
                          time.time() - t0, len(project.units),
                          extra={"n_calls": budget.calls, "turns": turns, "final_status": final[:300]})


def _slurp(path):
    with open(path, "r", errors="replace") as fh:
        return fh.read()

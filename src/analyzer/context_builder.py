"""Budget-aware, signature-scoped per-unit prompt construction."""
from __future__ import annotations
import re
from typing import Dict, List, Optional

from .c_parser import CProject, mask_c
from .dep_graph import DependencyGraph
from .models import UnitPromptPayload
from .prompt_template import PromptTemplate
from .rust_skeleton import RustSkeleton
from .tokens import count_tokens


def strip_c_comments(src: str) -> str:
    res, i, n = [], 0, len(src)
    while i < n:
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif src[i] in "\"'":
            q, j = src[i], i + 1
            while j < n and src[j] != q:
                j += 2 if src[j] == "\\" else 1
            res.append(src[i:j + 1])
            i = j + 1
        else:
            res.append(src[i])
            i += 1
    text = "".join(res)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()


def strip_rust_docs(sigs: str) -> str:
    return "\n".join(l for l in sigs.splitlines() if not l.strip().startswith("///"))


class ContextBuilder:
    def __init__(self, project: CProject, depgraph: DependencyGraph, skeleton: RustSkeleton,
                 template: PromptTemplate, repo_name: str = "repo"):
        self.project, self.dg, self.skeleton, self.template, self.repo_name = project, depgraph, skeleton, template, repo_name
        skeleton.bind(project.units, {u: depgraph.direct_deps(u) for u in project.units})
        self._skeleton_text: Optional[str] = None

    @property
    def skeleton_text(self) -> str:
        if self._skeleton_text is None:
            self._skeleton_text = self.skeleton.interface_text()
        return self._skeleton_text

    def refresh_skeleton(self) -> None:
        """Skeleton text is the cacheable prefix: only call this when the skeleton itself changed."""
        self._skeleton_text = None

    def _members(self, uid: str) -> List[str]:
        if uid in self.dg.groups:
            return list(self.dg.groups[uid].unit_ids)
        return [uid]

    def _dep_ids(self, uid: str) -> List[str]:
        if uid in self.dg.groups:
            return self.dg.group_deps(uid)
        g = self.dg.group_of(uid)
        members = set(g.unit_ids)
        return [d for d in self.dg.direct_deps(uid) if d not in members]

    def build_unit_context(self, unit_id: str, input_token_cap: int, output_token_cap: int,
                           template: Optional[PromptTemplate] = None,
                           extra_fields: Optional[Dict[str, object]] = None) -> UnitPromptPayload:
        tpl = template or self.template
        members = self._members(unit_id)
        units = [self.project.units[m] for m in members]
        dep_ids = self._dep_ids(unit_id)
        depth = max(u.topo_depth for u in units)

        def c_block(with_headers: bool, strip: bool) -> str:
            parts = []
            for u in units:
                code = strip_c_comments(u.source_code) if strip else u.source_code
                chunk = f"/* {u.kind} `{u.name}` ({u.file_path}:{u.start_line}-{u.end_line}) */\n{code}" if len(units) > 1 else code
                if with_headers and u.header_declarations:
                    chunk = "/* header declarations */\n" + "\n".join(u.header_declarations) + "\n\n" + chunk
                parts.append(chunk)
            return "\n\n".join(parts)

        dep_sigs = self.skeleton.signatures_for(dep_ids, include_docs=True)
        c_src = c_block(True, False)
        steps: List[str] = []

        def assemble(c_src: str, dep_sigs: str):
            fields = {
                "rust_interface_skeleton": self.skeleton_text, "repo_name": self.repo_name, "unit_id": unit_id,
                "topo_depth": depth, "input_cap": input_token_cap, "output_cap": output_token_cap,
                "direct_dependency_rust_signatures": dep_sigs or "// (no dependencies)",
                "target_c_unit_source": c_src,
            }
            fields.update(extra_fields or {})
            system = tpl.render_system(fields)
            blocks = tpl.render_blocks(fields)
            prefix = "\n\n".join(t for cache, t in blocks if cache)
            suffix = "\n\n".join(t for cache, t in blocks if not cache)
            total = count_tokens(system) + count_tokens(prefix) + count_tokens(suffix)
            return system, prefix, suffix, total

        system, prefix, suffix, total = assemble(c_src, dep_sigs)
        initial = total
        # deterministic pruning ladder
        if total > input_token_cap:
            c_src = c_block(False, False)
            steps.append("drop_header_declarations")
            system, prefix, suffix, total = assemble(c_src, dep_sigs)
        if total > input_token_cap:
            c_src = c_block(False, True)
            steps.append("strip_c_comments")
            system, prefix, suffix, total = assemble(c_src, dep_sigs)
        if total > input_token_cap and dep_sigs:
            dep_sigs = strip_rust_docs(dep_sigs)
            steps.append("strip_dependency_docstrings")
            system, prefix, suffix, total = assemble(c_src, dep_sigs)
        if total > input_token_cap and dep_ids:
            keep = list(dep_ids)
            while keep and total > input_token_cap:
                keep.pop()
                dep_sigs = strip_rust_docs(self.skeleton.signatures_for(keep, include_docs=False))
                system, prefix, suffix, total = assemble(c_src, dep_sigs)
            steps.append(f"drop_dependency_signatures(kept {len(keep)}/{len(dep_ids)})")

        fixed = count_tokens(system) + count_tokens(prefix)
        payload = UnitPromptPayload(
            unit_id=unit_id, system_prefix=system, skeleton_prefix=prefix, suffix=suffix,
            metadata={"repo_name": self.repo_name, "topo_depth": depth, "members": members, "dependencies": dep_ids},
            dependency_signatures=dep_sigs, c_source=c_src, input_tokens_est=total,
            input_token_cap=input_token_cap, output_token_cap=output_token_cap,
            budget_truncated=bool(steps), pruned_tokens=max(0, initial - total),
            prefix_exceeds_cap=fixed >= input_token_cap, pruning_steps=steps,
        )
        return payload

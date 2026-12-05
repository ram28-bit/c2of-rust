"""CRUST-Bench Rust interface skeleton: parsing, C-unit mapping, signature slicing."""
from __future__ import annotations
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Optional

from .models import TranslationUnit
from .rust_items import RustItem, flatten, scan_items

_DECL_KINDS = {
    "function": ("fn",),
    "type_def": ("struct", "enum", "union", "type", "trait"),
    "global_var": ("const", "static"),
}


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def snake(s: str) -> str:
    s = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", s)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s).lower()


@dataclass
class SkeletonItem:
    file: str
    item: RustItem


def find_rust_sources(root: str) -> List[str]:
    out = []
    src = os.path.join(root, "src")
    base = src if os.path.isdir(src) else root
    for d, dirs, files in os.walk(base):
        dirs[:] = sorted(x for x in dirs if x not in ("target", ".git"))
        for f in sorted(files):
            if f.endswith(".rs"):
                out.append(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/"))
    return sorted(out)


class RustSkeleton:
    def __init__(self, root: str):
        self.root = root
        self.files: Dict[str, str] = {}
        self.items: List[SkeletonItem] = []
        self.reload()
        self._deps: Dict[str, List[str]] = {}
        self._units: Dict[str, TranslationUnit] = {}

    def reload(self) -> None:
        self.files.clear()
        self.items.clear()
        for rel in find_rust_sources(self.root):
            with open(os.path.join(self.root, rel), "r", errors="replace") as fh:
                text = fh.read()
            self.files[rel] = text
            for top in scan_items(text):
                if "cfg(test)" in top.attrs:
                    continue          # inline unit tests are immutable and never part of the interface
                for it in flatten([top]):
                    self.items.append(SkeletonItem(rel, it))

    @staticmethod
    def _in_test_mod(text: str, it: RustItem) -> bool:
        if it.parent == "tests" or (it.parent or "").endswith("_tests"):
            return True
        return "cfg(test)" in it.attrs

    @classmethod
    def load(cls, root: str) -> "RustSkeleton":
        return cls(root)

    # ---- C unit -> Rust declaration -----------------------------------------------------
    def lookup(self, unit: TranslationUnit) -> List[SkeletonItem]:
        kinds = _DECL_KINDS[unit.kind]
        names = {norm(unit.name)} | {norm(a) for a in unit.aliases}
        hits = []
        for si in self.items:
            it = si.item
            if it.kind not in kinds or not it.name:
                continue
            cand = {norm(it.name)}
            if it.parent and it.kind == "fn":
                cand.add(norm(it.parent + it.name))
                cand.add(norm(snake(it.parent) + "_" + it.name))
            if cand & names:
                hits.append(si)
        # prefer free functions over methods, then file order
        hits.sort(key=lambda s: (s.item.parent is not None, s.file, s.item.start))
        return hits

    def has_declaration(self, unit: TranslationUnit) -> bool:
        return bool(self.lookup(unit))

    def is_stub(self, unit: TranslationUnit) -> bool:
        hits = self.lookup(unit)
        return bool(hits) and all(h.item.is_stub for h in hits if h.item.kind == "fn") if unit.kind == "function" else False

    # ---- text views ---------------------------------------------------------------------
    def interface_text(self, include_docs: bool = True) -> str:
        """Deterministic signature-only rendering of the whole skeleton (the repo-level cacheable prefix)."""
        parts = []
        for rel in sorted(self.files):
            text = self.files[rel]
            tops = [it for it in scan_items(text) if "cfg(test)" not in it.attrs]
            lines = [f"// file: {rel}"]
            for it in tops:
                if it.kind in ("impl", "trait", "mod") and it.children:
                    head = it.header
                    lines.append(head + " {")
                    for ch in it.children:
                        if ch.kind == "fn":
                            lines.append("    " + ch.signature(include_docs).replace("// (in impl/trait " + str(ch.parent) + ")\n", ""))
                        else:
                            lines.append("    " + ch.signature(include_docs).replace("\n", "\n    "))
                    lines.append("}")
                elif it.kind == "mod" and it.body_start is not None:
                    lines.append(it.header + " { /* ... */ }")
                else:
                    lines.append(it.signature(include_docs))
            parts.append("\n".join(lines))
        return "\n\n".join(parts)

    # ---- dependency binding -------------------------------------------------------------
    def bind(self, units: Dict[str, TranslationUnit], direct_deps: Dict[str, List[str]]) -> None:
        self._units = units
        self._deps = direct_deps

    def signatures_for(self, unit_ids: List[str], include_docs: bool = True) -> str:
        blocks, seen = [], set()
        for uid in unit_ids:
            u = self._units[uid]
            hits = self.lookup(u)
            if not hits:
                blocks.append(f"// (no Rust declaration found for C {u.kind} `{u.name}`)")
                continue
            for si in hits[:1]:
                key = (si.file, si.item.start)
                if key in seen:
                    continue
                seen.add(key)
                blocks.append(si.item.signature(include_docs))
        return "\n\n".join(blocks)

    def get_dependency_signatures(self, unit_id: str, include_docs: bool = True) -> str:
        """Clean Rust signatures/type definitions of the direct dependencies only — never bodies."""
        return self.signatures_for(self._deps.get(unit_id, []), include_docs)

    def public_signature_snapshot(self) -> Dict[str, str]:
        """Normalized declaration headers; used to prove a model never altered a skeleton signature."""
        snap = {}
        for si in self.items:
            it = si.item
            if it.kind == "fn":
                snap[f"{si.file}::{it.parent or ''}::{it.name}"] = it.header
            elif it.kind in ("struct", "enum", "union", "type", "const", "static", "trait"):
                snap[f"{si.file}::{it.kind}::{it.name}"] = re.sub(r"\s+", " ", it.text.strip())
        return snap

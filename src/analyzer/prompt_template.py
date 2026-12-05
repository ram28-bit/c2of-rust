"""Parser/renderer for the runtime prompt templates in prompts/.

Templates are split on their `[SYSTEM ...]` / `[USER ...]` marker lines into:
  system      -> static cacheable system prefix
  blocks      -> ordered user blocks; blocks labelled REPO-LEVEL are cacheable prefix blocks
"""
from __future__ import annotations
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

_MARK = re.compile(r"^\[(SYSTEM|USER)([^\]]*)\]\s*$", re.M)
_PLACEHOLDER = re.compile(r"\{([A-Za-z_]\w*)\}")


def fill(text: str, fields: Dict[str, object]) -> str:
    """Substitute {name} placeholders without touching other braces (Rust/C code is full of them)."""
    return _PLACEHOLDER.sub(lambda m: str(fields[m.group(1)]) if m.group(1) in fields else m.group(0), text)


@dataclass
class PromptTemplate:
    name: str
    system: str
    blocks: List[Tuple[str, str]] = field(default_factory=list)   # (label, text)
    raw: str = ""

    @classmethod
    def parse(cls, name: str, raw: str) -> "PromptTemplate":
        marks = list(_MARK.finditer(raw))
        if not marks:  # plain system prompt (e.g. baseline_single_agent_system.txt)
            return cls(name=name, system=raw.strip(), blocks=[], raw=raw)
        system = ""
        blocks: List[Tuple[str, str]] = []
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(raw)
            text = raw[m.end():end].strip("\n")
            if m.group(1) == "SYSTEM":
                system = text.strip()
            else:
                blocks.append((m.group(2).strip(" —-").upper(), text))
        return cls(name=name, system=system, blocks=blocks, raw=raw)

    @classmethod
    def load(cls, path: str) -> "PromptTemplate":
        with open(path, "r") as fh:
            return cls.parse(os.path.splitext(os.path.basename(path))[0], fh.read())

    def render_system(self, fields: Dict[str, object]) -> str:
        return fill(self.system, fields)

    def render_blocks(self, fields: Dict[str, object]) -> List[Tuple[bool, str]]:
        """Return [(cacheable, text)]; REPO-LEVEL blocks are the stable cacheable prefix."""
        out = []
        for label, text in self.blocks:
            out.append(("REPO" in label and "CACHE" in label, fill(text, fields)))
        return out


def load_prompts(prompt_dir: str) -> Dict[str, PromptTemplate]:
    out = {}
    for f in sorted(os.listdir(prompt_dir)):
        if f.endswith(".txt"):
            t = PromptTemplate.load(os.path.join(prompt_dir, f))
            out[t.name] = t
    return out

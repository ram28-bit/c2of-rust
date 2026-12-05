from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional

UNIT_KINDS = ("type_def", "global_var", "function")


@dataclass
class TranslationUnit:
    unit_id: str
    kind: str                      # type_def | global_var | function
    name: str
    file_path: str                 # relative to the C project root
    start_line: int
    end_line: int
    source_code: str
    header_declarations: List[str] = field(default_factory=list)
    aliases: List[str] = field(default_factory=list)       # typedef/struct tag aliases
    references: List[str] = field(default_factory=list)    # raw referenced identifiers (resolved later)
    topo_depth: int = 0

    def to_dict(self):
        return asdict(self)


@dataclass
class TranslationUnitGroup:
    """One schedule slot: a single unit or an SCC of mutually dependent units."""
    group_id: str
    unit_ids: List[str]
    topo_depth: int = 0

    @property
    def is_composite(self) -> bool:
        return len(self.unit_ids) > 1


@dataclass
class UnitPromptPayload:
    unit_id: str
    # fixed (cacheable) prefix fields
    system_prefix: str
    skeleton_prefix: str
    # dynamic suffix
    suffix: str
    metadata: Dict[str, object] = field(default_factory=dict)
    dependency_signatures: str = ""
    c_source: str = ""
    input_tokens_est: int = 0
    input_token_cap: int = 0
    output_token_cap: int = 0
    budget_truncated: bool = False
    pruned_tokens: int = 0
    prefix_exceeds_cap: bool = False
    pruning_steps: List[str] = field(default_factory=list)

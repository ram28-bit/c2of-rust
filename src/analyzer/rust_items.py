"""Lightweight, comment/string-aware Rust item scanner and splicer.

Gives the harness AST-like operations (list items, get signatures, replace a
function body/item in place) without native dependencies. Operates on byte
offsets of the original text so edits preserve every untouched character.
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import List, Optional


def mask_rust(src: str) -> str:
    out = list(src)
    n = len(src)
    i = 0

    def blank(a, b):
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = src[i]
        if c == "/" and src[i + 1:i + 2] == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif c == "/" and src[i + 1:i + 2] == "*":
            depth, j = 1, i + 2
            while j < n and depth:
                if src.startswith("/*", j):
                    depth += 1
                    j += 2
                elif src.startswith("*/", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            blank(i, j)
            i = j
        elif c == "r" and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == "_")) and re.match(r'r#*"', src[i:i + 40]):
            m = re.match(r'r(#*)"', src[i:])
            hashes = m.group(1)
            close = '"' + hashes
            j = src.find(close, i + m.end())
            j = n if j < 0 else j
            blank(i + m.end(), j)
            i = j + len(close)
        elif c == '"':
            j = i + 1
            while j < n and src[j] != '"':
                if src[j] == "\\":
                    j += 1
                j += 1
            blank(i + 1, min(j, n))
            i = j + 1
        elif c == "'":
            if src[i + 1:i + 2] == "\\":
                j = src.find("'", i + 2)
                j = n if j < 0 else j
                blank(i + 1, j)
                i = j + 1
            elif src[i + 2:i + 3] == "'":
                blank(i + 1, i + 2)
                i += 3
            else:
                i += 1  # lifetime
        else:
            i += 1
    return "".join(out)


_KW = re.compile(
    r'(?:pub(?:\([^)]*\))?\s+)?(?:(?:default|const|async|unsafe|extern(?:\s+"[^"]*")?)\s+)*'
    r'(fn|struct|enum|union|trait|impl|mod|type|const|static|use|macro_rules!)(?![\w])')
_STUB = re.compile(r"^\s*(?:todo|unimplemented)!\s*\(.*\)\s*;?\s*$", re.S)


@dataclass
class RustItem:
    kind: str
    name: str
    start: int            # includes leading attributes / doc comments
    kw_start: int         # first char of the declaration proper (after docs/attrs)
    end: int              # exclusive
    body_start: Optional[int] = None   # index of '{'
    parent: Optional[str] = None       # impl/trait/mod name for nested items
    children: List["RustItem"] = field(default_factory=list)
    src: str = field(default="", repr=False)

    @property
    def text(self) -> str:
        return self.src[self.start:self.end]

    @property
    def docs(self) -> str:
        lines = [l for l in self.src[self.start:self.kw_start].splitlines() if l.strip().startswith("///")]
        return "\n".join(l.strip() for l in lines)

    @property
    def attrs(self) -> str:
        lines = [l.strip() for l in self.src[self.start:self.kw_start].splitlines() if l.strip().startswith("#")]
        return "\n".join(lines)

    @property
    def header(self) -> str:
        """Declaration text up to (excluding) the body."""
        stop = self.body_start if self.body_start is not None else self.end
        return re.sub(r"\s+", " ", self.src[self.kw_start:stop]).strip().rstrip(";").strip()

    @property
    def body(self) -> str:
        if self.body_start is None:
            return ""
        return self.src[self.body_start + 1:self.end - 1]

    @property
    def is_stub(self) -> bool:
        return self.kind == "fn" and self.body_start is not None and bool(_STUB.match(self.body))

    def signature(self, include_docs: bool = True) -> str:
        if self.kind == "fn":
            sig = self.header + ";"
            if self.parent:
                sig = f"// (in impl/trait {self.parent})\n" + sig
        else:
            sig = self.src[self.kw_start:self.end].strip()
        if include_docs and self.docs:
            sig = self.docs + "\n" + sig
        if self.kind != "fn":
            attrs = self.attrs
            if attrs:
                sig = attrs + "\n" + sig
        return sig


def _match(masked: str, i: int, open_c: str, close_c: str) -> int:
    depth = 0
    for j in range(i, len(masked)):
        if masked[j] == open_c:
            depth += 1
        elif masked[j] == close_c:
            depth -= 1
            if depth == 0:
                return j
    return len(masked) - 1


def _impl_name(header_masked: str) -> str:
    h = re.sub(r"<[^<>]*(?:<[^<>]*>[^<>]*)*>", "", header_masked)  # strip generics
    h = h.split(" where ")[0]
    if " for " in h:
        h = h.split(" for ", 1)[1]
    ids = re.findall(r"[A-Za-z_]\w*", h)
    ids = [x for x in ids if x not in ("impl", "pub", "unsafe", "dyn", "mut", "const")]
    return ids[-1] if ids else "?"


def scan_items(src: str, masked: Optional[str] = None, lo: int = 0, hi: Optional[int] = None,
               parent: Optional[str] = None) -> List[RustItem]:
    masked = masked if masked is not None else mask_rust(src)
    hi = len(src) if hi is None else hi
    items: List[RustItem] = []
    i = lo
    while i < hi:
        ch = masked[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "#" and masked[i + 1:i + 3] in ("[", "![") or (ch == "#" and masked[i + 1:i + 2] == "["):
            b = masked.find("[", i)
            i = _match(masked, b, "[", "]") + 1
            continue
        m = _KW.match(masked, i)
        if not m:
            if ch.isalnum() or ch == "_":
                while i < hi and (masked[i].isalnum() or masked[i] == "_"):
                    i += 1
            else:
                i += 1
            continue
        kind = m.group(1)
        kw_start = i
        j = m.end()
        # name
        name = ""
        nm = re.match(r"\s*([A-Za-z_]\w*)", masked[j:])
        if kind == "impl":
            name = ""  # computed after header known
        elif kind == "use":
            name = ""
        elif nm:
            name = nm.group(1)
        # terminator
        pd = 0
        k = j
        body_start = None
        end = None
        while k < hi:
            c = masked[k]
            if c in "([":
                pd += 1
            elif c in ")]":
                pd -= 1
            elif c == "{" and pd == 0:
                if kind in ("const", "static", "type", "use"):
                    k = _match(masked, k, "{", "}") + 1
                    continue
                body_start = k
                end = _match(masked, k, "{", "}") + 1
                break
            elif c == ";" and pd == 0:
                end = k + 1
                break
            k += 1
        if end is None:
            end = hi
        if kind == "macro_rules!":
            nm2 = re.match(r"\s*([A-Za-z_]\w*)", masked[j:])
            name = nm2.group(1) if nm2 else ""
        # leading docs / attrs: walk back over whole lines
        line_start = src.rfind("\n", 0, kw_start) + 1
        start = line_start if not src[line_start:kw_start].strip() else kw_start
        while start > lo:
            prev_end = start - 1
            prev_start = src.rfind("\n", 0, prev_end) + 1
            ln = src[prev_start:prev_end].strip()
            if ln.startswith("///") or ln.startswith("#[") or ln.startswith("#!["):
                start = prev_start
            else:
                break
        it = RustItem(kind=kind, name=name, start=start, kw_start=kw_start, end=end,
                      body_start=body_start, parent=parent, src=src)
        if kind == "impl":
            hdr = masked[kw_start:body_start if body_start is not None else end]
            it.name = _impl_name(hdr)
        if kind in ("impl", "trait", "mod") and body_start is not None:
            it.children = scan_items(src, masked, body_start + 1, end - 1, parent=it.name)
        items.append(it)
        i = end
    return items


def flatten(items: List[RustItem]) -> List[RustItem]:
    out = []
    for it in items:
        out.append(it)
        out.extend(flatten(it.children))
    return out


def find_fn(src: str, name: str, parent: Optional[str] = None) -> Optional[RustItem]:
    for it in flatten(scan_items(src)):
        if it.kind == "fn" and it.name == name and (parent is None or it.parent == parent):
            return it
    return None


def replace_span(src: str, start: int, end: int, new_text: str) -> str:
    return src[:start] + new_text + src[end:]


def replace_item(src: str, item: RustItem, new_text: str) -> str:
    """Replace the whole item (incl. its docs/attrs) with new_text, re-indenting to match."""
    indent = re.match(r"[ \t]*", src[src.rfind("\n", 0, item.kw_start) + 1:item.kw_start]).group(0) if item.parent else ""
    lines = new_text.strip("\n").splitlines()
    if indent:
        lines = [indent + l if l.strip() else l for l in lines]
    new = "\n".join(lines)
    # item.start may sit at line start (already includes indentation); skip it
    s = item.start
    if indent and src[s:s + len(indent)] == indent:
        pass
    return src[:s] + new + src[item.end:]


def replace_body(src: str, item: RustItem, new_body: str) -> str:
    """Replace only the contents of the item's `{ ... }` body, leaving the signature byte-identical."""
    assert item.body_start is not None
    return src[:item.body_start + 1] + new_body + src[item.end - 1:]


def stub_fn(src: str, item: RustItem, label: str) -> str:
    ind = "    " if item.parent else ""
    return replace_body(src, item, f'\n{ind}    todo!("' + label.replace('"', "'") + f'")\n{ind}')

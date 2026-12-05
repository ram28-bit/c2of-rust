"""Dependency-free C parser for translation-unit extraction.

CRUST-Bench projects are plain C99 libraries, so a lexical top-level scanner
(comment/string masking + brace matching) is sufficient and has no native deps.
`tree-sitter-c` can be used as a drop-in cross-check (see docs/NOTES.md) but is
not required.
"""
from __future__ import annotations
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from .models import TranslationUnit

C_EXTS = (".c", ".h")
IDENT = re.compile(r"[A-Za-z_]\w*")
C_KEYWORDS = set("""auto break case char const continue default do double else enum extern float for goto if inline int
long register restrict return short signed sizeof static struct switch typedef union unsigned void volatile while
_Bool bool true false NULL size_t""".split())


def mask_c(src: str) -> str:
    """Blank out comments and the *contents* of string/char literals (same length, newlines kept)."""
    out = list(src)
    n = len(src)
    i = 0

    def blank(a, b):
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c in "\"'":
            q = c
            j = i + 1
            while j < n and src[j] != q:
                if src[j] == "\\":
                    j += 1
                if j < n and src[j] == "\n":
                    break
                j += 1
            blank(i + 1, min(j, n))
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _preprocess_split(src: str, masked: str) -> Tuple[str, List[Tuple[int, int, str]]]:
    """Return masked text with preprocessor lines blanked, plus the directives found (start, end, text)."""
    lines = masked.split("\n")
    orig_lines = src.split("\n")
    directives = []
    out = []
    i = 0
    off = 0
    while i < len(lines):
        ln = lines[i]
        if ln.lstrip().startswith("#"):
            j = i
            text = orig_lines[i]
            while orig_lines[j].rstrip().endswith("\\") and j + 1 < len(lines):
                j += 1
                text += "\n" + orig_lines[j]
            directives.append((i + 1, j + 1, text))
            for k in range(i, j + 1):
                out.append(" " * len(lines[k]))
            i = j + 1
        else:
            out.append(ln)
            i += 1
    return "\n".join(out), directives


@dataclass
class _Stmt:
    start: int
    end: int
    kind: str  # function | type_def | global_var | prototype | other
    name: str
    aliases: List[str] = field(default_factory=list)


def _match_brace(m: str, i: int) -> int:
    depth = 0
    for j in range(i, len(m)):
        if m[j] == "{":
            depth += 1
        elif m[j] == "}":
            depth -= 1
            if depth == 0:
                return j
    return len(m) - 1


def _last_ident(s: str) -> Optional[str]:
    ids = [x for x in IDENT.findall(s) if x not in C_KEYWORDS or x == "bool"]
    return ids[-1] if ids else None


def _classify(m: str, start: int, end: int) -> Optional[_Stmt]:
    text = m[start:end]
    t = text.strip()
    if not t or t == ";":
        return None
    first = IDENT.match(t)
    first_kw = first.group(0) if first else ""
    brace = t.find("{")
    # function definition
    if t.endswith("}") and brace > 0:
        header = t[:brace]
        if header.rstrip().endswith(")") and "=" not in header and first_kw != "typedef":
            name = _last_ident(header[: header.index("(")])
            return _Stmt(start, end, "function", name or "?")
    # normalize trailing ';'
    body = t[:-1] if t.endswith(";") else t
    if first_kw == "typedef":
        aliases: List[str] = []
        if brace > 0:
            tag = IDENT.match(re.sub(r"^typedef\s+(?:struct|enum|union)\s*", "", body))
            if tag and re.match(r"typedef\s+(?:struct|enum|union)\s+" + tag.group(0) + r"\s*\{", body):
                aliases.append(tag.group(0))
            tail = body[_match_brace(body, brace) + 1:]
            names = [_last_ident(p) for p in tail.split(",")]
            names = [n for n in names if n]
            name = names[0] if names else (aliases[0] if aliases else "?")
            aliases += [n for n in names[1:]]
        else:
            fp = re.search(r"\(\s*\*\s*(\w+)\s*\)", body)
            name = fp.group(1) if fp else (_last_ident(re.sub(r"\[[^\]]*\]", "", body)) or "?")
        return _Stmt(start, end, "type_def", name, [a for a in aliases if a != name])
    if first_kw in ("struct", "enum", "union") and brace > 0:
        close = _match_brace(body, brace)
        tail = body[close + 1:].strip()
        tag = IDENT.match(body[len(first_kw):].lstrip())
        if not tail and tag:
            return _Stmt(start, end, "type_def", tag.group(0))
    if first_kw == "extern" or ("(" in body and "=" not in body.split("(")[0] and brace < 0 and not re.search(r"\(\s*\*\s*\w+\s*\)\s*\(", body)):
        nm = _last_ident(body.split("(")[0]) if "(" in body else _last_ident(body)
        return _Stmt(start, end, "prototype", nm or "?")
    head = body.split("=")[0]
    head = re.sub(r"\[[^\]]*\]", "", head)
    fp = re.search(r"\(\s*\*\s*(\w+)\s*\)", head)
    name = fp.group(1) if fp else _last_ident(head)
    return _Stmt(start, end, "global_var", name or "?")


def scan_toplevel(masked: str) -> List[_Stmt]:
    stmts: List[_Stmt] = []
    n = len(masked)
    i = 0
    while i < n:
        while i < n and masked[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        depth_p = depth_b = 0
        first_brace = -1
        j = i
        end = None
        while j < n:
            ch = masked[j]
            if ch in "([":
                depth_p += 1
            elif ch in ")]":
                depth_p = max(0, depth_p - 1)
            elif ch == "{":
                if first_brace < 0:
                    first_brace = j
                depth_b += 1
            elif ch == "}":
                depth_b -= 1
                if depth_b == 0 and depth_p == 0 and first_brace >= 0:
                    header = masked[start:first_brace].rstrip()
                    if header.endswith(")") and "=" not in header and not header.lstrip().startswith("typedef"):
                        end = j + 1
                        break
            elif ch == ";" and depth_b == 0 and depth_p == 0:
                end = j + 1
                break
            j += 1
        if end is None:
            end = n
        st = _classify(masked, start, end)
        if st:
            stmts.append(st)
        i = end
    return stmts


def _line_of(text: str, idx: int) -> int:
    return text.count("\n", 0, idx) + 1


@dataclass
class CProject:
    root: str
    units: Dict[str, TranslationUnit]                       # unit_id -> unit (ordered by file/line)
    deps: Dict[str, List[str]]                              # unit_id -> direct dependency unit ids
    includes: Dict[str, List[str]]                          # file -> resolved local includes
    system_includes: Dict[str, List[str]]                   # file -> <...> includes
    files: List[str]

    def unit_list(self) -> List[TranslationUnit]:
        return list(self.units.values())

    def by_name(self, name: str) -> List[TranslationUnit]:
        return [u for u in self.units.values() if u.name == name or name in u.aliases]


def _find_c_files(root: str) -> List[str]:
    found = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in (".git", "build", "target", "node_modules"))
        for f in sorted(files):
            if f.endswith(C_EXTS):
                found.append(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/"))
    return sorted(found)


def _resolve_include(root: str, from_file: str, inc: str, all_files: Set[str]) -> Optional[str]:
    cands = [os.path.normpath(os.path.join(os.path.dirname(from_file), inc)).replace(os.sep, "/"), inc,
             "include/" + inc, "src/" + inc]
    for c in cands:
        if c in all_files:
            return c
    base = os.path.basename(inc)
    matches = sorted(f for f in all_files if os.path.basename(f) == base)
    return matches[0] if matches else None


def parse_c_project(root: str) -> CProject:
    files = _find_c_files(root)
    fileset = set(files)
    units: Dict[str, TranslationUnit] = {}
    includes: Dict[str, List[str]] = {}
    sysinc: Dict[str, List[str]] = {}
    protos: Dict[str, List[str]] = {}
    pending: List[Tuple[TranslationUnit, str]] = []

    for rel in files:
        with open(os.path.join(root, rel), "r", errors="replace") as fh:
            src = fh.read()
        masked = mask_c(src)
        pmasked, directives = _preprocess_split(src, masked)
        includes[rel], sysinc[rel] = [], []
        for _, _, text in directives:
            m = re.match(r'\s*#\s*include\s*([<"])([^>"]+)[>"]', text)
            if m:
                if m.group(1) == '"':
                    r = _resolve_include(root, rel, m.group(2), fileset)
                    if r and r != rel:
                        includes[rel].append(r)
                else:
                    sysinc[rel].append(m.group(2))
        # object-like #define constants -> global_var units
        for ls, le, text in directives:
            m = re.match(r"\s*#\s*define\s+([A-Za-z_]\w*)\b(?!\()[ \t]+(\S.*)", text, re.S)
            if m:
                name = m.group(1)
                uid = f"{rel}::{name}"
                units[uid] = TranslationUnit(uid, "global_var", name, rel, ls, le, text.strip(), [], [], [], 0)
                pending.append((units[uid], re.sub(r"\\\n", " ", m.group(2))))
        for st in scan_toplevel(pmasked):
            code = src[st.start:st.end].strip()
            sl, el = _line_of(src, st.start), _line_of(src, st.end - 1)
            if st.kind == "prototype":
                protos.setdefault(st.name, []).append(code)
                continue
            if st.kind not in ("function", "type_def", "global_var") or st.name == "?":
                continue
            if st.kind == "global_var" and re.match(r"\s*extern\b", code):
                protos.setdefault(st.name, []).append(code)
                continue
            uid = f"{rel}::{st.name}"
            if uid in units:  # e.g. a #define shadowed by a type with the same name
                uid = f"{uid}@{sl}"
            u = TranslationUnit(uid, st.kind, st.name, rel, sl, el, code, [], list(st.aliases), [], 0)
            units[uid] = u
            pending.append((u, pmasked[st.start:st.end]))

    # header declarations + raw references
    for u, masked_body in pending:
        u.header_declarations = list(protos.get(u.name, []))
        ids = []
        seen = set()
        for m in IDENT.finditer(masked_body):
            w = m.group(0)
            if w in C_KEYWORDS or w == u.name or w in seen:
                continue
            seen.add(w)
            ids.append(w)
        u.references = ids

    # include closure
    closure: Dict[str, Set[str]] = {}
    for f in files:
        seen: Set[str] = {f}
        stack = list(includes.get(f, []))
        while stack:
            x = stack.pop()
            if x in seen:
                continue
            seen.add(x)
            stack.extend(includes.get(x, []))
        closure[f] = seen

    # symbol table
    table: Dict[str, List[TranslationUnit]] = {}
    for u in units.values():
        for nm in [u.name] + u.aliases:
            table.setdefault(nm, []).append(u)

    deps: Dict[str, List[str]] = {}
    for u in units.values():
        out: List[str] = []
        for ref in u.references:
            cands = table.get(ref)
            if not cands:
                continue
            vis = [c for c in cands if c.file_path in closure[u.file_path]]
            pick = (vis or cands)
            # prefer same file, then lexicographic for determinism
            pick = sorted(pick, key=lambda c: (c.file_path != u.file_path, c.file_path, c.start_line))[0]
            if pick.unit_id != u.unit_id and pick.unit_id not in out:
                out.append(pick.unit_id)
        deps[u.unit_id] = sorted(out)

    ordered = dict(sorted(units.items(), key=lambda kv: (kv[1].file_path, kv[1].start_line)))
    return CProject(root, ordered, deps, includes, sysinc, files)

"""Isolated per-run workspace, immutable-ground-truth guard and AST-aware splicer."""
from __future__ import annotations
import hashlib
import os
import re
import shutil
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from analyzer.models import TranslationUnit
from analyzer.rust_items import (RustItem, flatten, find_fn, replace_item, scan_items, stub_fn)
from analyzer.rust_skeleton import RustSkeleton, find_rust_sources

CODE_BLOCK = re.compile(r"```(?:rust|rs)?[ \t]*\n(.*?)```", re.S)


def extract_rust_blocks(text: str) -> List[str]:
    blocks = [m.group(1) for m in CODE_BLOCK.finditer(text)]
    if not blocks and text.strip().startswith(("pub ", "fn ", "use ", "impl ", "struct ", "enum ", "//")):
        blocks = [text]
    return blocks


def extract_rust_code(text: str) -> Optional[str]:
    blocks = extract_rust_blocks(text)
    return "\n\n".join(b.strip("\n") for b in blocks) if blocks else None


def _sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


@dataclass
class SpliceResult:
    ok: bool
    reason: str = ""
    backups: Dict[str, str] = field(default_factory=dict)       # rel path -> original text
    touched: List[str] = field(default_factory=list)
    used_unsafe: bool = False
    warnings: List[str] = field(default_factory=list)


class Workspace:
    def __init__(self, task, run_id: str, root: str = "workspaces", copy_c: bool = True):
        self.task, self.run_id = task, run_id
        self.path = os.path.abspath(os.path.join(root, run_id, task.name))
        if os.path.exists(self.path):
            shutil.rmtree(self.path)
        shutil.copytree(task.rust_dir, self.path, ignore=shutil.ignore_patterns("target", ".git"))
        if copy_c:
            shutil.copytree(task.c_dir, os.path.join(self.path, "c_src"), ignore=shutil.ignore_patterns(".git"))
        self._test_hashes = self._hash_protected()
        self._sig_snapshot = RustSkeleton(self.path).public_signature_snapshot()
        self._inline_tests = self._inline_test_text()

    # ----------------------------------------------------------------- immutability guard
    def _protected_files(self) -> List[str]:
        out = []
        for d, dirs, files in os.walk(self.path):
            dirs[:] = [x for x in dirs if x not in ("target", ".git", "c_src")]
            rel_d = os.path.relpath(d, self.path)
            for f in files:
                rel = os.path.normpath(os.path.join(rel_d, f)).replace(os.sep, "/")
                if rel.startswith("tests/") or rel in ("Cargo.toml", "Cargo.lock", "rust-toolchain.toml", "rust-toolchain", "build.rs"):
                    out.append(rel)
        return sorted(out)

    def _hash_protected(self) -> Dict[str, str]:
        return {r: _sha(os.path.join(self.path, r)) for r in self._protected_files()}

    def _inline_test_text(self) -> Dict[str, str]:
        out = {}
        for rel in find_rust_sources(self.path):
            text = _slurp(os.path.join(self.path, rel))
            tests = [it.text.strip() for it in scan_items(text) if "cfg(test)" in it.attrs]
            if tests:
                out[rel] = "\n".join(tests)
        return out

    def integrity_violations(self) -> List[str]:
        """Empty list == tests / manifest / skeleton signatures untouched."""
        v = []
        now = self._hash_protected()
        for rel, h in self._test_hashes.items():
            if rel not in now:
                v.append(f"protected file deleted: {rel}")
            elif now[rel] != h:
                v.append(f"protected file modified: {rel}")
        for rel in now:
            if rel not in self._test_hashes:
                v.append(f"unexpected new protected file: {rel}")
        for rel, txt in self._inline_tests.items():
            p = os.path.join(self.path, rel)
            cur = _slurp(p) if os.path.exists(p) else ""
            cur_tests = "\n".join(it.text.strip() for it in scan_items(cur) if "cfg(test)" in it.attrs)
            if cur_tests != txt:
                v.append(f"inline #[cfg(test)] module modified: {rel}")
        snap = RustSkeleton(self.path).public_signature_snapshot()
        for k, hdr in self._sig_snapshot.items():
            if k not in snap:
                v.append(f"skeleton declaration removed: {k}")
            elif snap[k] != hdr:
                v.append(f"skeleton signature changed: {k}")
        return v

    # ----------------------------------------------------------------- file helpers
    def read(self, rel: str) -> str:
        return _slurp(os.path.join(self.path, rel))

    def write(self, rel: str, text: str) -> None:
        p = os.path.join(self.path, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)

    def is_writable_path(self, rel: str) -> bool:
        rel = os.path.normpath(rel).replace(os.sep, "/")
        if rel.startswith(("..", "/")):
            return False
        return rel.startswith("src/") and rel.endswith(".rs")

    def rust_files(self) -> List[str]:
        return find_rust_sources(self.path)

    def restore(self, backups: Dict[str, str]) -> None:
        for rel, text in backups.items():
            self.write(rel, text)

    # ----------------------------------------------------------------- splicing
    def _locate_fn(self, name: str, parent: Optional[str]) -> Optional[Tuple[str, RustItem]]:
        best = None
        for rel in self.rust_files():
            text = self.read(rel)
            for top in scan_items(text):
                if "cfg(test)" in top.attrs:
                    continue
                for it in flatten([top]):
                    if it.kind == "fn" and it.name == name and (parent is None or it.parent == parent):
                        cand = (rel, it)
                        if parent is None and it.parent is not None:
                            best = best or cand
                            continue
                        return cand
        return best

    def _has_decl(self, kind_names: Tuple[str, ...], name: str) -> bool:
        for rel in self.rust_files():
            for it in flatten(scan_items(self.read(rel))):
                if it.kind in kind_names and it.name == name:
                    return True
        return False

    def splice(self, code: str, default_file: str = "src/lib.rs", allow_unsafe: bool = False) -> SpliceResult:
        """Insert/replace every item of `code` in place, never touching other units or skeleton signatures."""
        res = SpliceResult(ok=True)
        res.used_unsafe = bool(re.search(r"\bunsafe\b", re.sub(r"//[^\n]*", "", code)))
        if res.used_unsafe and not allow_unsafe:
            res.ok, res.reason = False, "candidate uses `unsafe`"
            return res
        items = scan_items(code)
        if not items:
            return SpliceResult(ok=False, reason="no Rust items found in code block")
        files = self.rust_files()
        if default_file not in files:
            default_file = "src/lib.rs" if "src/lib.rs" in files else (files[0] if files else "src/lib.rs")

        def backup(rel):
            if rel not in res.backups:
                p = os.path.join(self.path, rel)
                res.backups[rel] = _slurp(p) if os.path.exists(p) else ""

        appended: List[Tuple[str, str]] = []
        uses: List[Tuple[str, str]] = []

        def handle_fn(it: RustItem, parent: Optional[str]):
            loc = self._locate_fn(it.name, parent)
            text = it.text
            if loc:
                rel, old = loc
                backup(rel)
                self.write(rel, replace_item(self.read(rel), old, text))
                res.touched.append(f"{rel}::{(parent + '::') if parent else ''}{it.name}")
            else:
                appended.append((default_file, text))
                res.warnings.append(f"fn `{it.name}` not in skeleton; appended to {default_file}")

        for it in items:
            if it.kind == "fn":
                handle_fn(it, None)
            elif it.kind in ("impl", "trait") and it.children:
                for ch in it.children:
                    if ch.kind == "fn":
                        handle_fn(ch, it.name)
            elif it.kind == "use":
                uses.append((default_file, it.text.strip()))
            elif it.kind in ("struct", "enum", "union", "type", "const", "static"):
                if self._has_decl((it.kind,), it.name):
                    res.warnings.append(f"{it.kind} `{it.name}` already defined by skeleton; kept skeleton version")
                else:
                    appended.append((default_file, it.text))
            elif it.kind in ("mod",) or it.name == "tests":
                res.warnings.append(f"ignored {it.kind} `{it.name}`")
            else:
                appended.append((default_file, it.text))
        for rel, text in appended:
            backup(rel)
            cur = self.read(rel)
            self.write(rel, cur.rstrip("\n") + "\n\n" + text.strip("\n") + "\n")
            res.touched.append(f"{rel}::(appended)")
        for rel, u in uses:
            backup(rel)
            cur = self.read(rel)
            if u not in cur:
                first = next((x for x in scan_items(cur) if x.kind == "use"), None)
                pos = first.start if first else 0
                self.write(rel, cur[:pos] + u + "\n" + cur[pos:])
        viol = [v for v in self.integrity_violations() if "signature" in v or "removed" in v or "protected" in v or "inline" in v]
        if viol:
            self.restore(res.backups)
            return SpliceResult(ok=False, reason="; ".join(viol[:3]), backups={}, used_unsafe=res.used_unsafe)
        return res

    def test_index(self) -> Dict[str, set]:
        """test fn name -> set of identifiers appearing in its body (tests/*.rs and inline #[cfg(test)] mods)."""
        idx: Dict[str, set] = {}
        for rel in self._protected_files() + self.rust_files():
            if not rel.endswith(".rs"):
                continue
            text = self.read(rel)
            for it in flatten(scan_items(text)):
                if it.kind == "fn" and it.body_start is not None and ("#[test]" in it.attrs or "test" in it.attrs.replace("cfg(test)", "")
                                                                     or it.name.startswith("test_") or rel.startswith("tests/")):
                    if rel.startswith("tests/") and not ("#[test]" in it.attrs or it.name.startswith("test")):
                        continue
                    idx[it.name] = set(re.findall(r"[A-Za-z_]\w*", it.body))
        return idx

    def tests_for_names(self, rust_names, unit_names=()) -> List[str]:
        """Tests that call any of rust_names (precise), plus tests whose name mentions a unit name (fallback)."""
        want = set(rust_names)
        out = set()
        norm_units = [re.sub(r"[^a-z0-9]", "", n.lower()) for n in unit_names if len(n) >= 3]
        for tname, ids in self.test_index().items():
            if ids & want or any(n in re.sub(r"[^a-z0-9]", "", tname.lower()) for n in norm_units):
                out.add(tname)
        return sorted(out)

    def stub_functions(self, units: List[TranslationUnit], skeleton_cls=RustSkeleton) -> List[str]:
        """Turn each unit's Rust fn body into todo!("failed_unit_<id>"), keeping the signature byte-identical."""
        done = []
        for u in units:
            if u.kind != "function":
                continue
            sk = skeleton_cls(self.path)
            for si in sk.lookup(u)[:1]:
                text = self.read(si.file)
                it = next((x for x in flatten(scan_items(text)) if x.kind == "fn" and x.name == si.item.name
                           and x.parent == si.item.parent), None)
                if it and it.body_start is not None:
                    self.write(si.file, stub_fn(text, it, f"failed_unit_{u.unit_id}"))
                    done.append(u.unit_id)
        return done


def _slurp(path):
    with open(path, "r", errors="replace") as fh:
        return fh.read()

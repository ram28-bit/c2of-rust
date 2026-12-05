"""Isolated cargo verification with structured, prompt-friendly diagnostics."""
from __future__ import annotations
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Dict, List, Optional


class CargoNotFound(RuntimeError):
    pass


@dataclass
class Diagnostic:
    code: Optional[str]
    message: str
    file: str = ""
    line: int = 0
    rendered: str = ""

    def short(self) -> str:
        loc = f"{self.file}:{self.line}" if self.file else ""
        return f"error{'[' + self.code + ']' if self.code else ''}: {self.message}" + (f"  --> {loc}" if loc else "")


@dataclass
class VerificationResult:
    compile_ok: bool = False
    tests_ok: Optional[bool] = None          # None = not run / deferred
    tests_run: int = 0
    tests_passed: int = 0
    failed_tests: List[str] = field(default_factory=list)
    test_results: Dict[str, bool] = field(default_factory=dict)
    panic_messages: List[str] = field(default_factory=list)
    panic_by_test: Dict[str, str] = field(default_factory=dict)
    diagnostics: List[Diagnostic] = field(default_factory=list)
    timed_out: bool = False
    deferred_dependency: bool = False        # failing tests only hit not-yet-translated stubs
    phase: str = "check"
    raw_tail: str = ""

    @property
    def passed(self) -> bool:
        return self.compile_ok and self.tests_ok is not False and not self.timed_out

    @property
    def evidence(self) -> str:
        if not self.passed:
            return "failed"
        if self.tests_run > 0 and self.tests_ok:
            return "tests"
        return "compile_only"

    def error_codes(self) -> List[str]:
        return [d.code for d in self.diagnostics if d.code]

    def prompt_text(self, max_chars: int = 3000, max_diags: int = 8) -> str:
        """Concise diagnostics: rendered rustc output for the first few errors, then one-liners, then test failures."""
        parts: List[str] = []
        if self.timed_out:
            parts.append(f"[{self.phase}] timed out")
        for i, d in enumerate(self.diagnostics[:max_diags]):
            parts.append((d.rendered.strip() if i < 3 and d.rendered else d.short()))
        if len(self.diagnostics) > max_diags:
            parts.append(f"... and {len(self.diagnostics) - max_diags} more errors")
        if self.compile_ok and self.tests_ok is False:
            for name in self.failed_tests[:5]:
                parts.append(f"test `{name}` FAILED")
            for msg in self.panic_messages[:5]:
                parts.append(msg)
        if not parts and not self.passed:
            parts.append(self.raw_tail[-800:] or "verification failed (no diagnostics captured)")
        text = "\n\n".join(parts)
        if len(text) > max_chars:
            text = text[:max_chars] + "\n... [truncated]"
        return text


_STUB_HIT = re.compile(r"not implemented|not yet implemented|failed_unit_", re.I)


class Verifier:
    def __init__(self, workspace_path: str, cargo: str = "cargo", compile_timeout: float = 60.0,
                 test_timeout: float = 120.0, offline: bool = False, extra_env: Optional[Dict[str, str]] = None):
        self.path, self.cargo = workspace_path, cargo
        self.compile_timeout, self.test_timeout, self.offline = compile_timeout, test_timeout, offline
        self.env = {**os.environ, "CARGO_TERM_COLOR": "never", **(extra_env or {})}
        if shutil.which(cargo) is None and not os.path.isfile(cargo):
            raise CargoNotFound(f"`{cargo}` not found on PATH. Install a Rust toolchain (https://rustup.rs) or pass --cargo.")

    def _run(self, args: List[str], timeout: float):
        cmd = [self.cargo] + args + (["--offline"] if self.offline and args[0] in ("check", "test", "build") else [])
        try:
            p = subprocess.run(cmd, cwd=self.path, capture_output=True, text=True, timeout=timeout, env=self.env)
            return p.returncode, p.stdout, p.stderr, False
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = (e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
            return -1, out, err, True

    @staticmethod
    def parse_json_diagnostics(stdout: str) -> List[Diagnostic]:
        diags: List[Diagnostic] = []
        seen = set()
        for line in stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                j = json.loads(line)
            except Exception:
                continue
            if j.get("reason") != "compiler-message":
                continue
            m = j.get("message") or {}
            if m.get("level") != "error":
                continue
            msg = m.get("message", "")
            if msg.startswith("aborting due to") or msg.startswith("could not compile"):
                continue
            code = (m.get("code") or {}).get("code")
            span = next((s for s in m.get("spans", []) if s.get("is_primary")), (m.get("spans") or [{}])[0] if m.get("spans") else {})
            d = Diagnostic(code, msg, span.get("file_name", ""), span.get("line_start", 0), m.get("rendered", "") or "")
            key = (d.code, d.message, d.file, d.line)
            if key not in seen:
                seen.add(key)
                diags.append(d)
        return diags

    @staticmethod
    def parse_test_output(text: str):
        results: Dict[str, bool] = {}
        panics: List[str] = []
        pmap: Dict[str, str] = {}
        for line in text.splitlines():
            m = re.match(r"^test (\S+) \.\.\. (ok|FAILED|ignored)", line.strip())
            if m and m.group(2) != "ignored":
                results[m.group(1)] = (m.group(2) == "ok")
        for m in re.finditer(r"thread '([^']*)' panicked at ([^\n]*)\n([^\n]*(?:\n(?:  left|  right|\s+left|\s+right)[^\n]*)*)", text):
            msg = m.group(3).strip()
            panics.append(f"panic in `{m.group(1)}` at {m.group(2).strip().rstrip(':')}: {msg}")
            pmap[m.group(1)] = msg
        for m in re.finditer(r"thread '([^']*)' panicked at ([^\n:]+:\d+:\d+): ([^\n]+)", text):  # rustc>=1.73 one-line form
            pmap.setdefault(m.group(1), m.group(3).strip())
            s = f"panic in `{m.group(1)}` at {m.group(2)}: {m.group(3).strip()}"
            if s not in panics:
                panics.append(s)
        return results, panics, pmap

    # ------------------------------------------------------------------ public API
    def check(self) -> VerificationResult:
        rc, out, err, to = self._run(["check", "--all-targets", "--message-format=json"], self.compile_timeout)
        diags = self.parse_json_diagnostics(out)
        r = VerificationResult(compile_ok=(rc == 0 and not to), diagnostics=diags, timed_out=to, phase="check",
                               raw_tail=(err or out)[-2000:])
        if not r.compile_ok and not diags and not to:
            r.diagnostics = [Diagnostic(None, (err.strip().splitlines() or ["cargo check failed"])[-1][:300], rendered=err[-1500:])]
        return r

    def run_tests(self, filters: Optional[List[str]] = None, compile_result: Optional[VerificationResult] = None) -> VerificationResult:
        args = ["test", "--message-format=json", "--"] + ["--nocapture"] + list(filters or [])
        rc, out, err, to = self._run(args, self.test_timeout)
        r = compile_result or VerificationResult(compile_ok=True)
        r.phase = "test"
        r.timed_out = r.timed_out or to
        diags = self.parse_json_diagnostics(out)
        if diags:  # tests failed to *compile*
            r.compile_ok, r.diagnostics, r.tests_ok = False, diags, None
            return r
        plain = "\n".join(l for l in (out + "\n" + err).splitlines() if not l.strip().startswith("{"))
        results, panics, pmap = self.parse_test_output(plain)
        r.test_results, r.panic_messages, r.panic_by_test = results, panics, pmap
        r.tests_run = len(results)
        r.tests_passed = sum(1 for v in results.values() if v)
        r.failed_tests = sorted(k for k, v in results.items() if not v)
        r.raw_tail = plain[-2000:]
        if to:
            r.tests_ok = False
        elif rc != 0 and not results and "error" in err.lower():
            r.compile_ok = False
            r.diagnostics = [Diagnostic(None, (err.strip().splitlines() or ["cargo test failed"])[-1][:300], rendered=err[-1500:])]
            r.tests_ok = None
        else:
            r.tests_ok = (rc == 0 and not r.failed_tests) if results or rc == 0 else False
        return r

    def verify_unit(self, test_filters: Optional[List[str]] = None) -> VerificationResult:
        """cargo check (+ filtered cargo test). Failures that only reach not-yet-translated stubs are *deferred*."""
        r = self.check()
        if not r.compile_ok:
            return r
        r = self.run_tests(test_filters, r)
        real = [t for t in r.failed_tests if not _STUB_HIT.search(r.panic_by_test.get(t, ""))]
        if r.failed_tests and not real:
            # every failure only reached a not-yet-translated stub => not this unit's fault; final end-to-end run decides
            r.deferred_dependency = True
            r.tests_ok = True if r.tests_passed > 0 else None
            r.failed_tests = []
        elif real:
            r.failed_tests = real
            r.panic_messages = [p for p in r.panic_messages if not _STUB_HIT.search(p)]
        return r

    def verify_full(self) -> VerificationResult:
        r = self.check()
        if not r.compile_ok:
            return r
        return self.run_tests(None, r)

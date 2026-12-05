import os, shutil, tempfile, unittest
from tests import ROOT
from harness import *
from analyzer.prompt_template import load_prompts
from telemetry import *
from telemetry.llm_client import MockAdapter
from eval.mock_policy import ToyMockResponder

TOY = os.path.join(ROOT, "examples", "toy_task")
FAKE = os.path.join(ROOT, "tests", "fixtures", "fake_cargo")
PRICING = PricingTable.from_yaml(os.path.join(ROOT, "config", "pricing.yaml"))


def run(tier1_fail=(), always_fail=(), tier2="claude-sonnet-4-5", K=1, max_tokens=300000, allow_unsafe=False, responder=None):
    d = tempfile.mkdtemp()
    resp = responder or ToyMockResponder(os.path.join(TOY, "mock_solutions.json"), tier1_fail, always_fail)
    logger = TelemetryLogger("r", d, "e", "ours")
    llm = LLMClient(PRICING, logger, None, {"anthropic": MockAdapter(resp), "openai_compatible": MockAdapter(resp)})
    ub = UnitBudget(4000, 512)
    cfg = MigrationConfig("qwen-2.5-coder-32b-instruct", tier2, K, ub, allow_unsafe)
    m = TwoTierMigrator(load_task(TOY), llm, load_prompts(os.path.join(ROOT, "prompts")), cfg,
                        lambda p: Verifier(p, FAKE), "r1", d + "/ws", BudgetController(1.0, max_tokens, ub))
    return m, m.run(), d


class MigratorTests(unittest.TestCase):
    def test_all_tier1(self):
        m, r, d = run()
        self.assertEqual(r.score.verified_units, 6)
        self.assertTrue(r.score.all_tests_pass)
        self.assertEqual({o.status for o in r.outcomes if o.kind == "function"}, {"VERIFIED_TIER1"})
        recs = open(os.path.join(d, "r", "telemetry.jsonl")).read().splitlines()
        self.assertFalse(any('"tier": "tier2"' in l for l in recs))          # no escalation when tier1 passes

    def test_escalation_only_on_failure(self):
        m, r, d = run(tier1_fail={"clamp_abs", "is_even"})
        st = {o.unit_id.split("::")[-1]: o for o in r.outcomes if o.kind == "function"}
        self.assertEqual(st["clamp_abs"].status, "VERIFIED_TIER2")
        self.assertEqual(st["is_even"].status, "VERIFIED_TIER2")      # SCC repaired together
        self.assertEqual(st["is_odd"].status, "VERIFIED_TIER2")
        self.assertEqual(st["abs_val"].status, "VERIFIED_TIER1")
        self.assertEqual(r.score.verified_units, 6)

    def test_stub_fallback_preserves_signature_and_taxonomy(self):
        m, r, _ = run(always_fail={"manhattan"})
        o = next(o for o in r.outcomes if o.unit_id.endswith("manhattan"))
        self.assertEqual((o.status, o.failure_category), ("FAILED", "test_assertion_failure"))
        lib = m.ws.read("src/lib.rs")
        self.assertIn('pub fn manhattan(a: Point, b: Point) -> i32 {', lib)
        self.assertIn('todo!("failed_unit_src/mathutil.c::manhattan")', lib)
        self.assertEqual(m.ws.integrity_violations(), [])
        self.assertEqual(r.score.verified_units, 5)

    def test_single_tier_repair_label(self):
        _, r, d = run(tier1_fail={"abs_val"}, tier2=None)
        recs = open(os.path.join(d, "r", "telemetry.jsonl")).read()
        self.assertIn('"tier": "repair"', recs)

    def test_budget_exhaustion_stops_and_stubs(self):
        m, r, _ = run(max_tokens=1500)
        self.assertTrue(r.budget_exhausted)
        self.assertTrue(any(o.failure_category == "timeout_or_budget_exceeded" for o in r.outcomes))
        self.assertLessEqual(r.spent_tokens, 1500)

    def test_unsafe_rejected(self):
        class R(ToyMockResponder):
            def __call__(self, req):
                return "```rust\npub fn abs_val(x: i32) -> i32 { unsafe { x.abs() } }\n```"
        resp = R(os.path.join(TOY, "mock_solutions.json"))
        m, r, _ = run(responder=resp, tier2=None, K=0)
        o = next(o for o in r.outcomes if o.unit_id.endswith("abs_val"))
        self.assertEqual(o.failure_category, "unsafe_or_ffi_required")

    def test_signature_tampering_rejected(self):
        class R(ToyMockResponder):
            def __call__(self, req):
                return "```rust\npub fn abs_val(x: i64) -> i64 { x.abs() }\n```"
        m, r, _ = run(responder=R(os.path.join(TOY, "mock_solutions.json")), tier2=None, K=0)
        o = next(o for o in r.outcomes if o.unit_id.endswith("abs_val"))
        self.assertEqual(o.failure_category, "type_signature_mismatch")
        self.assertIn("pub fn abs_val(x: i32) -> i32", m.ws.read("src/lib.rs"))


class WorkspaceTests(unittest.TestCase):
    def test_test_tampering_detected(self):
        d = tempfile.mkdtemp()
        ws = Workspace(load_task(TOY), "w", d)
        self.assertEqual(ws.integrity_violations(), [])
        ws.write("tests/test_mathutil.rs", "// edited")
        self.assertTrue(any("protected file modified" in v for v in ws.integrity_violations()))

    def test_write_paths(self):
        ws = Workspace(load_task(TOY), "w2", tempfile.mkdtemp())
        self.assertTrue(ws.is_writable_path("src/lib.rs"))
        self.assertFalse(ws.is_writable_path("tests/x.rs"))
        self.assertFalse(ws.is_writable_path("../evil.rs"))
        self.assertFalse(ws.is_writable_path("Cargo.toml"))


class VerifierParsing(unittest.TestCase):
    def test_json_diagnostics(self):
        line = ('{"reason":"compiler-message","message":{"rendered":"error[E0382]: x\\n","code":{"code":"E0382"},"level":"error",'
                '"message":"borrow of moved value","spans":[{"file_name":"src/lib.rs","line_start":9,"is_primary":true}]}}')
        d = Verifier.parse_json_diagnostics(line + "\nnoise\n")
        self.assertEqual((d[0].code, d[0].line), ("E0382", 9))
        self.assertEqual(classify_failure(VerificationResult(compile_ok=False, diagnostics=d)), "borrow_checker")

    def test_taxonomy_codes(self):
        mk = lambda c: VerificationResult(compile_ok=False, diagnostics=[Diagnostic(c, "m")])
        self.assertEqual(classify_failure(mk("E0597")), "lifetime_error")
        self.assertEqual(classify_failure(mk("E0308")), "type_signature_mismatch")
        self.assertEqual(classify_failure(mk("E0133")), "unsafe_or_ffi_required")
        self.assertEqual(classify_failure(mk("E0425")), "other_compile_error")
        self.assertEqual(classify_failure(VerificationResult(compile_ok=True, tests_ok=False)), "test_assertion_failure")
        self.assertEqual(classify_failure(None, budget_exhausted=True), "timeout_or_budget_exceeded")


if __name__ == "__main__":
    unittest.main()

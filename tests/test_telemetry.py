import json, os, sqlite3, tempfile, unittest
from tests import ROOT
from telemetry import *
from telemetry.llm_client import OpenAIAdapter, AnthropicAdapter, MockAdapter, user_msg

PRICING = PricingTable.from_yaml(os.path.join(ROOT, "config", "pricing.yaml"))


class UsageNormalisation(unittest.TestCase):
    def test_openai_cached(self):
        u = OpenAIAdapter.normalise_usage({"prompt_tokens": 1000, "completion_tokens": 50, "prompt_tokens_details": {"cached_tokens": 600}})
        self.assertEqual((u.uncached_input, u.cache_read, u.cache_write, u.output), (400, 600, 0, 50))

    def test_anthropic_cache(self):
        u = AnthropicAdapter.normalise_usage({"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 300})
        self.assertEqual((u.uncached_input, u.cache_read, u.cache_write, u.output), (100, 900, 300, 20))

    def test_vllm_without_cache_fields_and_deepseek(self):
        u = OpenAIAdapter.normalise_usage({"prompt_tokens": 500, "completion_tokens": 10})
        self.assertEqual((u.uncached_input, u.cache_read), (500, 0))
        u = OpenAIAdapter.normalise_usage({"prompt_tokens": 500, "completion_tokens": 10, "prompt_cache_hit_tokens": 200})
        self.assertEqual((u.uncached_input, u.cache_read), (300, 200))


class PricingTests(unittest.TestCase):
    def test_exact_cost(self):
        # sonnet: 3.00 / 0.30 / 3.75 / 15.00 per 1M
        u = Usage(uncached_input=1_000_000, cache_read=2_000_000, cache_write=1_000_000, output=100_000)
        self.assertAlmostEqual(PRICING.cost("claude-sonnet-4-5", u), 3.0 + 0.6 + 3.75 + 1.5)

    def test_effective_tokens(self):
        u = Usage(cache_read=1000, output=100)
        self.assertAlmostEqual(PRICING.effective_tokens("claude-sonnet-4-5", u), 1000 * 0.1 + 100 * 5)


class LoggerBudgetClient(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.logger = TelemetryLogger("r", self.d, "e", "m")

    def client(self, budget=None, text="ok"):
        return LLMClient(PRICING, self.logger, budget, {"anthropic": MockAdapter(lambda r: text)})

    def req(self, **kw):
        return LLMRequest(model_id="claude-haiku-4-5", system="S" * 400, messages=[user_msg([("P" * 400, True), ("q", False)])],
                          repo_name="repo", unit_id="u", tier="tier1", method_name="m", **kw)

    def test_persistence_jsonl_and_sqlite(self):
        c = self.client()
        c.complete(self.req())
        c.complete(self.req())
        rows = [json.loads(l) for l in open(self.logger.jsonl_path)]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["billed_cache_read_tokens"] > 0, True)       # second call hits simulated prefix cache
        self.assertTrue(rows[0]["simulated"])
        n = sqlite3.connect(self.logger.db_path).execute("select count(*) from calls").fetchone()[0]
        self.assertEqual(n, 2)
        self.assertEqual(rows[0]["total_billed_tokens"], sum(rows[0][k] for k in
                         ("billed_uncached_input_tokens", "billed_cache_read_tokens", "billed_cache_write_tokens", "billed_output_tokens")))

    def test_budget_exhausted_before_dispatch(self):
        b = BudgetController(max_repo_total_tokens=100, unit_budget=UnitBudget(1000, 50))
        with self.assertRaises(BudgetExhaustedError):
            self.client(b).complete(self.req())
        self.assertFalse(os.path.exists(self.logger.jsonl_path) and open(self.logger.jsonl_path).read())   # no call was made/logged

    def test_usd_ceiling_and_output_clamp(self):
        b = BudgetController(max_repo_budget_usd=0.0000001, unit_budget=UnitBudget(1000, 50))
        with self.assertRaises(BudgetExhaustedError):
            self.client(b).complete(self.req())
        b2 = BudgetController(unit_budget=UnitBudget(1000, 7))
        r = self.req(); r.max_output_tokens = 999
        self.client(b2).complete(r)
        self.assertEqual(r.max_output_tokens, 7)

    def test_metrics(self):
        c = self.client()
        for _ in range(3):
            c.complete(self.req())
        m = compute_efficiency_metrics("r", self.d, verified_units=2)
        self.assertEqual(m["n_calls"], 3)
        self.assertAlmostEqual(m["tokens_per_verified_unit"], m["billed_tokens"]["total"] / 2)
        self.assertAlmostEqual(m["usd_per_verified_unit"], m["total_usd"] / 2)
        b = m["billed_tokens"]
        self.assertAlmostEqual(m["cache_hit_rate"], b["cache_read"] / (b["uncached_input"] + b["cache_read"] + b["cache_write"]))


if __name__ == "__main__":
    unittest.main()

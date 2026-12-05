import json, os, subprocess, sys, tempfile, unittest
from tests import ROOT
from eval.dataset import TaskInfo, select_subset, size_bucket, feature_scores, build_manifest
from eval.analyze_rqs import interp_cost_at, load_runs, rq1, rq2, rq3, main as analyze_main
from eval.baselines.c2saferrust import slice_reverse_topological
from eval import run_benchmark

FAKE = os.path.join(ROOT, "tests", "fixtures", "fake_cargo")


class DatasetTests(unittest.TestCase):
    def infos(self):
        out = []
        for i in range(24):
            out.append(TaskInfo(f"t{i:02d}", "", 5 + i, 5 + i, size_bucket(5 + i), ["pointer_heavy", "manual_memory", "string_parsing", "algorithmic_numeric"][i % 4], {}))
        return out

    def test_deterministic_and_stratified(self):
        a = select_subset(self.infos(), 8, 42)
        b = select_subset(self.infos(), 8, 42)
        self.assertEqual([x.name for x in a], [x.name for x in b])
        self.assertEqual(len(a), 8)
        self.assertGreaterEqual(len({x.size_bucket for x in a}), 2)
        self.assertGreaterEqual(len({x.primary_feature for x in a}), 3)
        self.assertNotEqual([x.name for x in a], [x.name for x in select_subset(self.infos(), 8, 7)])

    def test_buckets_and_features(self):
        self.assertEqual([size_bucket(n) for n in (3, 8, 9, 20, 21)], ["small", "small", "medium", "medium", "large"])
        s = feature_scores("char *p = malloc(10); free(p); strlen(p);")
        self.assertGreater(s["manual_memory"], 0)

    def test_manifest_roundtrip(self):
        d = tempfile.mkdtemp()
        m = build_manifest(os.path.join(ROOT, "examples"), 5, os.path.join(d, "m.json"))
        self.assertEqual(m[0].name, "toy_task")
        self.assertEqual(build_manifest("nonexistent", 5, os.path.join(d, "m.json"))[0].name, "toy_task")   # manifest reused


class AnalysisTests(unittest.TestCase):
    def test_interpolation(self):
        pts = [(0.1, 0.2), (0.3, 0.6), (0.5, 0.8)]
        self.assertAlmostEqual(interp_cost_at(pts, 0.4), 0.2)
        self.assertIsNone(interp_cost_at(pts, 0.9))
        self.assertAlmostEqual(interp_cost_at(pts, 0.1), 0.1)

    def test_end_to_end_mock_pipeline(self):
        d = tempfile.mkdtemp()
        run_benchmark.main(["--mock", "--cargo", FAKE, "--runs-dir", d + "/runs", "--workspace-root", d + "/ws",
                            "--methods", "ours_budget_harness,baseline_gen_repair,baseline_single_agent,baseline_c2saferrust"])
        runs = load_runs(d + "/runs")
        self.assertEqual({r["method"] for r in runs}, {"ours_budget_harness", "baseline_gen_repair", "baseline_single_agent", "baseline_c2saferrust"})
        ours = next(r for r in runs if r["method"] == "ours_budget_harness")
        self.assertEqual(ours["verified"], 5)
        self.assertTrue(ours["metrics"]["simulated"])
        r1, par = rq1(runs)
        self.assertTrue(par)
        r2 = rq2(runs)
        self.assertGreater(r2[0]["tier2_escalation_rate"], 0)
        analyze_main(["--runs-dir", d + "/runs", "--out", d + "/rep", "--pricing", os.path.join(ROOT, "config", "pricing.yaml")])
        for f in ("report.md", "tables.tex", "rq1_efficiency.csv", "rq3_repo_failures.csv", "measurement_gap.csv"):
            self.assertTrue(os.path.exists(os.path.join(d, "rep", f)), f)
        self.assertIn("SIMULATED", open(os.path.join(d, "rep", "report.md")).read())

    def test_resume_skips_done_repos(self):
        d = tempfile.mkdtemp()
        args = ["--mock", "--cargo", FAKE, "--runs-dir", d + "/runs", "--workspace-root", d + "/ws", "--methods", "ours_budget_harness"]
        run_benchmark.main(args)
        n1 = len(open(d + "/runs/mock_demo__ours_budget_harness/telemetry.jsonl").readlines())
        run_benchmark.main(args)
        n2 = len(open(d + "/runs/mock_demo__ours_budget_harness/telemetry.jsonl").readlines())
        self.assertEqual(n1, n2)


class C2RustSlicing(unittest.TestCase):
    def test_callees_first(self):
        d = tempfile.mkdtemp()
        p = d + "/a.rs"
        open(p, "w").write('pub unsafe extern "C" fn top() -> i32 { mid() }\npub unsafe extern "C" fn mid() -> i32 { leaf() }\npub unsafe extern "C" fn leaf() -> i32 { 1 }\n')
        names = [s["name"] for s in slice_reverse_topological([p])]
        self.assertEqual(names, ["leaf", "mid", "top"])


if __name__ == "__main__":
    unittest.main()

import os, shutil, tempfile, unittest
from tests import ROOT
from analyzer import (parse_c_project, build_dependency_graph, RustSkeleton, ContextBuilder, count_tokens)
from analyzer.prompt_template import load_prompts
from analyzer.rust_items import scan_items, flatten, find_fn, replace_item

TOY = os.path.join(ROOT, "examples", "toy_task")


def toy():
    p = parse_c_project(os.path.join(TOY, "cproject"))
    return p, build_dependency_graph(p), RustSkeleton(os.path.join(TOY, "rbench"))


class CParserTests(unittest.TestCase):
    def test_units_and_kinds(self):
        p, _, _ = toy()
        kinds = {u.name: u.kind for u in p.units.values()}
        self.assertEqual(kinds["Point"], "type_def")
        self.assertEqual(kinds["LIMIT"], "global_var")
        self.assertEqual(kinds["clamp_abs"], "function")
        self.assertEqual(sum(k == "function" for k in kinds.values()), 6)

    def test_header_declarations_and_deps(self):
        p, _, _ = toy()
        u = p.units["src/mathutil.c::clamp_abs"]
        self.assertTrue(any("clamp_abs" in d for d in u.header_declarations))
        self.assertEqual(p.deps[u.unit_id], ["src/mathutil.c::abs_val", "src/mathutil.c::clamp"])
        self.assertIn("include/mathutil.h::Point", p.deps["src/mathutil.c::manhattan"])

    def test_strings_comments_do_not_create_edges(self):
        d = tempfile.mkdtemp()
        open(d + "/a.c", "w").write('int f(void){return 1;}\nint g(void){ /* f() */ const char*s="f(1)"; return 2;}\n')
        p = parse_c_project(d)
        self.assertEqual(p.deps["a.c::g"], [])
        shutil.rmtree(d)


class GraphTests(unittest.TestCase):
    def test_scc_and_leaves_first(self):
        p, dg, _ = toy()
        gid = dg.unit_to_group["src/mathutil.c::is_even"]
        self.assertEqual(gid, dg.unit_to_group["src/mathutil.c::is_odd"])
        self.assertTrue(dg.groups[gid].is_composite)
        depths = [g.topo_depth for g in dg.schedule]
        self.assertEqual(depths, sorted(depths))
        order = [g.group_id for g in dg.schedule]
        self.assertLess(order.index("src/mathutil.c::abs_val"), order.index("src/mathutil.c::clamp_abs"))

    def test_deterministic(self):
        a = [g.group_id for g in toy()[1].schedule]
        b = [g.group_id for g in toy()[1].schedule]
        self.assertEqual(a, b)


class RustItemTests(unittest.TestCase):
    SRC = 'pub fn a() -> i32 { let s = "}{"; 1 }\nimpl S { pub fn m(&self) { unimplemented!() } }\n#[cfg(test)]\nmod tests { #[test] fn t() {} }\n'

    def test_scan_and_stub(self):
        items = flatten(scan_items(self.SRC))
        names = [(i.kind, i.name, i.parent) for i in items if i.kind == "fn"]
        self.assertIn(("fn", "m", "S"), names)
        self.assertTrue(find_fn(self.SRC, "m").is_stub)
        self.assertFalse(find_fn(self.SRC, "a").is_stub)

    def test_replace_keeps_rest(self):
        out = replace_item(self.SRC, find_fn(self.SRC, "a"), "pub fn a() -> i32 { 2 }")
        self.assertIn("{ 2 }", out)
        self.assertIn("unimplemented!()", out)


class SkeletonTests(unittest.TestCase):
    def test_signature_only_dependencies(self):
        p, dg, sk = toy()
        sk.bind(p.units, {u: dg.direct_deps(u) for u in p.units})
        sigs = sk.get_dependency_signatures("src/mathutil.c::clamp_abs")
        self.assertIn("pub fn abs_val(x: i32) -> i32;", sigs)
        self.assertNotIn("unimplemented", sigs)
        self.assertNotIn("{", sigs)
        self.assertNotIn("manhattan", sigs)          # only DIRECT deps

    def test_interface_text_has_no_bodies(self):
        _, _, sk = toy()
        self.assertNotIn("unimplemented", sk.interface_text())


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.p, self.dg, self.sk = toy()
        self.cb = ContextBuilder(self.p, self.dg, self.sk, load_prompts(os.path.join(ROOT, "prompts"))["tier1_unit_translation"], "toy")

    def test_contains_c_and_signatures(self):
        pl = self.cb.build_unit_context("src/mathutil.c::clamp_abs", 5000, 256)
        self.assertIn("clamp(abs_val(x), 0, hi)", pl.suffix)
        self.assertIn("pub fn clamp(", pl.suffix)
        self.assertFalse(pl.budget_truncated)

    def test_prefix_identical_across_units(self):
        a = self.cb.build_unit_context("src/mathutil.c::abs_val", 5000, 256)
        b = self.cb.build_unit_context("src/mathutil.c::clamp_abs", 5000, 256)
        self.assertEqual((a.system_prefix, a.skeleton_prefix), (b.system_prefix, b.skeleton_prefix))

    def test_truncation_under_tight_cap(self):
        pl = self.cb.build_unit_context("src/mathutil.c::clamp_abs", 200, 256)
        self.assertTrue(pl.budget_truncated)
        self.assertGreater(pl.pruned_tokens, 0)
        self.assertIn("clamp(abs_val(x)", pl.suffix)          # C source is never dropped

    def test_group_context(self):
        gid = self.dg.unit_to_group["src/mathutil.c::is_even"]
        pl = self.cb.build_unit_context(gid, 5000, 256)
        self.assertIn("is_odd", pl.suffix)
        self.assertIn("is_even", pl.suffix)


if __name__ == "__main__":
    unittest.main()

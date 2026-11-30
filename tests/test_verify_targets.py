"""The doc map's `verify:` key and its declaration (R-38 step two, G-115, G-118): a JSON file the project names, read
the same on both Pythons, failing loudly on any field it cannot read, and matched to changed paths by the one matcher."""
import contextlib
import io
import json
import sys
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "closeout"))
import closeout  # noqa: E402


def setUpModule():
    patch = mock.patch.dict(os.environ, {"DOC_GUARDRAILS_STATE": tempfile.mkdtemp()})
    patch.start()
    unittest.addModuleCleanup(patch.stop)

GOOD = {"check": "python3 -m unittest discover -s tests", "targets": [
    {"name": "api", "paths": ["src/api/**", "engine/**"], "command": "python3 -m pytest tests/api -q", "tier": "quick"},
    {"name": "web", "paths": ["web/**"], "command": "npm run build | tee build.log && npx playwright test smoke",
     "tier": "quick", "needs": "node and a browser"},
    {"name": "backtest", "paths": ["research/**", "signals/*.py"], "command": "python3 -m research.backtest --sample",
     "tier": "full", "timeout_s": 1800}]}


def project(decl, lane_decl=None):
    root = Path(tempfile.mkdtemp())
    (root / "knowledge").mkdir()
    (root / "knowledge" / "00-ROADMAP.md").write_text("# roadmap\n- R-1 x\n", encoding="utf-8")
    text = "# p\n\n## Doc map\nroadmap: knowledge/00-ROADMAP.md\nverify: config/verify.json\n"
    if lane_decl is not None:
        text += "\n## Doc map: lane audit\nroadmap: knowledge/audit/ROADMAP.md\nid form: bullet tags `A-<n>`\nverify: config/verify-audit.json\n"
        (root / "knowledge" / "audit").mkdir(parents=True, exist_ok=True)
        (root / "knowledge" / "audit" / "ROADMAP.md").write_text("# audit\n- A-1 x\n", encoding="utf-8")
        (root / "config").mkdir(exist_ok=True)
        (root / "config" / "verify-audit.json").write_text(json.dumps(lane_decl), encoding="utf-8")
    (root / "CLAUDE.md").write_text(text, encoding="utf-8")
    if decl is not None:
        (root / "config").mkdir(exist_ok=True)
        (root / "config" / "verify.json").write_text(decl if isinstance(decl, str) else json.dumps(decl),
                                                     encoding="utf-8")
    return root


class Declaration(unittest.TestCase):
    def test_a_good_declaration_reads(self):
        decl, rel, problems = closeout.verify_declaration(project(GOOD))
        self.assertEqual((rel, problems), ("config/verify.json", []))
        self.assertEqual([t["name"] for t in decl["targets"]], ["api", "web", "backtest"])

    def test_no_key_means_nothing_declared(self):
        root = project(None)
        (root / "CLAUDE.md").write_text("# p\n\n## Doc map\nroadmap: knowledge/00-ROADMAP.md\n", encoding="utf-8")
        self.assertEqual(closeout.verify_declaration(root), (None, None, []))

    def test_an_unreadable_file_is_a_problem_and_nothing_is_returned(self):
        decl, rel, problems = closeout.verify_declaration(project("{not json"))
        self.assertIsNone(decl)
        self.assertIn("not a readable verify file", problems[0])

    def test_every_bad_field_is_named(self):
        bad = {"targets": [{"name": "Api", "paths": [], "command": "", "tier": "slow", "extra": 1},
                           {"name": "web", "paths": ["web/**"], "command": "x", "tier": "quick", "timeout_s": 0},
                           {"name": "web", "paths": ["web\\x"], "command": "x", "tier": "full", "needs": ""}],
               "extra": True}
        text = "\n".join(closeout.verify_problems(bad))
        for want in ("unknown key `extra`", "`name` is not lowercase", "`paths` is not a non-empty list",
                     "`command` is not a command", "`tier` is 'slow'", "`timeout_s` is not a whole number",
                     "the name `web` is given twice", "path pattern not readable", "`needs` is not a sentence"):
            self.assertIn(want, text)
        decl, _, problems = closeout.verify_declaration(project(bad))
        self.assertIsNone(decl)
        self.assertTrue(problems)

    def test_an_empty_declaration_is_a_problem(self):
        self.assertIn("neither `check` nor any target", closeout.verify_problems({"targets": []})[0])

    def test_a_lane_reads_its_own_declaration(self):
        lane = {"targets": [{"name": "audit", "paths": ["audit/**"], "command": "make audit", "tier": "full"}]}
        decl, rel, _ = closeout.verify_declaration(project(GOOD, lane), lane="audit")
        self.assertEqual((rel, decl["targets"][0]["name"]), ("config/verify-audit.json", "audit"))
        decl, rel, _ = closeout.verify_declaration(project(GOOD, lane), lane="other")
        self.assertEqual(rel, "config/verify.json")


class Matching(unittest.TestCase):
    def test_the_changed_paths_pick_their_targets(self):
        names = lambda changed, tier=None: [t["name"] for t in closeout.verify_targets_for(GOOD, changed, tier)]
        self.assertEqual(names(["src/api/v1/routes.py"]), ["api"])
        self.assertEqual(names(["web/app.ts", "engine/core.py"]), ["api", "web"])
        self.assertEqual(names(["signals/momentum.py"]), ["backtest"])
        self.assertEqual(names(["signals/deep/momentum.py"]), [], "a single * stays within one folder")
        self.assertEqual(names(["docs/readme.md"]), [])
        self.assertEqual(names(["research/a.py", "src/api/b.py"], "quick"), ["api"])

    def test_the_command_line_names_what_no_target_covers(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = closeout.main(["verify", str(project(GOOD)), "--changed", "src/api/a.py", "docs/x.md"])
        self.assertEqual(code, 0)
        self.assertIn("needed: api", out.getvalue())
        self.assertIn("covered by no target: docs/x.md", out.getvalue())

    def test_the_command_line_fails_on_a_bad_declaration(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(closeout.main(["verify", str(project({"targets": [{"name": "x"}]}))]), 1)

    def test_the_doc_map_knows_the_key(self):
        problems = closeout.load_doc_map(project(GOOD))["problems"]
        self.assertFalse([p for p in problems if "verify" in str(p)], problems)


class Run(unittest.TestCase):
    """Layer 3: the close-out runs the check and every target the changes need, both tiers, and lists skips."""

    def decl(self, root, api_exit=0):
        py = sys.executable
        d = {"check": f'"{py}" -c "print(1)"', "targets": [
            {"name": "api", "paths": ["src/**"], "command": f'"{py}" -c "import sys; print(\'api out\'); sys.exit({api_exit})"', "tier": "quick"},
            {"name": "slow", "paths": ["research/**"], "command": f'"{py}" -c "print(2)"', "tier": "full"},
            {"name": "web", "paths": ["web/**"], "command": "no-such-command-xyz", "tier": "quick", "needs": "a browser"}]}
        (root / "config" / "verify.json").write_text(json.dumps(d), encoding="utf-8")

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = closeout.main(["verify", *args])
        return code, out.getvalue()

    def test_both_tiers_run_and_pass(self):
        root = project(GOOD)
        self.decl(root)
        code, out = self.run_cli(str(root), "--run", "--changed", "src/a.py", "research/b.py", "notes.txt")
        self.assertEqual(code, 0, out)
        for want in ("PASS    check", "PASS    api", "PASS    slow", "covered by no target (1): notes.txt"):
            self.assertIn(want, out)

    def test_a_failure_shows_its_output_and_exits_1(self):
        root = project(GOOD)
        self.decl(root, api_exit=2)
        code, out = self.run_cli(str(root), "--run", "--changed", "src/a.py")
        self.assertEqual(code, 1)
        self.assertIn("FAIL    api (exit 2)", out)
        self.assertIn("api out", out)

    def test_a_skip_is_listed_and_never_passed(self):
        root = project(GOOD)
        self.decl(root)
        code, out = self.run_cli(str(root), "--run", "--changed", "web/a.ts", "--skip", "web=no browser here")
        self.assertEqual(code, 0, out)
        self.assertIn("SKIPPED web: no browser here (not run, not passed)", out)
        self.assertNotIn("PASS    web", out)

    def test_a_run_records_its_results(self):
        root = project(GOOD)
        self.decl(root, api_exit=2)
        self.run_cli(str(root), "--run", "--changed", "src/a.py")
        rec = closeout.verify_records(root)
        self.assertEqual((rec["api"][1], rec["check"][1]), (2, 0))

    def test_check_proves_needs_a_check_and_a_boolean(self):
        text = "\n".join(closeout.verify_problems({"targets": [
            {"name": "a", "paths": ["x/**"], "command": "x", "tier": "quick", "check_proves": "yes"},
            {"name": "b", "paths": ["y/**"], "command": "y", "tier": "quick", "check_proves": True}]}))
        self.assertIn("`check_proves` is not true or false", text)
        self.assertIn("`check_proves` is true but the declaration has no `check`", text)

    def test_check_tier_is_quick_or_full_and_needs_a_check(self):
        text = "\n".join(closeout.verify_problems({"check_tier": "slow", "targets": [
            {"name": "a", "paths": ["x/**"], "command": "x", "tier": "quick"}]}))
        self.assertIn("`check_tier` is 'slow'", text)
        self.assertIn("`check_tier` is given but there is no `check`", text)
        self.assertEqual(closeout.verify_problems({"check": "make test", "check_tier": "full"}), [])

    def test_a_skip_needs_a_reason(self):
        self.assertEqual(self.run_cli(str(project(GOOD)), "--run", "--skip", "web")[0], 1)

    def test_since_reads_the_changes_from_git(self):
        root = project(GOOD)
        self.decl(root)
        import subprocess
        g = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)
        g("init", "-q"); g("config", "user.email", "t@example.com"); g("config", "user.name", "t")
        g("add", "-A"); g("commit", "-q", "-m", "base")
        (root / "src").mkdir()
        (root / "src" / "new.py").write_text("x = 1\n")
        code, out = self.run_cli(str(root), "--run", "--since", "HEAD")
        self.assertEqual(code, 0, out)
        self.assertIn("PASS    api", out)
        self.assertNotIn("slow", out)

    def test_since_in_a_subfolder_keeps_one_path_base(self):
        import subprocess
        top = Path(tempfile.mkdtemp()).resolve()
        g = lambda *a: subprocess.run(["git", "-C", str(top), *a], check=True, capture_output=True)
        g("init", "-q"); g("config", "user.email", "t@example.com"); g("config", "user.name", "t")
        (top / "app" / "src").mkdir(parents=True)
        (top / "app" / "src" / "a.py").write_text("x = 1\n")
        g("add", "-A"); g("commit", "-q", "-m", "base")
        (top / "app" / "src" / "a.py").write_text("x = 2\n")
        (top / "app" / "src" / "n.py").write_text("y = 1\n")
        self.assertEqual(closeout.changed_since(top / "app", "HEAD"), ["src/a.py", "src/n.py"])

    def test_facts_reports_the_declaration(self):
        root = project(GOOD)
        v = closeout.facts(str(root))["verify"]
        self.assertEqual((v["declared"], v["problems"]), ("config/verify.json", []))
        self.assertEqual([t["name"] for t in v["targets"]], ["api", "web", "backtest"])


if __name__ == "__main__":
    unittest.main()

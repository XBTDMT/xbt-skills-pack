"""The commit gate's `check:` (R-38 step two, G-115 layer 2): run when a staged path is one the targets cover, never
on a docs-only commit, without git's hook variables, report-only unless the doc map says `guardrails: block`."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "closeout"))
import closeout  # noqa: E402

PY = sys.executable


def repo(check, guardrails="report", targets=True):
    root = Path(tempfile.mkdtemp()).resolve()
    git = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (root / "knowledge").mkdir()
    (root / "knowledge" / "00-ROADMAP.md").write_text("# roadmap\n- R-1 x\n", encoding="utf-8")
    (root / "CLAUDE.md").write_text(f"# p\n\n## Doc map\nroadmap: knowledge/00-ROADMAP.md\nverify: verify.json\n"
                                    f"guardrails: {guardrails}\n", encoding="utf-8")
    decl = {"check": check}
    if targets:
        decl["targets"] = [{"name": "api", "paths": ["src/**"], "command": "true", "tier": "quick"}]
    (root / "verify.json").write_text(json.dumps(decl), encoding="utf-8")
    (root / "src").mkdir()
    return root, git


def gate(root):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = closeout.main(["link-audit", str(root), "--staged"])
    return code, out.getvalue()


class CommitCheck(unittest.TestCase):
    def test_a_passing_check_is_reported(self):
        root, git = repo(f'"{PY}" -c "print(1)"')
        (root / "src" / "a.py").write_text("x = 1\n")
        git("add", "src/a.py")
        code, out = gate(root)
        self.assertEqual(code, 0)
        self.assertIn("verify: check passed", out)

    def test_a_failing_check_reports_and_the_commit_continues(self):
        root, git = repo(f'"{PY}" -c "import sys; print(\'2 failed\'); sys.exit(3)"')
        (root / "src" / "a.py").write_text("x = 1\n")
        git("add", "src/a.py")
        code, out = gate(root)
        self.assertEqual(code, 0)
        self.assertIn("check FAILED (exit 3)", out)
        self.assertIn("verify:   2 failed", out)
        self.assertIn("report only, commit continues", out)

    def test_block_refuses_a_failing_check(self):
        root, git = repo(f'"{PY}" -c "import sys; sys.exit(1)"', guardrails="block")
        (root / "src" / "a.py").write_text("x = 1\n")
        git("add", "src/a.py")
        code, out = gate(root)
        self.assertEqual(code, 1)
        self.assertIn("commit refused", out)

    def test_a_docs_only_commit_runs_nothing(self):
        root, git = repo(f'"{PY}" -c "import sys; sys.exit(1)"', guardrails="block")
        git("add", "CLAUDE.md")
        code, out = gate(root)
        self.assertEqual(code, 0)
        self.assertNotIn("verify:", out)

    def test_without_targets_any_code_path_runs_it(self):
        root, git = repo(f'"{PY}" -c "print(1)"', targets=False)
        (root / "tool.py").write_text("x = 1\n")
        git("add", "tool.py")
        self.assertIn("check passed", gate(root)[1])

    def test_git_hook_variables_never_reach_the_check(self):
        root, _ = repo(f'"{PY}" -c "import os, sys; sys.exit(1 if \'GIT_INDEX_FILE\' in os.environ else 0)"')
        old = os.environ.get("GIT_INDEX_FILE")
        os.environ["GIT_INDEX_FILE"] = str(root / ".git" / "index")
        try:
            lines, failed = closeout.commit_check(root, ["src/a.py"])
        finally:
            os.environ.pop("GIT_INDEX_FILE") if old is None else os.environ.__setitem__("GIT_INDEX_FILE", old)
        self.assertFalse(failed, lines)

    def test_every_git_variable_is_removed(self):
        root, _ = repo(f'"{PY}" -c "import os, sys; sys.exit(1 if any(k.startswith(\'GIT_\') for k in os.environ) else 0)"')
        with mock.patch.dict(os.environ, {"GIT_AUTHOR_DATE": "@0 +0000", "GIT_CONFIG_PARAMETERS": "'x.y=1'"}):
            lines, failed = closeout.commit_check(root, ["src/a.py"])
        self.assertFalse(failed, lines)

    def test_a_timed_out_check_leaves_nothing_running(self):
        root, _ = repo("true")
        marker = root / "still-running"
        cmd = f'"{PY}" -c "import time, pathlib; time.sleep(3); pathlib.Path(r\'{marker}\').write_text(\'x\')"; echo end'
        code, secs, tail = closeout.run_verify_command(root, cmd, 1)
        self.assertIsNone(code)
        import time as _t
        _t.sleep(3.5)
        self.assertFalse(marker.exists(), "the timed-out command's child kept running")

    def test_a_check_that_does_not_finish_is_a_failure(self):
        root, _ = repo(f'"{PY}" -c "import time; time.sleep(5)"')
        lines, failed = closeout.commit_check(root, ["src/a.py"], timeout=1)
        self.assertTrue(failed)
        self.assertIn("did not finish in 1 s", lines[0])

    def test_a_full_tier_check_never_runs_at_commit(self):
        root, git = repo(f'"{PY}" -c "import sys; sys.exit(1)"', guardrails="block")
        d = json.loads((root / "verify.json").read_text()); d["check_tier"] = "full"
        (root / "verify.json").write_text(json.dumps(d))
        (root / "src" / "a.py").write_text("x = 1\n")
        git("add", "src/a.py")
        code, out = gate(root)
        self.assertEqual(code, 0)
        self.assertNotIn("verify:", out)

    def test_guardrails_off_runs_nothing(self):
        root, git = repo(f'"{PY}" -c "import sys; sys.exit(1)"', guardrails="off")
        (root / "src" / "a.py").write_text("x = 1\n")
        git("add", "src/a.py")
        self.assertNotIn("verify:", gate(root)[1])


if __name__ == "__main__":
    unittest.main()

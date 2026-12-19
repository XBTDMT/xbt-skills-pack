"""The verify hold (R-38 step two; G-115, G-118): a turn that changed code a quick target covers is held once unless
the target's command ran after the last change or the final message says why it could not run."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "doc-guardrails"))
import verify_turn  # noqa: E402
closeout = verify_turn.closeout


def setUpModule():
    patch = mock.patch.dict(os.environ, {"DOC_GUARDRAILS_STATE": tempfile.mkdtemp()})
    patch.start()
    unittest.addModuleCleanup(patch.stop)

DECL = {"targets": [
    {"name": "api", "paths": ["src/api/**"], "command": "python3 -m pytest tests/api -q", "tier": "quick"},
    {"name": "web", "paths": ["web/**"], "command": "npm run build", "tier": "quick", "needs": "node"},
    {"name": "backtest", "paths": ["research/**"], "command": "python3 -m research.backtest", "tier": "full"}]}


def project(decl=DECL, guardrails=None, exempt=None):
    root = Path(tempfile.mkdtemp()).resolve()
    (root / "knowledge").mkdir()
    (root / "knowledge" / "00-ROADMAP.md").write_text("# roadmap\n- R-1 x\n", encoding="utf-8")
    text = "# p\n\n## Doc map\nroadmap: knowledge/00-ROADMAP.md\n"
    if decl is not None:
        text += "verify: verify.json\n"
        (root / "verify.json").write_text(decl if isinstance(decl, str) else json.dumps(decl), encoding="utf-8")
    if guardrails:
        text += f"guardrails: {guardrails}\n"
    if exempt:
        text += f"exempt: {exempt}\n"
    (root / "CLAUDE.md").write_text(text, encoding="utf-8")
    return root


def prompt(text="do it", t="2026-11-29T10:00:00Z"):
    return {"type": "user", "timestamp": t, "message": {"role": "user", "content": text}}


def use(name, inp, t):
    return {"type": "assistant", "timestamp": t, "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}


def say(text, t):
    return {"type": "assistant", "timestamp": t, "message": {"content": [{"type": "text", "text": text}]}}


def result(t):
    return {"type": "user", "timestamp": t, "message": {"content": [{"type": "tool_result", "content": "ok"}]}}


def failing(entry):
    """A tool call whose result comes back as an error (a shell call that exited non-zero)."""
    return dict(entry, _error=True)


def with_results(entries):
    """The entries with each tool call given an id and followed by its result, as a real transcript has them: ok, or
    an error where the test marked the call `failing`; a call marked `_cut` gets no result (it was cut off)."""
    out, n = [], 0
    for e in entries:
        e = dict(e)
        err, cut = e.pop("_error", False), e.pop("_cut", False)
        out.append(e)
        for part in (e.get("message") or {}).get("content") or [] if isinstance((e.get("message") or {}).get("content"), list) else []:
            if isinstance(part, dict) and part.get("type") == "tool_use":
                n += 1
                part.setdefault("id", f"toolu_{n}")
                if not cut:
                    out.append({"type": "user", "timestamp": e.get("timestamp"), "message": {"content": [
                        {"type": "tool_result", "tool_use_id": part["id"], "content": "Exit code 1" if err else "ok",
                         "is_error": bool(err)}]}})
    return out


def run(root, entries, active=False, sub=None):
    entries, sub = with_results(entries), (with_results(sub) if sub else sub)
    tr = root / "session.jsonl"
    tr.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    if sub:
        (root / "session" / "subagents").mkdir(parents=True)
        (root / "session" / "subagents" / "a.jsonl").write_text("\n".join(json.dumps(e) for e in sub) + "\n",
                                                                encoding="utf-8")
    out = verify_turn.check({"transcript_path": str(tr), "cwd": str(root), "stop_hook_active": active})
    return json.loads(out) if out else None


class Hold(unittest.TestCase):
    def test_a_change_without_its_command_is_held_and_names_the_command(self):
        root = project()
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                         say("done", "2026-11-29T10:02:00Z")])
        self.assertEqual(out["decision"], "block")
        self.assertIn("`api` covers src/api/a.py", out["reason"])
        self.assertIn("python3 -m pytest tests/api -q", out["reason"])
        self.assertNotIn("`web`", out["reason"])

    def test_the_command_after_the_last_change_proves_it(self):
        root = project()
        self.assertIsNone(run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                                     use("Bash", {"command": "cd x && python3  -m pytest tests/api -q > log 2>&1"}, "2026-11-29T10:02:00Z"),
                                     say("passed", "2026-11-29T10:03:00Z")]))

    def test_a_different_command_that_starts_the_same_way_does_not_prove_it(self):
        root = project()
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                         use("Bash", {"command": "python3 -m pytest tests/web -q"}, "2026-11-29T10:02:00Z"),
                         say("done", "2026-11-29T10:03:00Z")])
        self.assertEqual(out["decision"], "block")

    def test_quotes_and_spacing_do_not_matter(self):
        root = project()
        self.assertIsNone(run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                                     use("Bash", {"command": "python3 -m pytest 'tests/api'  -q && echo done"}, "2026-11-29T10:02:00Z"),
                                     say("done", "2026-11-29T10:03:00Z")]))

    def test_the_program_through_a_path_still_counts(self):
        self.assertTrue(verify_turn.ran("python3 -m pytest tests/api -q", "/usr/bin/python3 -m pytest tests/api -q > log 2>&1"))
        self.assertFalse(verify_turn.ran("python3 -m pytest tests/api -q", "mypython3 -m pytest tests/api -q"))
        self.assertFalse(verify_turn.ran("python3 -m pytest tests/api -q", "echo python3 -m pytest tests/api -q"))

    def test_an_argument_that_narrows_the_run_does_not_prove_it(self):
        root = project()
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                         use("Bash", {"command": "python3 -m pytest tests/api -q -k one_test"}, "2026-11-29T10:02:00Z"),
                         say("done", "2026-11-29T10:03:00Z")])
        self.assertEqual(out["decision"], "block")
        self.assertIn("verify " + str(root) + " --run --changed src/api/a.py", out["reason"])

    def test_a_recorded_run_after_the_change_proves_it(self):
        root = project()
        (root / "src" / "api").mkdir(parents=True)
        (root / "src" / "api" / "a.py").write_text("x = 1\n")
        turn = [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"), say("done", "2026-11-29T10:02:00Z")]
        closeout.verify_record(root, {"api": [time.time() - 3600, 0]})
        self.assertEqual(run(root, turn)["decision"], "block", "a run recorded before the change proves nothing")
        closeout.verify_record(root, {"api": [time.time() + 1, 0]})
        self.assertEqual(verify_turn.unproved(DECL, [("write", str(root / "src/api/a.py"), time.time())], root, (),
                                              closeout.verify_records(root)), [], "a run that passed proves it")

    def test_a_recorded_run_that_failed_or_timed_out_does_not_prove_it(self):
        root = project()
        (root / "src" / "api").mkdir(parents=True)
        (root / "src" / "api" / "a.py").write_text("x = 1\n")
        changed = [("write", str(root / "src/api/a.py"), time.time())]
        for code in (1, None, False, "0", 2):
            closeout.verify_record(root, {"api": [time.time() + 1, code]})
            self.assertEqual([tg["name"] for tg, _ in verify_turn.unproved(DECL, changed, root, (), closeout.verify_records(root))],
                             ["api"], f"exit {code!r} is not a pass")

    def test_check_proves_lets_the_check_prove_a_target(self):
        decl = {"check": "python3 -m unittest discover -s tests", "targets": [
            {"name": "api", "paths": ["src/api/**"], "command": "python3 -m pytest tests/api -q", "tier": "quick", "check_proves": True},
            {"name": "web", "paths": ["web/**"], "command": "npm run build", "tier": "quick"}]}
        root = project(decl)
        turn = lambda path: [prompt(), use("Edit", {"file_path": str(root / path)}, "2026-11-29T10:01:00Z"),
                             use("Bash", {"command": "python3 -m unittest discover -s tests 2>&1"}, "2026-11-29T10:02:00Z"),
                             say("done", "2026-11-29T10:03:00Z")]
        self.assertIsNone(run(root, turn("src/api/a.py")))
        self.assertEqual(run(root, turn("web/a.ts"))["decision"], "block")

    def test_a_file_a_shell_command_changed_counts(self):
        root = project()
        (root / "src" / "api").mkdir(parents=True)
        (root / "src" / "api" / "s.py").write_text("x = 1\n")
        out = run(root, [prompt(t="2020-01-01T00:00:00Z"),
                         use("Bash", {"command": "python3 - <<'EOF'\nPath('src/api/s.py').write_text('y')\nEOF"}, "2020-01-01T00:01:00Z"),
                         say("done", "2020-01-01T00:02:00Z")])
        self.assertIn("src/api/s.py", out["reason"])

    def test_named_files_keep_a_leading_dot_slash(self):
        self.assertEqual(verify_turn.named_files("sed -i '' s/x/y/ ./src/api/a.py."), ["./src/api/a.py"])

    def test_a_named_file_that_did_not_change_this_turn_is_not_its_change(self):
        root = project()
        (root / "src" / "api").mkdir(parents=True)
        (root / "src" / "api" / "s.py").write_text("x = 1\n")
        self.assertIsNone(run(root, [prompt(t="2099-01-01T00:00:00Z"),
                                     use("Bash", {"command": "cat src/api/s.py"}, "2099-01-01T00:01:00Z"),
                                     say("done", "2099-01-01T00:02:00Z")]))

    def test_a_sentence_saying_it_passed_proves_nothing(self):
        root = project()
        for claim in ("I changed the handler. The full suite covered api and passed.", "`api` passed.",
                      "The api tests ran green, all ok and verified."):
            root = project()
            out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                                  say(claim, "2026-11-29T10:02:00Z")])
            self.assertEqual(out["decision"], "block", claim)

    def test_the_name_and_a_proof_word_in_different_sentences_do_not(self):
        root = project()
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                         say("The api change is done. Run the app when you can.", "2026-11-29T10:02:00Z")])
        self.assertEqual(out["decision"], "block")

    def test_a_later_command_that_only_names_the_file_does_not_undo_the_proof(self):
        root = project()
        (root / "src" / "api").mkdir(parents=True)
        (root / "src" / "api" / "a.py").write_text("x = 1\n")
        os.utime(root / "src" / "api" / "a.py", (1764410460, 1764410460))   # 2025-11-29T10:01:00Z
        self.assertIsNone(run(root, [prompt(t="2025-11-29T10:00:00Z"),
                                     use("Edit", {"file_path": str(root / "src/api/a.py")}, "2025-11-29T10:01:00Z"),
                                     use("Bash", {"command": "python3 -m pytest tests/api -q"}, "2025-11-29T10:02:00Z"),
                                     use("Bash", {"command": "git add src/api/a.py && git diff --cached src/api/a.py"}, "2025-11-29T10:03:00Z"),
                                     say("done", "2025-11-29T10:04:00Z")]))

    def test_a_shell_deletion_is_a_change(self):
        root = project()
        out = run(root, [prompt(), use("Bash", {"command": "git rm -q src/api/old.py"}, "2026-11-29T10:01:00Z"),
                         say("done", "2026-11-29T10:02:00Z")])
        self.assertIn("src/api/old.py", out["reason"])

    def test_a_notification_is_not_a_new_turn_and_a_target_is_held_once_per_prompt(self):
        root = project()
        human = dict(prompt(), origin={"kind": "human"})
        note = {"type": "user", "timestamp": "2026-11-29T10:05:00Z", "origin": {"kind": "task-notification"},
                "message": {"role": "user", "content": "<task-notification>done</task-notification>"}}
        turn = [human, use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                say("done", "2026-11-29T10:02:00Z")]
        self.assertEqual(run(root, turn)["decision"], "block")
        self.assertIsNone(run(root, turn + [note, say("The build finished.", "2026-11-29T10:06:00Z")]),
                          "the same prompt's target is not held a second time")

    def test_a_pasted_prompt_with_a_human_origin_starts_a_turn(self):
        root = project()
        old = [dict(prompt("first"), origin={"kind": "human"}),
               use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z")]
        pasted = {"type": "user", "timestamp": "2026-11-29T10:10:00Z", "origin": {"kind": "human"},
                  "message": {"role": "user", "content": "<pasted_content id=x>log</pasted_content>"}}
        self.assertIsNone(run(root, old + [pasted, say("read it", "2026-11-29T10:11:00Z")]))

    def test_an_answer_in_any_text_after_the_change_counts(self):
        root = project()
        self.assertIsNone(run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                                     say("The api tests cannot run here: they need the staging database.", "2026-11-29T10:02:00Z"),
                                     say("Anything else?", "2026-11-29T10:03:00Z")]))

    def test_narration_between_tool_calls_is_not_an_answer(self):
        root = project()
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                         say("Now the api tests run next.", "2026-11-29T10:01:30Z"),
                         use("Bash", {"command": "ls"}, "2026-11-29T10:01:40Z"), result("2026-11-29T10:01:45Z"),
                         say("done", "2026-11-29T10:02:00Z")])
        self.assertEqual(out["decision"], "block")

    def test_ran_reads_shell_words(self):
        r = verify_turn.ran
        self.assertFalse(r("python3 -m pytest -q", "git commit -m 'x; python3 -m pytest -q'"))
        self.assertTrue(r("python3 -m pytest -q", "timeout 900 python3 -m pytest -q"))
        self.assertTrue(r("python3 -m pytest -q", "PYTHONPATH=. env FOO=1 python3 -m pytest -q 2>&1"))
        self.assertTrue(r('npm run build && npx playwright test "smoke"', "cd web && npm run build && npx playwright test smoke"))
        self.assertTrue(r("python3 -m pytest -q", "python3 - <<'EOF'\nprint('it\\'s')\nEOF\npython3 -m pytest -q"))
        self.assertFalse(r("python3 -m pytest -q", "python3 -m pytest -q -k one"))
        self.assertTrue(r("python3 -m pytest -q", 'for py in python3 /usr/bin/python3; do "$py" -m pytest -q 2>&1 || exit 1; done'))
        self.assertFalse(r("python3 -m pytest -q", "for py in node ruby; do $py -m pytest -q; done"))

    def test_a_change_after_the_run_needs_another_run(self):
        root = project()
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                         use("Bash", {"command": "python3 -m pytest tests/api -q"}, "2026-11-29T10:02:00Z"),
                         use("Write", {"file_path": str(root / "src/api/b.py")}, "2026-11-29T10:03:00Z"),
                         say("done", "2026-11-29T10:04:00Z")])
        self.assertIn("src/api/b.py", out["reason"])

    def test_a_stated_reason_excuses_the_target(self):
        root = project()
        self.assertIsNone(run(root, [prompt(), use("Edit", {"file_path": str(root / "web/app.ts")}, "2026-11-29T10:01:00Z"),
                                     say("The web target could not run here: node is not installed.", "2026-11-29T10:02:00Z")]))

    def test_naming_the_target_without_a_reason_is_not_an_excuse(self):
        root = project()
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "web/app.ts")}, "2026-11-29T10:01:00Z"),
                         say("The web change is done.", "2026-11-29T10:02:00Z")])
        self.assertIn("(it needs node)", out["reason"])

    def test_full_targets_and_uncovered_paths_never_hold(self):
        root = project()
        self.assertIsNone(run(root, [prompt(), use("Edit", {"file_path": str(root / "research/x.py")}, "2026-11-29T10:01:00Z"),
                                     use("Edit", {"file_path": str(root / "docs/x.md")}, "2026-11-29T10:01:30Z"),
                                     say("done", "2026-11-29T10:02:00Z")]))

    def test_only_this_turn_counts(self):
        root = project()
        self.assertIsNone(run(root, [prompt("first"), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                                     say("done", "2026-11-29T10:02:00Z"), prompt("thanks", "2026-11-29T10:05:00Z"),
                                     say("you're welcome", "2026-11-29T10:06:00Z")]))

    def test_a_tool_result_is_not_a_new_turn(self):
        root = project()
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                         result("2026-11-29T10:01:10Z"), say("done", "2026-11-29T10:02:00Z")])
        self.assertEqual(out["decision"], "block")

    def test_a_subagents_change_counts(self):
        root = project()
        out = run(root, [prompt(), say("done", "2026-11-29T10:05:00Z")],
                  sub=[use("Write", {"file_path": str(root / "src/api/sub.py")}, "2026-11-29T10:02:00Z")])
        self.assertIn("src/api/sub.py", out["reason"])

    def test_a_continuation_is_never_held(self):
        root = project()
        self.assertIsNone(run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z")],
                              active=True))

    def test_no_declaration_or_guardrails_off_is_silent(self):
        for root in (project(None), project(guardrails="off")):
            self.assertIsNone(run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z")]))

    def test_a_bad_declaration_says_so_and_holds_nothing(self):
        root = project("{bad")
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z")])
        self.assertNotIn("decision", out)
        self.assertIn("nothing is held", out["systemMessage"])

    def test_an_exempt_path_holds_nothing(self):
        root = project(exempt="README.md, src/api/generated/**")
        self.assertIsNone(run(root, [prompt(), use("Write", {"file_path": str(root / "src/api/generated/x.py")}, "2026-11-29T10:01:00Z")]))

    def test_a_file_outside_the_project_is_not_its_change(self):
        root, other = project(), Path(tempfile.mkdtemp()).resolve()
        self.assertIsNone(run(root, [prompt(), use("Edit", {"file_path": str(other / "src/api/a.py")}, "2026-11-29T10:01:00Z")]))



class ProofMeansPassed(unittest.TestCase):
    """Proof means it passed: a failed run, a hidden exit or a claim had cleared the hold."""

    def edit_then(self, *after):
        root = project()
        return run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                          *after, say("done", "2026-11-29T10:09:00Z")])

    def test_a_shell_run_that_exited_non_zero_does_not_prove_it(self):
        out = self.edit_then(failing(use("Bash", {"command": "python3 -m pytest tests/api -q"}, "2026-11-29T10:02:00Z")))
        self.assertEqual(out["decision"], "block")
        self.assertIn("not proof", out["reason"])

    def test_a_shell_run_with_no_result_does_not_prove_it(self):
        out = self.edit_then(dict(use("Bash", {"command": "python3 -m pytest tests/api -q"}, "2026-11-29T10:02:00Z"), _cut=True))
        self.assertEqual(out["decision"], "block")

    def test_a_passing_shell_run_proves_it(self):
        self.assertIsNone(self.edit_then(use("Bash", {"command": "python3 -m pytest tests/api -q"}, "2026-11-29T10:02:00Z")))

    def test_a_subagent_run_that_failed_does_not_prove_it(self):
        root = project()
        out = run(root, [prompt(), use("Edit", {"file_path": str(root / "src/api/a.py")}, "2026-11-29T10:01:00Z"),
                         say("done", "2026-11-29T10:09:00Z")],
                  sub=[failing(use("Bash", {"command": "python3 -m pytest tests/api -q"}, "2026-11-29T10:02:00Z"))])
        self.assertEqual(out["decision"], "block")

    def test_anything_that_can_hide_the_exit_does_not_count(self):
        r, want = verify_turn.ran, "python3 -m pytest tests/api -q"
        for cmd in ("python3 -m pytest tests/api -q || true",
                    "python3 -m pytest tests/api -q | tail -3",
                    "python3 -m pytest tests/api -q 2>&1 | tail -3",
                    "python3 -m pytest tests/api -q; echo done",
                    "python3 -m pytest tests/api -q; echo \"exit=$?\"",
                    "python3 -m pytest tests/api -q\necho done",
                    "python3 -m pytest tests/api -q &",
                    "python3 -m pytest tests/api -q || exit 0",
                    "python3 -m pytest tests/api -q && echo ok || true",
                    "true || python3 -m pytest tests/api -q",
                    "! python3 -m pytest tests/api -q",
                    "if python3 -m pytest tests/api -q; then echo ok; fi",
                    "if true; then python3 -m pytest tests/api -q; fi",
                    "for py in python3 /usr/bin/python3; do $py -m pytest tests/api -q; done",
                    "for py in python3 /usr/bin/python3; do $py -m pytest tests/api -q | tail -1 || exit 1; done"):
            self.assertFalse(r(want, cmd), cmd)

    def test_forms_that_keep_the_exit_count(self):
        r, want = verify_turn.ran, "python3 -m pytest tests/api -q"
        for cmd in ("python3 -m pytest tests/api -q",
                    "cd web && python3 -m pytest tests/api -q",
                    "python3 -m pytest tests/api -q > log 2>&1",
                    "python3 -m pytest tests/api -q 2> err.txt",
                    "python3 -m pytest tests/api -q && echo ok",
                    "python3 -m pytest tests/api -q || exit 1",
                    "echo start; python3 -m pytest tests/api -q",
                    "timeout 600 python3 -m pytest tests/api -q",
                    "for py in python3 /usr/bin/python3; do $py -m pytest tests/api -q || exit 1; done"):
            self.assertTrue(r(want, cmd), cmd)

    def test_only_a_reason_it_cannot_run_answers_the_hold(self):
        a = verify_turn.answered
        self.assertTrue(a("web", ["The web target cannot run here: node is not installed."]))
        self.assertTrue(a("web", ["web needs a browser this Mac does not have."]))
        for claim in ("web passed.", "web ran green.", "web is ok.", "web verified.", "web was covered by the suite.",
                      "web failed once, then passed."):
            self.assertFalse(a("web", [claim]), claim)


if __name__ == "__main__":
    unittest.main()

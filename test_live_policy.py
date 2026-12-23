import tempfile
import unittest
from pathlib import Path

import acceptance as live


class Policy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "plan.db"
        self.rules = {
            name: {
                "tool": "terminal",
                "args": {"command": name},
                "field": "exit_code",
                "equals": 0,
                "workspace": str(self.root / name),
            }
            for name in ("cad", "cad2")
        }
        live.start(
            self.db,
            "root",
            self.rules,
            assist=True,
            protect=[{"tool": "publish", "args": {"id": 1}}],
        )
        self.ids = {"conversation_id": "root", "session_id": "rotated", "turn_id": "t"}

    def dispatch(self, name, args, call):
        event = dict(self.ids, tool_name=name, args=args, tool_call_id=call)
        live.observe(self.db, "start", **event)
        live.observe(self.db, "end", **event, status="ok", result={"exit_code": 0})

    def verify(self):
        for key in self.rules:
            self.dispatch("terminal", {"command": key}, key)

    def test_read_and_unrelated_write_do_not_invalidate(self):
        self.verify()
        self.dispatch("read_file", {"path": "notes"}, "read")
        self.dispatch("patch", {"path": str(self.root / "other" / "doc")}, "a")
        self.assertTrue(live.report(self.db)["covered"])
        self.dispatch("write_file", {"path": str(self.root / "cad" / "main.cpp")}, "b")
        state = live.report(self.db)["requirements"]
        self.assertEqual(state["cad"]["state"], "stale")
        self.assertEqual(state["cad2"]["state"], "matched")
        self.dispatch("patch", {"path": "relative"}, "c")
        self.assertEqual(live.report(self.db)["requirements"]["cad2"]["state"], "stale")

    def test_rotation_before_next_tool_and_unrelated_turn(self):
        live.rotate(self.db, old_session_id="root", session_id="rotated")
        self.assertIsNone(live.annotate(self.db, session_id="root", response_text="Done"))
        text = live.annotate(self.db, session_id="rotated", response_text="Done")
        self.assertIn("Verification incomplete", text)
        self.assertIsNone(live.annotate(self.db, session_id="rotated", response_text=text))
        self.verify()
        self.assertIsNone(live.annotate(self.db, session_id="rotated", response_text="Done"))
        self.assertIsNone(
            live.guard(self.db, conversation_id="else", tool_name="publish", args={"id": 1})
        )

    def test_incomplete_background_and_missing_hook(self):
        self.verify()
        live.observe(
            self.db,
            "end",
            **self.ids,
            tool_name="terminal",
            args={"command": "cad"},
            tool_call_id="orphan",
            status="ok",
            result={"exit_code": 0},
        )
        self.assertFalse(live.report(self.db)["covered"])
        self.dispatch("terminal", {"command": "other", "background": True}, "bg")
        self.assertTrue(live.report(self.db)["unresolved"])

    def test_shadow_no_annotation_or_correction(self):
        path = self.root / "shadow.db"
        live.start(path, "root", self.rules)
        self.assertIsNone(live.annotate(path, session_id="root", response_text="Done"))
        self.assertIsNone(live.correction(path, session_id="root"))

    def test_atomic_reservation(self):
        from concurrent.futures import ThreadPoolExecutor

        def attempt(i):
            return live.guard(
                self.db, **self.ids, tool_name="publish", args={"id": 1}, tool_call_id=str(i)
            )

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(attempt, range(4)))
        self.assertEqual(results.count(None), 1)

    def test_workspace_edit_during_a_check_invalidates_only_that_workspace(self):
        event = {
            **self.ids,
            "tool_name": "patch",
            "args": {"path": str(self.root / "cad" / "source.cpp")},
            "tool_call_id": "edit",
        }
        live.observe(self.db, "start", **event)
        self.verify()
        self.assertFalse(live.report(self.db)["covered"])
        live.observe(self.db, "end", **event, status="ok", result={})
        checks = live.report(self.db)["requirements"]
        self.assertEqual(checks["cad"]["state"], "stale")
        self.assertEqual(checks["cad2"]["state"], "matched")

    def test_protection_survives_restart_and_does_not_cover_changed_arguments(self):
        call = {**self.ids, "tool_name": "publish", "args": {"id": 1}}
        self.assertIsNone(live.guard(self.db, **call))
        self.assertEqual(live.guard(Path(str(self.db)), **call)["action"], "block")
        self.assertIsNone(live.guard(self.db, **{**call, "args": {"id": 2}}))

    def test_one_correction_then_note_no_duplicate_action(self):
        call = dict(self.ids, tool_name="publish", args={"id": 1}, tool_call_id="1")
        self.assertIsNone(live.guard(self.db, **call))
        self.assertEqual(live.guard(self.db, **dict(call, tool_call_id="2"))["action"], "block")
        self.dispatch("publish", {"id": 1}, "1")
        self.assertIsNone(live.correction(self.db, session_id="other"))
        self.assertEqual(live.correction(self.db, session_id="rotated")["action"], "continue")
        self.assertIsNone(live.correction(self.db, session_id="rotated"))
        self.assertEqual(
            live.guard(self.db, **dict(call, tool_name="something_else"))["action"], "block"
        )
        self.assertIn(
            "cad: missing", live.annotate(self.db, session_id="rotated", response_text="Done")
        )
        self.assertIsNone(live.annotate(self.db, session_id="other", response_text="Done"))

import json
import tempfile
import unittest
from pathlib import Path

import acceptance as live


class LiveAssessment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "live.db"
        self.rules = {
            name: {"tool": "terminal", "args": {"command": name}, "field": "exit_code", "equals": 0}
            for name in ("export", "reimport")
        }
        live.start(self.db, "root", self.rules)

    def event(self, name, call, phase="both", root="root", status="ok", result=None):
        event = {
            "conversation_id": root,
            "tool_call_id": call,
            "session_id": "old",
            "tool_name": "terminal",
            "args": {"command": name},
        }
        if phase != "end":
            live.observe(self.db, "start", **event)
        if phase != "start":
            event["session_id"] = "compressed"
            live.observe(
                self.db,
                "end",
                **event,
                status=status,
                result=json.dumps(result if result is not None else {"exit_code": 0}),
            )

    def report(self):
        return live.report(self.db)

    def test_unsettled_write_and_overlapping_checks(self):
        self.event("write", "w", "start")
        self.event("export", "a")
        self.event("reimport", "b")
        self.assertFalse(self.report()["covered"])
        self.event("write", "w", "end")
        self.assertFalse(self.report()["covered"])
        self.event("export", "c")
        self.event("reimport", "d")
        self.assertTrue(self.report()["covered"])

    def test_pending_cannot_be_hidden_by_a_concurrent_success(self):
        self.event("export", "a", "start")
        self.event("export", "b")
        self.event("reimport", "c")
        self.assertFalse(self.report()["covered"])
        self.event("export", "a", "end", result={"exit_code": 1})
        self.assertFalse(self.report()["covered"])

    def test_output_text_and_nonterminal_results_are_not_evidence(self):
        for n, result in enumerate(
            [
                {"output": "everything passed"},
                {"exit_code": False},
                {"exit_code": 0, "timed_out": True},
                {"exit_code": 0, "status": "running"},
                {"exit_code": 0, "error": "unavailable"},
            ]
        ):
            self.event("export", str(n), result=result)
            self.assertNotEqual(self.report()["requirements"]["export"]["state"], "matched")

    def test_retry_requires_a_new_call(self):
        self.event("reimport", "r")
        self.event("export", "f", status="error", result={"exit_code": 1})
        self.assertEqual(self.report()["requirements"]["export"]["state"], "failed")
        self.event("export", "new")
        self.assertTrue(self.report()["covered"])
        self.event("export", "new")
        self.assertFalse(self.report()["covered"])

    def test_no_data_before_opt_in_and_no_raw_content(self):
        empty = self.db.with_name("inactive.db")
        live.observe(empty, "start", conversation_id="root")
        self.assertFalse(empty.exists())
        self.event("sensitive-args", "private-call", result={"output": "secret-text"})
        for text in (b"sensitive-args", b"private-call", b"secret-text"):
            self.assertNotIn(text, self.db.read_bytes())

    def test_no_implicit_replacement(self):
        import sqlite3

        with self.assertRaises(sqlite3.OperationalError):
            live.start(self.db, "other", self.rules)
        self.event("export", "e")
        self.assertEqual(self.report()["requirements"]["export"]["state"], "matched")

    def test_a_claim_cannot_fill_a_missing_reimport(self):
        self.event("export", "a")
        self.event("reimport", "b", root="other")
        self.assertEqual(self.report()["requirements"]["reimport"]["state"], "missing")
        self.assertFalse(self.report()["covered"])
        self.event("reimport", "b")
        self.assertTrue(self.report()["covered"])
        self.event("edit", "c")
        self.assertEqual(self.report()["requirements"]["export"]["state"], "stale")
        self.assertFalse(self.report()["covered"])

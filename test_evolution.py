import json
import tempfile
import unittest
from pathlib import Path

import evolution as ev


class Comparison(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path(__file__).with_name("example.json").read_text())
        self.base, self.general, self.domain, self.final = self.data["runs"]

    def report(self):
        return ev.compare(self.data)

    def test_complementary(self):
        self.data["runs"].reverse()
        result = self.report()
        self.assertEqual(result["decision"], "review")
        self.assertEqual(result["arms"]["general"]["wins"], ["units"])
        self.assertEqual(result["held_out_wins"], ["held"])

    def test_net_gain_hides_regression(self):
        self.final["results"] = [list("FPP")] * 2
        self.assertEqual(self.report()["decision"], "block")
        self.assertEqual(self.report()["arms"]["composed"]["losses"], ["format"])

    def test_dropped_gain(self):
        self.final["results"] = [list("PFP")] * 2
        self.assertEqual(self.report()["dropped"], ["units"])
        self.assertEqual(self.report()["decision"], "block")

    def test_no_holdout_gain(self):
        self.domain["results"] = self.final["results"] = [list("PPF")] * 2
        self.assertEqual(self.report()["decision"], "hold")

    def test_flaky(self):
        self.domain["results"] = [list("FFF")] * 2
        self.final["results"][0][2] = "F"
        self.assertEqual(self.report()["decision"], "hold")
        self.base["results"][0][2] = "P"
        self.assertEqual(self.report()["decision"], "block")

    def test_incomplete(self):
        for field, bad in [
            ("exit_code", 7),
            ("exit_code", False),
            ("timed_out", True),
            ("suite", "other"),
            ("environment", "other"),
            ("role", "base"),
            ("revision", "base-v1"),
            ("results", [["P"]]),
            ("results", [list("PPX")] * 2),
            ("results", [list("PPP")]),
        ]:
            with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                ev.compare(
                    dict(
                        self.data, runs=self.data["runs"][:-1] + [dict(self.final, **{field: bad})]
                    )
                )
        for field, bad in [
            ("cases", ["a", "a", "held"]),
            ("holdout", []),
            ("holdout", ["absent"]),
            ("runs", [self.base]),
        ]:
            with self.assertRaises(ValueError):
                ev.compare(dict(self.data, **{field: bad}))

    def test_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "local.db"
            ev.record(path, self.report())
            ev.record(path, self.report())
            self.final["results"] = [list("FPP")] * 2
            ev.record(path, self.report())
            self.assertEqual(ev.history(path, "extract")[0]["counts"], {"review": 1, "block": 1})
            self.assertEqual(ev.history(path, "other"), [])

    def test_exact_grading(self):
        expected = {"format": "csv", "units": "mm", "held": "red"}
        for run in self.data["runs"]:
            run["results"] = [
                {
                    key: expected[key] if mark == "P" else "wrong"
                    for key, mark in zip(expected, trial)
                }
                for trial in run["results"]
            ]
        report = ev.grade(self.data, expected)
        self.assertEqual(report["decision"], "review")
        self.assertNotIn('"csv"', json.dumps(report))
        self.assertEqual(ev.grade(self.data, dict(expected, units="wrong"))["decision"], "block")
        del self.final["results"][0]["held"]
        with self.assertRaises(ValueError):
            ev.grade(self.data, expected)

    def test_registered_tool(self):
        import importlib.util
        import sys
        from unittest.mock import Mock, patch

        spec = importlib.util.spec_from_file_location(
            "sample_plugin", Path(__file__).with_name("__init__.py")
        )
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {spec.name: module}):
            spec.loader.exec_module(module)
            ctx = Mock()
            module.register(ctx)
            tool = ctx.register_tool.call_args.kwargs
            self.assertEqual(tool["name"], "evolution_compare")
            handle = tool["handler"]
            self.assertEqual(
                json.loads(handle({"experiment": json.dumps(self.data)})), self.report()
            )
            self.assertEqual(json.loads(handle({}))["decision"], "invalid")

    def test_duplicate_json(self):
        with self.assertRaises(ValueError):
            ev.parse('{"skill":"a","skill":"b"}')

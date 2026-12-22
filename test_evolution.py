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

    def test_requirement_coverage(self):
        evidence = ev.load(Path(__file__).with_name("evidence.json"))
        checked = ev.compare(self.data, evidence)
        self.assertEqual(checked["decision"], "review")
        self.assertEqual(checked["observations_checked"], 24)
        del evidence["observations"]["obs-3-2-held"]
        with self.assertRaisesRegex(ValueError, "composed-v1.*2.*held"):
            ev.compare(self.data, evidence)

    def test_ineligible_observations(self):
        evidence = ev.load(Path(__file__).with_name("evidence.json"))
        observations = evidence["observations"]
        for record in [
            ["base-v1", 1, "units", "P"],  # contradicts a reported failure
            ["base-v1", True, "units", "F"],
            ["base-v1", 1, "units", "pending"],
            ["other", 1, "units", "F"],
            ["base-v1", 2, "units", "F"],  # duplicates another repeat
            ["base-v1", 1, "held", "F"],
            [],
        ]:
            with self.subTest(record=record), self.assertRaises(ValueError):
                ev.compare(
                    self.data,
                    dict(evidence, observations={**observations, "obs-0-1-units": record}),
                )
        with self.assertRaisesRegex(ValueError, "Unexpected evidence"):
            ev.compare(
                self.data,
                dict(evidence, observations={**observations, "extra": ["x", 1, "units", "P"]}),
            )
        for field, bad in [("suite", "old"), ("holdout", ["units"]), ("cases", ["held"])]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                ev.compare(self.data, {**evidence, field: bad})

    def test_evidence_history_is_separate(self):
        evidence = ev.load(Path(__file__).with_name("evidence.json"))
        first = ev.compare(self.data, evidence)
        records = evidence["observations"]
        records["private-id"] = records.pop("obs-0-1-units")
        second = ev.compare(self.data, evidence)
        self.assertNotEqual(first["evidence_id"], second["evidence_id"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "local.db"
            for report in (first, second, second, self.report()):
                ev.record(path, report)
            groups = ev.history(path, "extract")
            self.assertEqual(sorted(g["counts"]["review"] for g in groups), [1, 2])
            self.assertNotIn("private-id", json.dumps(groups))

    def test_corrected_evidence_does_not_override_regression(self):
        evidence = ev.load(Path(__file__).with_name("evidence.json"))
        self.final["results"][0][0] = "F"
        with self.assertRaisesRegex(ValueError, "Conflicting evidence"):
            ev.compare(self.data, evidence)
        evidence["observations"]["obs-3-1-format"][3] = "F"
        self.assertEqual(ev.compare(self.data, evidence)["decision"], "block")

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
            args = {"experiment": json.dumps(self.data), "evidence": "null"}
            self.assertEqual(json.loads(handle(args))["decision"], "invalid")
            args["evidence"] = Path(__file__).with_name("evidence.json").read_text()
            self.assertEqual(json.loads(handle(args))["observations_checked"], 24)

    def test_duplicate_json(self):
        with self.assertRaises(ValueError):
            ev.parse('{"skill":"a","skill":"b"}')

"""Paired skill experiments. No agent calls, adoption or installed-skill access."""

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

ROLES = ("base", "general", "domain", "composed")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Duplicate JSON field")
    return obj


def parse(text):
    require(isinstance(text, str) and len(text) <= 500_000, "Expected JSON text <=500k characters")
    return json.loads(text, object_pairs_hook=unique)


def label(value):
    require(
        isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value),
        "Use simple nonempty IDs of at most 128 characters",
    )
    return value


def identifiers(values):
    require(isinstance(values, list) and 1 <= len(values) <= 512, "Expected 1-512 IDs")
    ids = {label(value) for value in values}
    require(len(ids) == len(values), "Duplicate case ID")
    return ids


def check_evidence(data, evidence):
    """Reconcile an external grader's observations with a validated matrix."""
    fields = {"skill", "suite", "environment", "cases", "holdout"}
    require(
        isinstance(evidence, dict) and set(evidence) == fields | {"observations"},
        "Expected skill, suite, environment, cases, holdout, observations in evidence",
    )
    for key in fields - {"holdout"}:
        require(evidence[key] == data[key], f"Evidence mismatch: {key}")
    require(identifiers(evidence["holdout"]) == set(data["holdout"]), "Evidence mismatch: holdout")
    observations = evidence["observations"]
    require(isinstance(observations, dict), "Expected observations keyed by ID")
    grades = {}
    for observation, record in observations.items():
        label(observation)
        require(
            isinstance(record, list) and len(record) == 4, f"Invalid observation: {observation}"
        )
        revision, repeat, case, mark = record
        require(type(repeat) is int and repeat > 0, f"Invalid repeat: {observation}")
        key = (label(revision), repeat, label(case))
        require(mark in ("P", "F"), f"Unsettled grade: {observation}")
        require(key not in grades, f"Duplicate coverage: {observation}")
        grades[key] = mark
    for run in data["runs"]:
        for repeat, row in enumerate(run["results"], 1):
            for case, mark in zip(data["cases"], row):
                key = (run["revision"], repeat, case)
                where = f"{key[0]} repeat {repeat} case {case}"
                require(key in grades, f"Missing evidence: {where}")
                require(grades.pop(key) == mark, f"Conflicting evidence: {where}")
    if grades:
        raise ValueError(f"Unexpected evidence: {next(iter(grades))}")
    return len(observations)


_UNSET = object()


def compare(data, evidence=_UNSET):
    fields = ("skill", "suite", "environment", "strategy")
    require(
        isinstance(data, dict) and set(data) == {*fields, "cases", "holdout", "runs"},
        "Expected skill, suite, environment, strategy, cases, holdout, runs",
    )
    result = {key: label(data[key]) for key in fields}
    cases = data["cases"]
    ids = identifiers(cases)
    held = identifiers(data["holdout"])
    require(held < ids, "Need distinct discovery and holdout cases")
    runs = data["runs"]
    require(isinstance(runs, list) and len(runs) == len(ROLES), "Expected four arms")
    revisions, rows = {}, {}
    for run in runs:
        require(
            isinstance(run, dict)
            and set(run)
            == {"role", "revision", "suite", "environment", "exit_code", "timed_out", "results"},
            "Incomplete or unexpected run fields",
        )
        role = label(run["role"])
        require(
            role in ROLES and role not in rows, "Expected base, general, domain, composed once each"
        )
        require(
            run["suite"] == data["suite"] and run["environment"] == data["environment"],
            f"{role}: mismatched suite or environment",
        )
        require(
            type(run["exit_code"]) is int and run["exit_code"] == 0 and run["timed_out"] is False,
            f"{role}: failed or timed-out probe; discard this comparison",
        )
        revision = label(run["revision"])
        require(revision not in revisions.values(), "Revisions must be distinct")
        revisions[role] = revision
        trials = run["results"]
        require(isinstance(trials, list) and 2 <= len(trials) <= 64, "Expected 2-64 repeats")
        for trial in trials:
            require(
                isinstance(trial, list)
                and len(trial) == len(cases)
                and all(mark in ("P", "F") for mark in trial),
                f"{role}: invalid result row",
            )
        rows[role] = trials
    require(len({len(v) for v in rows.values()}) == 1, "Unequal repeat counts")

    if evidence is not _UNSET:
        result["observations_checked"] = check_evidence(data, evidence)

    arms = {}
    stable_gains = {}
    for role in ROLES[1:]:
        wins, losses, unstable = set(), set(), set()
        for i, case in enumerate(cases):
            pairs = {(a[i], b[i]) for a, b in zip(rows["base"], rows[role])}
            if ("P", "F") in pairs:
                losses.add(case)
            if pairs == {("F", "P")}:
                wins.add(case)
            if len(pairs) > 1:
                unstable.add(case)
        stable_gains[role] = wins
        arms[role] = {"wins": sorted(wins), "losses": sorted(losses), "unstable": sorted(unstable)}

    combined = stable_gains["composed"]
    dropped = (stable_gains["general"] | stable_gains["domain"]) - combined
    decision = "hold"
    if arms["composed"]["losses"] or dropped:
        decision = "block"
    elif combined & held and not any(a["unstable"] for a in arms.values()):
        decision = "review"
    canonical = dict(data, runs=sorted(runs, key=lambda r: r["role"]), holdout=sorted(held))
    if evidence is not _UNSET:
        canonical["evidence"] = dict(evidence, holdout=sorted(held))
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    return dict(
        result,
        evidence_id=digest,
        revisions=revisions,
        repeats=len(rows["base"]),
        arms=arms,
        dropped=sorted(dropped),
        held_out_wins=sorted(combined & held),
        decision=decision,
    )


def grade(data, expected):
    """Grade exact text offline; never pass the answer key to an agent."""
    require(isinstance(data, dict) and isinstance(data.get("runs"), list), "Missing runs")
    cases = data.get("cases")
    ids = identifiers(cases)
    require(
        isinstance(expected, dict)
        and set(expected) == ids
        and all(isinstance(v, str) for v in expected.values()),
        "Expected one reference string per ID",
    )
    runs = []
    for run in data["runs"]:
        require(isinstance(run, dict) and isinstance(run.get("results"), list), "Missing results")
        trials = []
        for trial in run["results"]:
            require(
                isinstance(trial, dict)
                and set(trial) == ids
                and all(isinstance(v, str) for v in trial.values()),
                "Expected one output string per ID",
            )
            trials.append(["P" if trial[k] == expected[k] else "F" for k in cases])
        runs.append(dict(run, results=trials))
    report = compare(dict(data, runs=runs))
    fingerprint = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()
    report["reference_id"] = fingerprint
    report["evidence_id"] = hashlib.sha256(
        (report["evidence_id"] + fingerprint).encode()
    ).hexdigest()
    return report


def load(path):
    with path.open(encoding="utf-8") as source:
        return parse(source.read(500_001))


def record(path, report):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS comparisons "
            "(id TEXT PRIMARY KEY, skill TEXT NOT NULL, report TEXT NOT NULL)"
        )
        db.execute(
            "INSERT OR IGNORE INTO comparisons VALUES (?, ?, ?)",
            (report["evidence_id"], report["skill"], json.dumps(report)),
        )


def history(path, skill):
    groups = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for (payload,) in db.execute("SELECT report FROM comparisons WHERE skill=?", (skill,)):
            report = json.loads(payload)
            keys = ("strategy", "environment", "suite", "repeats")
            if "observations_checked" in report:
                keys += ("observations_checked",)
            if "reference_id" in report:
                keys += ("reference_id",)
            group = tuple(report[k] for k in keys)
            item = groups.setdefault(group, dict(zip(keys, group), counts={}, evidence=[]))
            counts = item["counts"]
            verdict = report["decision"]
            counts[verdict] = counts.get(verdict, 0) + 1
            item["evidence"].append(report)
    return list(groups.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--compare", type=Path)
    mode.add_argument("--history", metavar="SKILL")
    parser.add_argument("--db", type=Path, help="Optional local report database")
    grading = parser.add_mutually_exclusive_group()
    grading.add_argument("--expected", type=Path, help="Exact answer map for raw output matrices")
    grading.add_argument(
        "--evidence", type=Path, help="External observations for pregraded results"
    )
    args = parser.parse_args()
    try:
        if args.history is not None:
            require(
                args.db and not args.expected and not args.evidence, "--history requires --db only"
            )
            output = history(args.db, label(args.history))
        else:
            data = load(args.compare)
            if args.expected:
                output = grade(data, load(args.expected))
            else:
                output = compare(data, load(args.evidence) if args.evidence else _UNSET)
            if args.db:
                record(args.db, output)
        print(json.dumps(output, indent=2))
        return int(args.compare is not None and output["decision"] != "review")
    except (OSError, ValueError, sqlite3.Error, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())

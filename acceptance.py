"""Opt-in, local shadow assessment. Never executes checks or changes a turn."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

if __package__:
    from .evolution import label, parse, require
else:
    from evolution import label, parse, require


def location():
    from hermes_constants import get_hermes_home

    return get_hermes_home() / "evolution-live-v1.db"


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def start(path, conversation, rules):
    label(conversation)
    require(isinstance(rules, dict) and 1 <= len(rules) <= 64, "Expected 1-64 requirements")
    checks = {}
    for name, rule in rules.items():
        label(name)
        require(
            isinstance(rule, dict) and set(rule) == {"tool", "args", "field", "equals"},
            "Invalid rule",
        )
        require(isinstance(rule["args"], dict), "Expected exact tool arguments")
        expected = rule["equals"]
        require(type(expected) in (bool, int, str), "Expected boolean, integer or string")
        if rule["tool"] == "terminal":
            require(
                rule["field"] == "exit_code"
                and type(expected) is int
                and expected == 0
                and not rule["args"].get("background"),
                "Terminal checks require foreground exit_code 0",
            )
        key = fingerprint([label(rule["tool"]), rule["args"]])
        require(key not in checks, "Each requirement needs a distinct check")
        checks[key] = [name, label(rule["field"]), fingerprint(expected)]
    # Never replace a live checklist, even across concurrent CLI invocations.
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE plan (scope TEXT, checks TEXT)")
        db.execute("INSERT INTO plan VALUES (?,?)", (fingerprint(conversation), json.dumps(checks)))
        db.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, call TEXT UNIQUE, check_id TEXT, state TEXT)"
        )


def connect(path, mode):
    return sqlite3.connect(path.absolute().as_uri() + "?mode=" + mode, uri=True, timeout=1)


def verdict(result, status, field, expected):
    try:
        data = parse(result) if isinstance(result, str) else result
        if (
            not isinstance(data, dict)
            or field not in data
            or data.get("error")
            or data.get("timed_out")
        ):
            return "unknown"
        if (
            data.get("status", "ok") not in ("ok", "completed", "success")
            or data.get("cancelled")
            or data.get("background")
        ):
            return "unknown"
        value = data[field]
        if type(value) not in (bool, int, str):
            return "unknown"
        if status not in ("ok", "error"):
            return "unknown"
        if fingerprint(value) != expected:
            return "failed"
        return "matched" if status == "ok" else "unknown"
    except (ValueError, RecursionError):
        return "unknown"


def observe(
    path,
    phase,
    *,
    conversation_id="",
    tool_call_id="",
    tool_name="",
    args=None,
    status=None,
    result=None,
    **ignored,
):
    if not conversation_id or not path.is_file():
        return
    with closing(connect(path, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        scope, raw = db.execute("SELECT scope, checks FROM plan").fetchone()
        if scope != fingerprint(conversation_id):
            return
        checks = json.loads(raw)
        try:
            key = fingerprint([tool_name, args])
        except (TypeError, ValueError, RecursionError):
            key = "unrecognized"
        call = fingerprint(tool_call_id) if tool_call_id else None
        # Unrecognized operations are potential edits. Both boundaries invalidate:
        # a check running concurrently with a mutation cannot establish freshness.
        if phase == "start":
            if key not in checks or not call:
                db.execute("INSERT INTO events(state) VALUES ('barrier')")
            db.execute(
                "INSERT INTO events(call,check_id,state) VALUES (?,?,'pending') "
                "ON CONFLICT(call) DO UPDATE SET state='ambiguous'",
                (call, key),
            )
            return
        state = verdict(result, status, *checks[key][1:]) if key in checks else "barrier"
        changed = db.execute(
            "UPDATE events SET state=? WHERE call=? AND check_id=? AND state='pending'",
            (state, call, key),
        )
        if not changed.rowcount or state == "barrier":
            db.execute("INSERT INTO events(state) VALUES ('barrier')")
        elif state != "matched":
            # Invalidate overlapping successes without losing pending call identity.
            db.execute(
                "UPDATE events SET state='stale' WHERE check_id=? AND state='matched' "
                "AND id > (SELECT id FROM events WHERE call=?)",
                (key, call),
            )


def report(path):
    with closing(connect(path, "ro")) as db:
        db.execute("BEGIN")
        scope, raw = db.execute("SELECT scope, checks FROM plan").fetchone()
        checks = json.loads(raw)
        last_edit = (
            db.execute("SELECT max(id) FROM events WHERE state='barrier'").fetchone()[0] or 0
        )
        unresolved = db.execute(
            "SELECT count(*) FROM events WHERE state IN ('pending','ambiguous')"
        ).fetchone()[0]
        requirements = {}
        for key, (name, _, _) in checks.items():
            row = db.execute(
                "SELECT id,call,state FROM events WHERE check_id=? ORDER BY id DESC LIMIT 1", (key,)
            ).fetchone()
            state = "missing" if not row else "stale" if row[0] < last_edit else row[2]
            requirements[name] = {"state": state, "observation": row[1] if row else None}
        if unresolved:
            guidance = "Reconcile unfinished or ambiguous calls before relying on results. Do not replay side effects."
        elif any(r["state"] != "matched" for r in requirements.values()):
            guidance = "Inspect the named gaps using read-only checks. Do not repeat the original operation."
        else:
            guidance = "All configured predicates matched. Human review is still required."
        return {
            "guidance": guidance,
            "version": 1,
            "plan": fingerprint([scope, checks]),
            "requirements": requirements,
            "unresolved": unresolved,
            "covered": not unresolved
            and all(r["state"] == "matched" for r in requirements.values()),
        }


def register_observers(ctx):
    ctx.register_hook("on_tool_start", lambda **kw: observe(location(), "start", **kw))
    ctx.register_hook("post_tool_call", lambda **kw: observe(location(), "end", **kw))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--start", nargs=2, metavar=("CONVERSATION_ID", "RULES_JSON_FILE"))
    action.add_argument("--report", action="store_true")
    options = parser.parse_args()
    try:
        path = location()
        if options.start:
            conversation, source = options.start
            start(path, conversation, parse(Path(source).read_text(encoding="utf-8")))
        summary = report(path)
        print(json.dumps(summary, indent=2))
    except (OSError, ValueError, sqlite3.Error, RecursionError) as error:
        parser.error(str(error))
    if options.report and not summary["covered"]:
        raise SystemExit(1)

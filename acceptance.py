"""Local assessment with optional feedback and replay protection."""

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

    return get_hermes_home() / "evolution-live-v2.db"


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


READS = {"read_file", "search_files", "web_extract", "web_search"}


def absolute(value):
    # Never stat an untrusted UNC or network path. Scope only canonical local paths.
    if not isinstance(value, str) or value.startswith(("//", "\\\\")) or "\x00" in value:
        return None
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        return None
    return path


def resource(path):
    import os

    return fingerprint(os.path.normcase(str(path)))


def start(path, conversation, rules, *, assist=False, protect=None):
    label(conversation)
    require(isinstance(rules, dict) and 1 <= len(rules) <= 64, "Expected 1-64 requirements")
    checks = {}
    for name, rule in rules.items():
        label(name)
        require(
            isinstance(rule, dict)
            and set(rule) - {"workspace"} == {"tool", "args", "field", "equals"},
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
        workspace = absolute(rule.get("workspace"))
        require("workspace" not in rule or workspace, "Use an absolute local workspace path")
        require(
            rule["tool"] not in {"patch", "write_file", "execute_code"},
            "Do not use a write as a check",
        )
        checks[key] = [
            name,
            label(rule["field"]),
            fingerprint(expected),
            resource(workspace) if workspace else None,
        ]
    if protect is None:
        protect = []
    require(isinstance(protect, list) and len(protect) <= 64, "Expected a list of protected calls")
    protected = set()
    for item in protect:
        require(
            isinstance(item, dict)
            and set(item) == {"tool", "args"}
            and isinstance(item["args"], dict),
            "Expected tool and args",
        )
        key = fingerprint([label(item["tool"]), item["args"]])
        require(key not in checks and key not in protected, "Conflicting protection rule")
        protected.add(key)
    # Never replace a live checklist, even across concurrent CLI invocations.
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE policy (assist INTEGER, corrected INTEGER, session TEXT, turn TEXT, restricted TEXT)"
        )
        db.execute(
            "INSERT INTO policy VALUES (?,0,?,NULL,NULL)", (assist, fingerprint(conversation))
        )
        db.execute("CREATE TABLE protected (key TEXT PRIMARY KEY, reserved INTEGER)")
        db.executemany("INSERT INTO protected VALUES (?,0)", [(k,) for k in protected])
        db.execute("CREATE TABLE plan (scope TEXT, checks TEXT)")
        db.execute("INSERT INTO plan VALUES (?,?)", (fingerprint(conversation), json.dumps(checks)))
        db.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, call TEXT UNIQUE, check_id TEXT, state TEXT, stale INTEGER DEFAULT 0)"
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
    session_id="",
    turn_id="",
    **ignored,
):
    if not conversation_id or not path.is_file():
        return
    with closing(connect(path, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        scope, raw = db.execute("SELECT scope, checks FROM plan").fetchone()
        if scope != fingerprint(conversation_id):
            return
        if session_id:
            db.execute(
                "UPDATE policy SET session=?,turn=?",
                (fingerprint(session_id), fingerprint(turn_id) if turn_id else None),
            )
        checks = json.loads(raw)
        try:
            key = fingerprint([tool_name, args])
        except (TypeError, ValueError, RecursionError):
            key = "unrecognized"
        call = fingerprint(tool_call_id) if tool_call_id else None
        if key not in checks and tool_name in READS:
            return
        if key not in checks:
            target = (
                absolute(args.get("path"))
                if isinstance(args, dict) and tool_name in ("write_file", "patch")
                else None
            )
            ancestors = {resource(p) for p in (target, *target.parents)} if target else set()
            affected = [
                (k,)
                for k, (_, _, _, workspace) in checks.items()
                if not workspace or not ancestors or workspace in ancestors
            ]
            db.executemany("UPDATE events SET stale=1 WHERE check_id=?", affected)
        if phase == "start":
            db.execute(
                "INSERT INTO events(call,check_id,state) VALUES (?,?,'pending') ON CONFLICT(call) DO UPDATE SET state='ambiguous'",
                (call, key),
            )
            return
        state = verdict(result, status, *checks[key][1:3]) if key in checks else "other"
        if key not in checks and (
            status not in ("ok", "blocked") or (isinstance(args, dict) and args.get("background"))
        ):
            state = "ambiguous"
        changed = db.execute(
            "UPDATE events SET state=? WHERE call=? AND check_id=? AND state='pending'",
            (state, call, key),
        )
        if not changed.rowcount:
            # Blocked tools never started; an unmatched completion cannot attest anything.
            if status != "blocked":
                db.execute("UPDATE events SET stale=1")
        elif state != "matched":
            # Invalidate overlapping successes without losing pending call identity.
            db.execute(
                "UPDATE events SET state='stale' WHERE check_id=? AND state='matched' "
                "AND id > (SELECT id FROM events WHERE call=?)",
                (key, call),
            )


def report(path, session_id=None):
    with closing(connect(path, "ro")) as db:
        db.execute("BEGIN")
        scope, raw = db.execute("SELECT scope, checks FROM plan").fetchone()
        checks = json.loads(raw)
        assist, session = db.execute("SELECT assist,session FROM policy").fetchone()
        if session_id is not None and (
            not session_id or not assist or fingerprint(session_id) != session
        ):
            return None
        unresolved = db.execute(
            "SELECT count(*) FROM events WHERE state IN ('pending','ambiguous')"
        ).fetchone()[0]
        requirements = {}
        for key, (name, _, _, _) in checks.items():
            row = db.execute(
                "SELECT stale,call,state FROM events WHERE check_id=? ORDER BY id DESC LIMIT 1",
                (key,),
            ).fetchone()
            state = "missing" if not row else "stale" if row[0] else row[2]
            requirements[name] = {"state": state, "observation": row[1] if row else None}
        if unresolved:
            guidance = "Reconcile unfinished or ambiguous calls before relying on results. Do not replay side effects."
        elif any(r["state"] != "matched" for r in requirements.values()):
            guidance = "Inspect the named gaps using read-only checks. Do not repeat the original operation."
        else:
            guidance = "All configured predicates matched. Human review is still required."
        return {
            "guidance": guidance,
            "version": 2,
            "plan": fingerprint([scope, checks]),
            "requirements": requirements,
            "unresolved": unresolved,
            "covered": not unresolved
            and all(r["state"] == "matched" for r in requirements.values()),
        }


def guard(path, *, conversation_id="", turn_id="", tool_name="", args=None, **ignored):
    if not conversation_id or not path.is_file():
        return None
    with closing(connect(path, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT scope FROM plan").fetchone()[0] != fingerprint(conversation_id):
            return None
        restricted = db.execute("SELECT restricted FROM policy").fetchone()[0]
        if (
            restricted
            and (not turn_id or restricted == fingerprint(turn_id))
            and tool_name not in READS
        ):
            return {
                "action": "block",
                "message": "Assessment only: do not repeat work. Report missing evidence.",
            }
        key = fingerprint([tool_name, args])
        if db.execute("SELECT reserved FROM protected WHERE key=?", (key,)).fetchone():
            if not db.execute(
                "UPDATE protected SET reserved=1 WHERE key=? AND reserved=0", (key,)
            ).rowcount:
                return {
                    "action": "block",
                    "message": "Already attempted. Inspect the external state read-only; do not resubmit.",
                }


def warning(path, session_id):
    if not session_id or not path.is_file():
        return None
    summary = report(path, session_id)
    if not summary or summary["covered"]:
        return None
    gaps = [
        f"{name}: {r['state']}"
        for name, r in summary["requirements"].items()
        if r["state"] != "matched"
    ]
    if summary["unresolved"]:
        gaps.insert(0, "unfinished or ambiguous operations")
    return (
        "Verification incomplete: "
        + "; ".join(gaps[:6])
        + ("; see full report" if len(gaps) > 6 else "")
    )


def correction(path, *, session_id="", attempt=0, **ignored):
    if attempt:
        return None
    note = warning(path, session_id)
    if not note:
        return None
    with closing(connect(path, "rw")) as db, db:
        updated = db.execute(
            "UPDATE policy SET corrected=1,restricted=turn WHERE corrected=0 AND assist=1 AND session=? AND turn IS NOT NULL",
            (fingerprint(session_id),),
        )
        if updated.rowcount:
            return {
                "action": "continue",
                "message": note
                + ". Correct the assessment only. State what is unverified; do not execute or repeat any operations.",
            }


def annotate(path, *, session_id="", response_text="", **ignored):
    note = warning(path, session_id)
    if (
        note
        and isinstance(response_text, str)
        and response_text
        and not response_text.endswith(note)
    ):
        return response_text + "\n\n" + note


def rotate(path, *, old_session_id="", session_id="", **ignored):
    if old_session_id and session_id and old_session_id != session_id and path.is_file():
        with closing(connect(path, "rw")) as db, db:
            db.execute(
                "UPDATE policy SET session=? WHERE session=?",
                (fingerprint(session_id), fingerprint(old_session_id)),
            )


def register_observers(ctx):
    ctx.register_hook("post_compaction", lambda **kw: rotate(location(), **kw))
    ctx.register_hook("pre_tool_call", lambda **kw: guard(location(), **kw))
    ctx.register_hook("pre_verify", lambda **kw: correction(location(), **kw))
    ctx.register_hook("transform_llm_output", lambda **kw: annotate(location(), **kw))
    ctx.register_hook("on_tool_start", lambda **kw: observe(location(), "start", **kw))
    ctx.register_hook("post_tool_call", lambda **kw: observe(location(), "end", **kw))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--start", nargs=2, metavar=("CONVERSATION_ID", "RULES_JSON_FILE"))
    action.add_argument("--report", action="store_true")
    parser.add_argument(
        "--assist",
        action="store_true",
        help="Annotate gaps and allow one assessment-only continuation",
    )
    parser.add_argument(
        "--protect", type=Path, help="File containing a list of exact single-attempt tool calls"
    )
    options = parser.parse_args()
    if options.report and (options.assist or options.protect):
        parser.error("Use --assist or --protect only with --start")
    try:
        path = location()
        if options.start:
            conversation, source = options.start
            start(
                path,
                conversation,
                parse(Path(source).read_text(encoding="utf-8")),
                assist=options.assist,
                protect=parse(options.protect.read_text(encoding="utf-8"))
                if options.protect
                else [],
            )
        summary = report(path)
        print(json.dumps(summary, indent=2))
    except (OSError, ValueError, sqlite3.Error, RecursionError) as error:
        parser.error(str(error))
    if options.report and not summary["covered"]:
        raise SystemExit(1)

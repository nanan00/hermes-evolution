"""Hermes tool: compare an explicit experiment, without persistence."""

import json

from .evolution import compare, parse

NAME = "evolution_compare"
SCHEMA = {
    "name": NAME,
    "description": (
        "Audit already graded base/general/domain/composed skill trial matrices. "
        "Pass the exact supplied experiment JSON as text. Never invent missing results. "
        "Returns per-case losses, dropped gains and review/hold/block. Does not apply edits."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "experiment": {
                "type": "string",
                "description": (
                    "JSON with skill, strategy, suite, environment, cases (ordered IDs), holdout (subset), "
                    "runs (one per role: role, revision, suite, environment, exit_code, timed_out, "
                    "results: 2-64 paired arrays of P/F strings in case order)."
                ),
            }
        },
        "required": ["experiment"],
        "additionalProperties": False,
    },
}


def handle(args, **kwargs):
    try:
        return json.dumps(compare(parse(args.get("experiment"))))
    except (ValueError, RecursionError) as exc:
        return json.dumps({"decision": "invalid", "error": str(exc)})


def register(ctx):
    ctx.register_tool(name=NAME, toolset="hermes-evolution", schema=SCHEMA, handler=handle)

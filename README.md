# Hermes Evolution

Compare the baseline, general edit, domain edit and final composition of a skill **before human review**. A higher score can conceal a lost behavior. This tool names every lost pass and every reliable improvement that disappeared when the edits were combined.

A standalone Python 3.10+ CLI and an optional Hermes plugin, MIT licensed. No API key, model calls, filesystem access from the registered tool, or automatic writes to skills. Not affiliated with Google or Nous Research.

## Try it offline

From a checkout or extracted release:

```sh
python -m unittest -v
python evolution.py --compare example.json
python evolution.py --compare example.json --db reports.db
python evolution.py --history extract --db reports.db
```

The synthetic example returns `review`: general fixes `units`, domain fixes `held`, and composed keeps both. Change the first composed result from P to F: the candidate still scores higher overall but `format` is now a loss and the decision is `block`.

## Use with Hermes

```sh
hermes plugins install nanan00/hermes-evolution --ref FULL_COMMIT_SHA --enable
```

Replace FULL_COMMIT_SHA with the reviewed release commit. Restart the session. Ask Hermes to call `evolution_compare` with the exact contents of `example.json` as the `experiment` string. The registered tool only accepts pregraded JSON. Use `hermes plugins remove hermes-evolution` to uninstall. Nothing gets installed by running the CLI.

## Cross-check individual requirements (optional, v1.1)

A runner may report a successful export without a recorded reimport check. Make each
acceptance requirement its own case, including the reimport. Freeze the case list and
holdout outside the skill editor. Have an independent grader retain a uniquely named
observation for **each** revision, repeat and case, including failures. Submit its
records alongside the runner's P/F matrix; don't generate them from the matrix.

```sh
python evolution.py --compare example.json --evidence evidence.json
```

The two bundled files are synthetic fixtures. In Hermes, pass both files' contents as
JSON strings (`experiment` and `evidence`) to `evolution_compare`. The grader document
has the same `skill`, `suite`, `environment`, ordered `cases` and `holdout` membership,
plus `observations`, an object keyed by unique opaque IDs. One entry looks like:

```json
{"obs-3-2-held": ["composed-v1", 2, "held", "P"]}
```

Fields: revision ID, one-based repeat, case ID, settled grade (`P` or `F`). Use a
fresh suite ID for each independent batch. The example returns `observations_checked: 24`
and `review`. Remove the entry above: the result is `invalid` (CLI exit 2), naming
the missing requirement. Duplicate coverage, extras, unresolved grades and conflicting
results also invalidate the comparison. Inspect the original records and correct the
report, not the underlying operation. Do not rerun a side effect to fill a gap.

This checks **consistency and coverage**, not provenance, file existence or semantic
correctness. It cannot detect invented matching records. Keep raw artifacts outside
chat; IDs are visible in inputs and may appear in errors. Require `observations_checked`
in downstream policy if evidence is mandatory: omitting `evidence` keeps legacy behavior.
`--expected` and `--evidence` are alternative modes. Checked reports hash the full
observation mapping, store only its count and the combined fingerprint alongside the
usual summary, and group separately in history. This opt-in check does not intercept
Hermes turns. Inspired by [NOCA's assessment design](https://github.com/NVIDIA/NOCA/blob/1bcba6019da8d70424b801c494d4e33d4993fc68/agent/docs/architecture.md#L158-L175).

## Live acceptance (experimental, v1.2)

Separate from skill comparisons. Two observer hooks (`on_tool_start`, `post_tool_call`)
receive tool inputs and results in process. With no live database they only check for
its existence. They do not call models, run commands, change responses, block turns,
or turn unverified observations into learning data. Use a dedicated test profile.

From this checkout with the same Hermes Python environment and profile as the enabled
plugin, choose a fresh conversation. Use its compression-stable `conversation_id`
(the initial session ID for a normal CLI conversation, not a later rotated ID).
Run the following **outside** the tracked conversation:

```sh
python acceptance.py --start CONVERSATION_ID checks.json
python acceptance.py --report
```

The sample checks expect two separate foreground terminal calls, `python --version`
and `git --version`, with exactly the args in `checks.json`. Start does not execute
them. Ask Hermes to perform the checks, then run the report again. Exit 0 means all
configured checks matched, 1 means incomplete and 2 means invalid input or DB error.
Report is read-only. Inspect missing evidence rather than repeating side effects.

Use only independent, **read-only** checks. Map each unique requirement ID to an
exact tool name and argument object, top-level JSON result field and expected scalar.
Terminal checks must expect integer exit_code 0. For another tool, for example, check
`valid` equals `true` on a dedicated geometry inspection, not `success` on an export.
Check calls are trusted not to mutate anything. Any other observed tool (including
unrecognized reads) conservatively invalidates prior checks. Parallel edits invalidate
overlapping results. An incomplete or ambiguous call prevents full coverage. A new
independent observation may replace a failed check; prose alone cannot.

One frozen checklist per profile at `HERMES_HOME/evolution-live-v1.db`. Stop the
tracked session before archiving that file outside the profile to deactivate or reset.
The SQLite file stores simple requirement names, result field names, fingerprints,
ordering and states, not raw commands or outputs. Fingerprints are not encryption.
Protect both the DB and rules file. No automatic expiry. Don't use secrets in either.

This is a best-effort observer, not enforcement: lost hooks, external changes, missing
conversation IDs, delegated work, tool wrappers and database errors can leave stale
or incomplete results. Use direct calls on a Hermes version supplying stable IDs.
No semantic proof, correction turns, automatic replay or cross-session attribution.

## Experiment protocol

- Before editing, freeze a test suite, case order, grader and paired seeds. Keep a disjoint holdout secret from the editors. Give each distinct skill revision a stable ID, preferably its content digest. Use the same model, decoding parameters, tools, budget and environment for all arms.
- Use your own runner or the [Harness² plugin](https://github.com/shrinedogg/harness2-hermes) for discovery and composition. [SkillCheck](https://github.com/neta-gym/skillcheck) is another source of trial evidence. This tool does **not** install, launch or parse those plugins. Map outcomes manually into [example.json](example.json). Separate profiles are not a security sandbox. Never replay side effects. Verify actual process status independently, particularly on [older probe runners](https://github.com/shrinedogg/harness2-hermes/pull/6).
- After freezing revisions, evaluate all four on the same discovery and untouched holdout cases. Each `results` row is one repeat, columns follow `cases`, and repeat order must match between arms. P = pass, F = completed but incorrect. Repeat 2–64 times on 2–512 cases. Set `timed_out` if **any** trial expired and `exit_code` to a failing status if any failed. Never turn missing observations into F. Use distinct suite IDs for changed cases, seeds or grading rules. IDs use letters, digits, dots, colons, underscores and hyphens, up to 128 characters. JSON input limit: 500,000 characters per file.
- For exact text grading locally, replace each row with an ID-to-output object, for example `{"format":"csv","units":"mm","held":"red"}`. Put a separate ID-to-correct-string object in `key.json`. Run `python evolution.py --compare outputs.json --expected key.json`. Whitespace matters. Keep keys and raw data out of agent contexts. The plugin cannot read these files.
- `block` (CLI exit 1): any paired baseline pass lost by the composition, or any consistent editor gain not consistently retained. `hold` (1): otherwise, unstable pairs anywhere or no consistent new holdout pass. `review` (0): otherwise. Invalid or incomplete comparisons return `invalid` in Hermes or exit 2 on the CLI. A consistently worse individual edit is reported but does not veto a repaired composition.
- Review the actual diff, cost, revision and evidence before deciding. Never treat `review` as approval. Rotate exposed holdouts. Use your normal approval and rollback workflow. This is a conservative comparison rule, not a significance test or proof of provenance. It cannot check that labels, order, isolation or reported scores are truthful. Tool inputs enter the model conversation; use the CLI for sensitive data.

`--db` explicitly stores summaries locally in SQLite including case IDs, gains, losses, revision IDs and fingerprints, not answer text. Use a new database outside your repository, one per profile. Data is not encrypted; protect identifiers and delete the database when no longer needed. History groups by strategy, environment, suite, repeat count and optional key fingerprint. Identical scored evidence counts once; use distinct suite IDs for independent replications. Don't compare counts across unmatched conditions. Nothing schedules experiments or edits strategies.

Inspired by [Harness²](https://github.com/google-research/harness2). This is an independent comparator, not a fork or a replacement for the loop.

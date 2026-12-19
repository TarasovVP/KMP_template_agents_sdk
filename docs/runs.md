# Run records and metrics

## The run record

`runs/<YYYYMMDD-HHMMSS>/run.json` ([runlog.py](../src/kmp_sdk/runlog.py)) is rewritten after every step, so a crashed or
interrupted run still leaves its trail. It holds the task, the flags (`dry_run`, `parallel`), start and end times, the
plan, the `outcome` (missing when the run was interrupted) and a list of steps. A step has a name, start and end times,
its input and its result:

| Step | Result holds |
|---|---|
| `preflight` | dirty files, propagation artifacts, ignored-output problems |
| `plan` | the plan and the run data |
| `agent:<role>` | the report, the run data, the real changes, the diff (first 20 000 characters) and the verification verdict |
| `propagate`, `build_all` | the result of the `kmp-mcp` tool |
| `commit:<repo>` | the paths and message, and the result or the refusal |

The run data is the SDK's `ResultMessage`: duration, API time, turns, cost, usage, usage per model, permission denials
and the path of the agent's full message log, `logs/<timestamp>-<role>.jsonl`. `runs/` and `logs/` are not tracked.

## The report

`kmp-sdk report runs/<timestamp>` ([metrics.py](../src/kmp_sdk/metrics.py)) prints a Markdown report and saves
`report.json` and `report.md` in the run directory. It has:

- the summary rows of the v1/v2 comparison: wall time, build time inside the run (`propagate` plus `build_all`), cost,
  coordination share, retries, denials, tool calls and tokens;
- tokens and cost per agent and model, and the computed cost against the SDK's `total_cost_usd` per run;
- time by phase; platform agents run concurrently, so their phase time is the union of their intervals, and the sum is
  shown beside it;
- the price table and notes.

How the numbers are made:

- **Tokens** come from the SDK's per-model usage of each run (the message stream records output tokens only partially;
  the report notes the difference to the log).
- **Cost** is computed from those tokens with the fixed price table of the v1/v2 comparison, with 5-minute and 1-hour
  cache writes priced separately. The SDK's own cost is shown beside it, never substituted. A model with no price in the
  table is an error, and Haiku 1-hour writes (no price given) are priced as 5-minute writes with a note.
- **Planner share** is the planner's cost over the total. The orchestrator is code and costs 0 tokens, which the report
  says; it is the analogue of v1/v2's "orchestrator share", not the same quantity.
- **Tool calls** are `tool_use` blocks counted once per id, without the `StructuredOutput` report call.
- **Denials** are the SDK's permission denials, refusals of the commit gate, and the `kmp-mcp` denial log within the
  run's time window.
- **Clock gaps:** a step whose wall time exceeds twice, and by more than 60 s, the time its own tool or the SDK counted
  is flagged as a suspected sleep, with a warning that wall times of the run are not comparable. The tools time
  themselves on a clock that stops while the Mac sleeps; the run record uses the wall clock.

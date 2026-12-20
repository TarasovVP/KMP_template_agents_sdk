# Run records and metrics

## The run record

`runs/<YYYYMMDD-HHMMSS>/run.json` ([runlog.py](../src/kmp_sdk/runlog.py)) is rewritten after every step, so a crashed or
interrupted run still leaves its trail. It holds the task, the flags (`dry_run`, `parallel`), start and end times, the
plan, the `outcome` and a list of steps. The outcome is written for every end: `committed`, `dry_run`, `stopped`, and
`interrupted` for Ctrl+C. It is missing only if the process was killed hard. A step has a name, start and end times,
its input and its result, and an `error` if it ended with an exception (then its result may be empty: an agent run that
failed has no run data).

Next to every wall-clock time the record keeps a reading of a clock that does not run while the machine sleeps
(`awake_start_s`, `awake_end_s` for the run and each step): `CLOCK_UPTIME_RAW` on macOS, the monotonic clock on Linux.

| Step | Result holds |
|---|---|
| `preflight` | the branch of each clone, dirty files, propagation artifacts, ignored-output problems |
| `plan` | the plan and the run data |
| `agent:<role>` | the report, the run data, the real changes, the diff (first 20 000 characters) and the verification verdict |
| `propagate`, `build_all` | the result of the `kmp-mcp` tool |
| `commit:<repo>` | the paths and message (input), and the result or the refusal |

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
- **Sleep (clock gaps):** for each step, and for the time between steps, the report compares the wall time with the time
  on the clock that stops during sleep. A difference over 5 s is reported as "the machine slept for about N s" and the
  report says its wall times are not comparable. Records written before the awake clock existed have no such reading;
  for them the report estimates (a plan, agent, propagate or `build_all` step whose wall time is more than twice, and
  more than 60 s above, the time its own tool or the SDK counted) and says "estimated". An estimate misses a sleep
  shorter than the step's own work.

## Damaged and partial records

`kmp-sdk report` also works on a run that was interrupted or killed: a record without an end time ends at its last known
time, a step that never ended is left out of the phase times, and both are warnings. A message log with unreadable
lines (a process killed mid-write) is read as far as it goes; a missing log means unknown tool calls. A model without a
price keeps its tokens and its cost is left out of the totals, with a warning. An agent run without run data (a timeout,
an error) is listed with a warning that its tokens and cost are not in the totals. A `run.json` that cannot be read as a
record is an error message with exit code 2.

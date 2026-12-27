# The agents

Five agents edit code: shared, android, ios, desktop, web. A planner reads and plans. All six are started by
[`run_agent`](../src/kmp_sdk/agents.py) through the Agent SDK's `query()`, each with its own options.

| Agent | Model | Max turns | Works in | `kmp-mcp` tools (besides the common ones) |
|---|---|---|---|---|
| planner | opus | 60 | harness root | none (Read and the common tools only) |
| shared | opus | 40 | `KMP_template_shared` | `build_shared`, `smoke_web` |
| android | sonnet | 40 | `KMP_template_android` | `build_android` |
| ios | sonnet | 40 | `KMP_template_ios` | `build_ios` |
| desktop | haiku | 40 | `KMP_template_desktop` | `build_desktop`, `smoke_desktop` |
| web | haiku | 40 | `KMP_template_web` | `build_web`, `npm_install_web`, `smoke_web` |

The common tools are `search`, `list_files`, `git_status`, `git_diff`, `contract` and `exported_api`. Models and turn
limits are those of v2's agent files ([config.py](../src/kmp_sdk/config.py)). The tool lists come from `kmp_mcp.policy` ([src/kmp_mcp](../src/kmp_mcp), the server of this repository),
the single source of truth, so they cannot drift from the server.

## Tools

- **Built-in:** `tools=["Read", "Edit", "Write"]` is all the model gets. Bash, web, Task/Agent, Glob, Grep, notebooks,
  skills and the rest are named in `disallowed_tools` as well, a second wall.
- **MCP:** one server named `kmp`, started as `kmp-mcp serve --role <role> --root <root>`. That server registers only
  the role's tools, so an ios agent has no `build_android` at all.
- **`permission_mode="dontAsk"`:** nothing prompts; whatever is not in `allowed_tools` is denied.
- **The planner** talks to a server with the `orchestrator` role. Its acting tools (`propagate`, `build_all`, `commit`)
  are removed with `disallowed_tools`, and it has no Edit or Write.

## Path guard

A `PreToolUse` hook (a Python function; `on_failure="block"`, so a hook error blocks the edit) runs before every Edit,
Write, MultiEdit and NotebookEdit (the last two are not available to the agents at all; the matcher covers them as a
second wall). It resolves the path physically (symlinks and `..`) from the agent's working directory and
denies it if it is outside the role's own clone, or inside any `.git` directory. `.git` is recognised
case-insensitively (`.GIT/config` is the real `.git/config` on a macOS volume) and by `samefile` against the real directory. The denial text tells the agent to
describe the needed edit in `notes` and to report `blocked`. The same rule as v2's `guard-paths.sh`, written in Python
and tested in [tests/sdk/test_agents.py](../tests/sdk/test_agents.py). It covers edits only; Read is not limited.

## Settings isolation

Every agent runs with `setting_sources=[]` (no `~/.claude`, no CLAUDE.md, no project `.claude/`),
`strict_mcp_config=True` (no MCP server from any other configuration), slash commands disabled, no session persistence,
auto memory off, and `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0` (as v2: a long build must not move to the background). The
system prompt replaces the Claude Code default: it is the file in [prompts/](../prompts/) without its leading
provenance comment.

## Structured reports

A role agent ends with a report in a JSON schema ([reports.py](../src/kmp_sdk/reports.py)), delivered through the CLI's
`StructuredOutput` tool (which is therefore in `allowed_tools`):

- `status`: `done` or `blocked`;
- `summary`: what was done;
- `files_changed`: paths relative to the agent's project;
- `notes`: verification results, risks, anything not done and who should do it.

The report is validated by hand as well (no extra or missing fields, correct types); a run that ends without a report,
or with an invalid one, is an error. The planner's output is the plan described in [pipeline.md](pipeline.md).
Whether `files_changed` is true is checked against git by the pipeline, not trusted.

## Feedback

A returned agent gets its original task plus a FEEDBACK section: the build errors, the propagation failure or the
mismatch between its report and the real changes. Each prompt has a Feedback section telling it to fix exactly that and
to report all files changed in the run.

## Limits of one run

Each agent run (the planner's too) has a wall-clock timeout, a cost cap and a turn limit. They are generous: the longest
agent run of the benchmark took 143 s and cost $0.33.

| | planner | agents | override |
|---|---|---|---|
| timeout | 900 s | 3600 s | `KMP_SDK_PLANNER_TIMEOUT_S`, `KMP_SDK_AGENT_TIMEOUT_S` |
| cost cap (`max_budget_usd`) | $5 | $5 | `KMP_SDK_MAX_BUDGET_USD` |
| turns | 60 | 40 | [config.py](../src/kmp_sdk/config.py) |

The values are read at the start of each run; a value that is not a positive number is an error. After the timeout the
run is cancelled (its message generator is closed, which ends the CLI process), its log gets `"timeout": true`, and the
pipeline stops with `agent_timeout`. At the cost cap the CLI ends the run and the pipeline stops with `agent_budget`.
A run that ends this way has no run data, so its tokens and cost are missing from the report (which says so).

## The server command

Each agent's MCP server is started as `<directory of the running Python>/kmp-mcp serve --role <role> --root <root>`: the
`kmp-mcp` script of this repository's own package (`src/kmp_mcp`), installed next to `kmp-sdk`.

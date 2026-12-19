# KMP agents, v3: the Agent SDK

A team of agents that changes a Kotlin Multiplatform module and its four consumers (Android, iOS, desktop, web).
**The orchestrator is plain Python code** on the [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview).
The LLM is used for two things only: a planner that turns the task into per-project tasks, and the five agents (shared,
android, ios, desktop, web) that edit code. Propagating, building, checking the agents' reports, retrying and
committing are code. **Every agent gets its own `kmp-mcp` server**, started with its own `--role`, so the server itself
refuses the tools the role does not have.

This is v3 of a series:

- v1 `KMP_template_agents`: the agents have Bash, restricted by hooks.
- v2 `KMP_template_agents_mcp`: no Bash; one MCP server for the whole team, an LLM orchestrator in Claude Code.
- v3 (this repository): a Python orchestrator, one MCP server per role.

## What changed since v2

| | v2 | v3 |
|---|---|---|
| Orchestrator | an LLM agent in Claude Code (`claude --agent orchestrator`) | Python code, [src/kmp_sdk/orchestrator.py](src/kmp_sdk/orchestrator.py) |
| Planning | the orchestrator itself | one planner run (Opus) that answers with a structured plan |
| MCP servers | one `kmp-mcp --role all` for everybody; the `tools:` lists decide who may call what | one `kmp-mcp --role <role>` per agent; the server registers only the role's tools |
| Agent reports | text, read by the orchestrator | structured output (JSON schema), checked by code against `git status` |
| Retries | the orchestrator decides | at most 2 returns per agent, in code |
| Commit message | one per repository, written by the orchestrator | one message from the plan for all repositories (ios adds the shared revision line) |
| Settings | the project's `.claude/` | none: `setting_sources=[]`, `strict_mcp_config`, no CLAUDE.md, no slash commands |
| Run record | the Claude Code transcript | `runs/<timestamp>/run.json`, then `kmp-sdk report` |

The build, smoke and commit tools are the ones of v2 ([kmp_mcp](https://github.com/TarasovVP/KMP_template_agents_mcp),
pinned to commit `15fb2dc`). The agents' instructions in [prompts/](prompts/) come from v2's agent files; each file
starts with a comment saying what was taken and what was removed.

## How it fits together

```mermaid
flowchart TD
    U(["you: kmp-sdk run"]) --> PF["preflight: clones clean, outputs git-ignored"]
    PF --> PL["planner (opus, read-only)"]
    PL -->|"plan"| SH{"contract changes?"}
    SH -->|"yes"| SA["shared agent (opus)"]
    SA --> VS["verify report against git status"]
    VS --> PR["propagate (code, kmp-mcp)"]
    SH -->|"no"| PA
    PR --> PA["android, ios, desktop, web agents (in parallel)"]
    PA --> VP["verify each report against git status"]
    VP --> BA["build_all (code, kmp-mcp)"]
    BA -->|"errors in a project"| RE["return to that agent with the errors (max 2 per agent)"]
    RE --> BA
    BA -->|"green"| CM["commit: shared, ios, android, desktop, web"]
    CM --> DONE(["committed"])
    VS -->|"mismatch or blocked"| STOP(["stopped, no commit"])
    VP -->|"mismatch or blocked"| STOP
```

Verification failures send the agent back with feedback as well (same limit of 2); only after that does the run stop.
Details and every stop reason: [docs/pipeline.md](docs/pipeline.md).

## Requirements

macOS (the iOS part needs Xcode), Xcode, JDK 17, Maven, Node 18+, the Android SDK, Python 3.12+ with
[uv](https://docs.astral.sh/uv/), and a Claude login (see [Limitations](#limitations)). These are the requirements of
the `kmp-mcp` build tools, which v3 reuses.

## Install

```
git clone <this repository> ~/kmp-agents-sdk
cd ~/kmp-agents-sdk
uv sync
scripts/clone-projects.sh                  # add --bench-start to check out the benchmark start commits
npm --prefix KMP_template_web install --ignore-scripts
```

`clone-projects.sh` clones the five project repositories (`KMP_template_{shared,android,ios,desktop,web}`) inside this
directory and skips the ones that exist. They are not tracked by this repository (see `.gitignore`). The Android SDK is
found through `ANDROID_HOME` (or `local.properties` in the shared and Android projects).

Before the first run, build the module and publish it to the consumers once. It is the `propagate` tool of the
`kmp-mcp` server; the pipeline calls it itself only after the shared agent has changed something.

## Run

```
uv run kmp-sdk run "<task>"                 # plan, edit, build, commit on green
uv run kmp-sdk run "<task>" --dry-run       # the plan only: no agent edits anything
uv run kmp-sdk run "<task>" --sequential    # platform agents one after another (default: --parallel)
uv run kmp-sdk agent <role> "<task>"        # one agent (shared|android|ios|desktop|web), prints its report
uv run kmp-sdk report runs/<timestamp>      # tokens, cost, time by phase, retries, denials of a finished run
```

`run` needs clean clones (except the iOS propagation artifacts) and edits them. It prints one line per step to stderr,
prints the plan and the outcome, and writes `runs/<timestamp>/run.json`. Ctrl+C ends the run without an outcome; the
clones may then hold uncommitted agent edits. Exit codes: `0` committed or dry run, `1` stopped, `130` interrupted.

Tests (no Xcode, Gradle, Maven, npm, network or cloned projects needed): `uv run pytest`.

## Results

One run of the OS-version task (the v1/v2 benchmark task), from the same start commits:

| | v1 | v2 | v3 |
|---|---|---|---|
| Wall time | 6:17 | 5:32 | 3:35 |
| Total cost | $1.387 | $1.167 | $0.665 |
| Coordination (v1/v2 orchestrator, v3 planner) | $0.927 | $0.787 | $0.331 |

Five commits, no retries, no denials; build and smokes green. This is **one run per version**, and the shares of cost are
not the same quantity in v3. The comparison, the verification of the result and the caveats are in
[docs/benchmark.md](docs/benchmark.md).

## Documentation

- [docs/pipeline.md](docs/pipeline.md): the steps of a run and their rules.
- [docs/agents.md](docs/agents.md): what each agent can do and how that is enforced.
- [docs/runs.md](docs/runs.md): the run record and the metrics report.
- [docs/benchmark.md](docs/benchmark.md): v1 / v2 / v3 on the OS-version task.

## Tested with

Python 3.12, uv 0.13.10, `claude-agent-sdk` 0.2.200 (which bundles Claude Code 2.1.353), `mcp` 2.4.0 and `kmp-mcp`
pinned to `15fb2dcd200f26b573f112107e46793ce144579c`. Other versions were not tried.

## Limitations

- **macOS only for the full workflow.** `build_ios` and `propagate` need Xcode. Without it only the shared, android,
  desktop and web parts could work, and that was not tried.
- **Authentication.** It was tested only with the existing Claude Code login (no API key was set). The Agent SDK also
  accepts an API key; that was not tried here.
- **Read is not limited to an agent's clone.** The path guard covers Edit and Write. An agent can read any file its
  user can. (The `kmp-mcp` tools `search` and `list_files` are limited to the harness root; the built-in Read is not.)
- **The tool boundary is not a sandbox.** `build_*`, `smoke_*`, `propagate` and `build_all` run files an agent may edit:
  Gradle scripts, the `scripts` of `package.json`, `pom.xml` plugins and Xcode build phases. An agent that edits them
  can make a build run arbitrary commands with your rights. v3 does not make them read-only and does not list such
  changes separately (v2's orchestrator prompt did); review the diffs yourself.
- **The planner's permissions are client-side.** Its server has the `orchestrator` role (the only one that sees all six
  repositories), so `propagate`, `build_all` and `commit` are removed with `disallowed_tools`, not by the server. The
  five agents' limits are enforced by their servers.
- **One benchmark run per version**, on one task and one machine, after three excluded attempts (one interrupted, one
  stopped by the start check, one refused by the commit gate for a harness bug that is fixed). The planner was measured
  as it is (Opus, no turn limit); no cheaper planner was tried. The retry path was exercised by tests and by the
  excluded attempts, not by the measured run.
- **`--sequential` and `--parallel`:** the measured run used the default `--parallel`; `--sequential` was only tested
  with fakes.
- **One commit message** for every repository.
- **Wall times are only valid while the machine stays awake.** A sleeping Mac stretched an earlier run to 33 minutes;
  `kmp-sdk report` flags steps whose wall time is far above the work they counted. Use `caffeinate` for long runs.
- **The commit gate has its own limits**, inherited from `kmp-mcp`: it looks at git and at shared's inputs, not at
  `~/.m2`, which the harnesses of this series share (`propagate` replaces `shared-android:1.0` and `shared-jvm:1.0`
  there). It fingerprints this repository too, so `.build/`, `logs/` and `runs/` must stay ignored; a preflight check
  enforces that.
- **The cost table is fixed** (the prices of the v1/v2 comparison); the report shows the SDK's own cost beside it. Haiku
  1-hour cache writes have no price in the table and are priced as 5-minute writes.

## License

MIT, as declared in `pyproject.toml`.

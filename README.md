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

The MCP server (the build, smoke and commit tools) is part of this repository, in [src/kmp_mcp](src/kmp_mcp); it comes
unchanged from the MCP version of the series. The agents' instructions in [prompts/](prompts/) come from v2's agent files; each file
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
the `kmp-mcp` build tools in [src/kmp_mcp](src/kmp_mcp). The first build downloads Gradle, Maven and npm dependencies, so it needs
network access.

## Install

One-time machine setup (skip what you have):

```
sudo xcodebuild -license accept             # Xcode: accept the licence once
xcodebuild -runFirstLaunch                  # and install its components
export ANDROID_HOME="$HOME/Library/Android/sdk"   # where Android Studio puts the SDK; adjust if yours differs
claude                                      # Claude Code: log in once (/login); kmp-sdk uses the same login
```

`ANDROID_HOME` must be set in the shell that runs `kmp-sdk` (or `local.properties` with `sdk.dir` in the shared and
Android projects). Then:

```
git clone https://github.com/TarasovVP/KMP_template_agents_sdk.git ~/kmp-agents-sdk
cd ~/kmp-agents-sdk
uv sync
scripts/clone-projects.sh --bench-start     # the five projects, on branch bench/os-version at the benchmark start
npm --prefix KMP_template_web install --ignore-scripts
uv run kmp-mcp build-all --root . --propagate    # once: build shared and hand it to the consumers
```

- `clone-projects.sh` clones the five project repositories (`KMP_template_{shared,android,ios,desktop,web}`) inside this
  directory and skips the ones that exist. They are not tracked by this repository (see `.gitignore`). Without
  `--bench-start` the clones stay on their default branch. **A run commits onto the branch that is checked out in each
  clone**, and refuses a detached HEAD. `--bench-start` creates `bench/os-version` at the start commit of the OS-version
  benchmark (an existing branch is only checked out if it is already there, never reset).
- The last command is the `propagate` plus a full `build_all` of the `kmp-mcp` server, printed as a table. It publishes
  shared to `~/.m2`, builds the iOS XCFramework, and resolves the desktop dependencies **online**, which is the only
  online Maven step: the agents' desktop builds run Maven offline, so without this command they fail on a fresh
  machine. It leaves the iOS XCFramework files modified in the iOS clone, which the start check of `kmp-sdk run`
  accepts. The pipeline itself runs `propagate` again after the shared agent changed something, after a shared retry,
  and when the commit gate says shared was not propagated.

## Run

```
uv run kmp-sdk run "<task>"                 # plan, edit, build, commit on green
uv run kmp-sdk run "<task>" --dry-run       # the plan only: no agent edits anything
uv run kmp-sdk run "<task>" --sequential    # platform agents one after another (default: --parallel)
uv run kmp-sdk agent <role> "<task>"        # one agent (shared|android|ios|desktop|web), prints its report
uv run kmp-sdk report runs/<timestamp>      # tokens, cost, time by phase, retries, denials of a finished run
```

`run` needs clean clones (except the iOS propagation artifacts), each on a branch, and edits them. It prints one line
per step to stderr, prints the plan, the outcome and, after a stop that followed a commit, a `PARTIAL COMMIT` notice,
and writes `runs/<timestamp>/run.json`. Only one run (or `kmp-sdk agent`) can hold `runs/.lock` at a time.
Exit codes: `0` committed or dry run, `1` stopped, `3` another run holds the lock, `130` interrupted (Ctrl+C; the record
then says `interrupted`). Stop reasons, the partial-commit case and recovery after a stop or an interrupt:
[docs/pipeline.md](docs/pipeline.md). Limits of one agent run (timeout, budget) and how to change them:
[docs/agents.md](docs/agents.md).

`KMP_SDK_ROOT` overrides the repository root (where `prompts/`, `runs/`, `logs/` and the five clones are) when `kmp-sdk` is not run from this checkout.

Tests (no Xcode, Gradle, Maven, npm or cloned projects needed): `uv run pytest` runs the tests of `kmp_sdk` (`tests/sdk/`) and
of `kmp_mcp` (`tests/mcp/`, the MCP server's own tests). `tests/mcp/test_wheel.py` builds the wheel and installs it into a
temporary environment, so it needs network access for the dependencies (about a minute).
Of the MCP repository's tests, those of its own agent files and shell wrappers are not included (they test files that are
not part of this repository), and `test_wrappers.py` and `test_smoke.py` only had their path to the scripts changed.

## Results

The OS-version task (the v1/v2 benchmark task), from the same start commits, one run per version. v3 was measured on commit
`01413e0`. Later commits moved the MCP server into this repository, added robustness fixes and removed two conflicting
lines from the agent prompts; none of them changes the steps of a run without failures.

| | v1 | v2 | v3 |
|---|---|---|---|
| Wall time | 6:17 | 5:32 | 4:06 |
| Total cost | $1.387 | $1.167 | $0.70 |
| Coordination (v1/v2 orchestrator, v3 planner) | $0.927 | $0.787 | $0.32 |
| Coordination share of the cost | 66.9% | 67.5% | 45.1% |

v3 against v2: cost -40.0%, wall time -25.9%. Against v1: cost -49.5%, wall time -34.7%. Five commits, no retries, no
denials; build and smokes green. This is **one run per version**, and the shares of cost are not the same quantity in v3.
The comparison, the verification of the result and the caveats are in [docs/benchmark.md](docs/benchmark.md).

## Documentation

- [docs/pipeline.md](docs/pipeline.md): the steps of a run and their rules.
- [docs/agents.md](docs/agents.md): what each agent can do and how that is enforced.
- [docs/runs.md](docs/runs.md): the run record and the metrics report.
- [docs/benchmark.md](docs/benchmark.md): v1 / v2 / v3 on the OS-version task.

## Tested with

Python 3.12, uv 0.13.10, `claude-agent-sdk` 0.2.200 (which bundles Claude Code 2.1.353), and `mcp` 2.4.0 (the locked
versions in `uv.lock`). Other versions were not tried.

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
  repositories), so `propagate`, `build_all` and `commit` are removed with `disallowed_tools`, not by the server. For
  the five agents the server enforces which tools exist (an ios agent has no `build_android`); where they may edit is
  enforced by the path guard hook in this process, and what they may read is not limited.
- **One benchmark run per version**, on one task and one machine; no spread is known. The v3 run came after an excluded
  attempt that stopped because a Gradle cache had been deleted (the caches were rebuilt before the run). The planner was
  measured as it is (Opus, the 60-turn limit never reached); no cheaper planner was tried. The retry path was exercised by
  tests, not by the v3 run.
- **`--sequential` and `--parallel`:** the v3 run used the default `--parallel`; `--sequential` was only tested
  with fakes.
- **One commit message** for every repository.
- **Environment failures go to an agent.** When `propagate` or a build fails for a reason outside the code (no network,
  a missing SDK, a full disk), the failure text is still sent to an agent as something to fix, as in v2. The agent
  typically reports `done` with nothing changed, which the pipeline returns as an empty diff, and the two returns of
  that agent are spent on a problem it cannot solve before the run stops.
- **Interrupted runs.** Ctrl+C stops the pipeline, but builds the `kmp-mcp` servers had started (Gradle, Xcode, Maven,
  npm) and the Gradle and Kotlin daemons can keep running and keep writing into the clones; see
  [docs/pipeline.md](docs/pipeline.md#after-an-interrupted-run).
- **A partial commit is possible** (shared committed, a later repository refused); the outcome says which, and
  recovery is by hand, see [docs/pipeline.md](docs/pipeline.md#partial-commit).
- **Wall times are only valid while the machine stays awake.** A sleeping Mac stretched an earlier run to 33 minutes;
  the run record keeps a clock that stops during sleep next to the wall clock, and `kmp-sdk report` flags the
  difference (for records of older runs it estimates). Use `caffeinate` for long runs.
- **The commit gate has its own limits**, inherited from `kmp-mcp`: it looks at git and at shared's inputs, not at
  `~/.m2`, which the harnesses of this series share (`propagate` replaces `shared-android:1.0` and `shared-jvm:1.0`
  there). It fingerprints this repository too, so `.build/`, `logs/` and `runs/` must stay ignored; a preflight check
  enforces that.
- **The cost table is fixed** (the prices of the v1/v2 comparison); the report shows the SDK's own cost beside it. Haiku
  1-hour cache writes have no price in the table and are priced as 5-minute writes.

## License

MIT, see [LICENSE](LICENSE).

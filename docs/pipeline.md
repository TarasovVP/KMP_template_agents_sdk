# The pipeline

`kmp-sdk run "<task>"` runs [`Pipeline.run`](../src/kmp_sdk/orchestrator.py). All steps are code; only the planner and
the agents call a model. Every step is written to the [run record](runs.md) and printed to stderr as it starts and ends.

One MCP session to `kmp-mcp serve --role orchestrator` lives for the whole run and serves `git_status`, `git_diff`,
`contract`, `propagate`, `build_all` and `commit`. It is started with the full environment (the build tools need
`ANDROID_HOME`, `JAVA_HOME` and the Xcode and npm setup), and its calls may take up to 2 hours (the `timeout` of v2; the
server itself kills a build command after 45 minutes).

A run (not a dry run) first takes the lock `runs/.lock` (an `flock`, released by the operating system when the process
ends, however it ends). If another `kmp-sdk run` or `kmp-sdk agent` holds it, nothing is created and the exit code is 3.

## 1. Preflight (skipped by `--dry-run`)

The `git status --branch` of the five clones is read and the ignore rules of this repository are checked:

- **Complete status.** The server cuts git output at 40 000 characters. A clone with so many changed files that the
  list was cut stops the run with `status_truncated`, because what changed and what to commit could no longer be
  known.
- **Branch.** Every clone must be on a branch (`detached_head` otherwise): a run commits onto the checked-out branch,
  and a commit on a detached HEAD belongs to no branch. The branch of each clone is recorded in the run record and
  printed in the `preflight` line.
- **Harness outputs.** `.build/ios-dd`, `logs/mcp-state.json` and `runs/` of this repository must be git-ignored, and
  nothing under `.build`, `logs` or `runs` may be tracked, otherwise `harness_not_ignored`. The commit gate fingerprints
  this repository too, and the iOS build writes into `.build/`.
- **Clean clones.** All five clones must be clean, otherwise `dirty_start`. The one allowed exception is what
  `propagate` leaves in the iOS clone: files under `Packages/KMPTemplate/` named `.shared-rev` or inside
  `shared.xcframework/`. `.idea`, `xcuserdata` and `.kotlin` paths are never counted. The pipeline does not touch
  changes that were there before it started, but the iOS artifacts are committed with the iOS repository when the
  task changes shared (see step 7).

## 2. Plan

The planner (Opus, read-only) reads the code and answers with a structured plan: `contract_change`, `shared_task`
(null if shared does not change), `platform_tasks` for android, ios, desktop and web (each a task or null),
`commit_message` and `rationale`. The plan is validated in code ([plan.py](../src/kmp_sdk/plan.py)): `shared_task` is set
exactly when `contract_change` is true, no task is empty, and at least one task exists. An invalid plan ends the run.
`--dry-run` stops here and prints the plan.

Every agent run, the planner's included, has limits: a wall-clock timeout (planner 900 s, others 3600 s), a cost cap
(5 USD) and a turn limit (planner 60, others 40). A run that exceeds them is cancelled and the pipeline stops with
`agent_timeout` or `agent_budget`; turns end the run as an agent error. See [agents.md](agents.md) for the settings.

## 3. Shared and propagate

If the plan has a shared task, the shared agent runs first and its report is verified (step 5). Only then `propagate` runs
(the XCFramework, mavenLocal, the JS build for the consumers and the online resolution of the desktop dependencies). If
`propagate` fails, the failure text goes back to the web agent when it mentions `package.json`, otherwise to the shared
agent, and `propagate` runs again. With no shared task neither the shared agent nor `propagate` runs at this point
(`propagate` may still run later: after a shared retry, and in the commit step).

## 4. Platform agents

One agent per platform that has a task. By default they run concurrently (`--parallel`); `--sequential` runs them one
after another in the order android, ios, desktop, web. Each gets the plan's task, plus the shared agent's report if
there was one, with the instruction to check what is really exported with `exported_api`. In parallel mode all started
agents finish before a failure is raised, so none is left editing; if several fail, the first (in that order) is the
outcome and the others are listed in the outcome's `also_failed`.

## 5. Report verification

After each agent run the pipeline compares its report with the real changes of its clone. "Real changes" are the files
whose `git status` entry or content hash differs from a baseline taken **once per agent and run**, before the agent's
first attempt. So every later attempt of the same agent (a retry after a failed report, a build failure or a propagate
failure) is compared with the same baseline, and the report has to list every file changed since the task started, the
earlier attempts included (the feedback and the agent prompts say so). The files that `propagate` rewrites in the iOS
clone are not the agent's changes and do not count. A report is returned to the agent with feedback if:

- it says `done` and nothing changed (empty diff);
- it lists a file that did not change, or leaves out a file that did.

Reported paths are normalised first (an absolute clone path, `./`, and a leading repository name are stripped, except
when the path as written is a real change: the iOS repository has a folder named like itself). `status: blocked` stops
the run at once with `blocked`. The files of a verified report are remembered per agent: they are what may be committed.

## 6. `build_all` and retries

`build_all` builds all five projects. If it is red, only the projects that failed are returned to their agents, each
with its parsed errors (file, line, message) or the end of the log; then `build_all` runs again, and `propagate` runs
again first if shared was among them. If a failed project has no agent (not one of the five), nobody can be asked to fix
it: the run stops at once with `build_failed`, even if an agent's project failed too.

**The limit is two returns per agent for the whole run**, counting verification failures, propagation failures and
build failures together. When it is used up the run stops (`verification_failed`, `build_failed` or
`propagate_failed`). When `propagate` or a build fails for a reason outside the code (no network, a missing SDK), the
failure still goes to an agent, as in v2: see Limitations in the README.

## 7. Commit gate and commits

`commit` is the `kmp-mcp` tool, which refuses unless the last `build_all` was green, all six repositories (this one
included) are exactly as that build saw them, and shared's inputs are unchanged since the last successful `propagate`.

**What is committed is decided before the first commit**, for all repositories together:

- the files the agent of that repository really changed, as verified in step 5;
- in the iOS repository, the propagation artifacts, **only if shared changed in this run**. A task that does not touch
  shared leaves the XCFramework files as they were (the pipeline commits nothing in that repository for them);
- nothing else. Any other changed or untracked file in a clone (a build wrote it, or someone edited the clone while the
  run was going) stops the run with `unexpected_changes` before anything is committed.

The commits are made in the order shared, ios, android, desktop, web, each with the explicit list of paths, and a
repository without anything to commit is skipped. Every commit uses the plan's one message. The iOS commit appends
`XCFramework built from shared rev <rev> (shared <commit>).` when it contains `.shared-rev`.

If the first commit is refused with one of the two texts that a `propagate` and a new `build_all` cure ("commit needs
a green build_all() after the last propagate()", "shared's sources changed since the last successful propagate()") and
nothing is committed yet, the pipeline runs `propagate` and `green_build` (which may return agents) and tries once more.
Any other refusal, whatever it contains, stops the run with `commit_refused`.

## Outcomes

The record's `outcome` and the CLI's `OUTCOME:` have a `status`, the `returns` per agent, and `commits` (repository to
commit hash, empty if nothing was committed):

- `committed`: all commits made.
- `dry_run`: `--dry-run`.
- `stopped` with a `reason` and a `detail`: `detached_head`, `harness_not_ignored`, `dirty_start`, `status_truncated`,
  `blocked`, `verification_failed`, `propagate_failed`, `build_failed`, `unexpected_changes`, `commit_refused`,
  `commit_failed`, `agent_timeout`, `agent_budget`, or `error` (an agent run failed, a report or plan was invalid, an MCP
  call failed, the MCP session did not start). It may also have `also_failed`.
- `interrupted`: Ctrl+C; the record has it, then the interrupt goes on to the CLI (exit code 130).

Nothing is rolled back on a stop: the clones keep the agents' edits.

## Partial commit

If a run stops after the first commit (for example shared is committed and ios is refused), the outcome has
`commits: {"shared": "<hash>"}`, the CLI prints `PARTIAL COMMIT: ...`, and the run record's progress line says
`PARTIAL: already committed`. The state is then:

- the repositories in `commits` have a **local** commit with the plan's message (nothing is ever pushed);
- the others still hold their verified edits, uncommitted;
- the next `kmp-sdk run` stops with `dirty_start`, because those clones are dirty.

To finish by hand: look at the refusal in `detail`, fix its cause, and commit the remaining repositories yourself with
`git` (the paths and the message of each are in the `commit:<repo>` steps of `run.json`). To start over: in each
repository that was not committed, `git restore .` and `git clean -fd`; in each that was, `git reset --hard HEAD~1`.
Both are your decision and your commands; v3 never does either.

## After an interrupted run

Ctrl+C cancels the run and its record says `interrupted`. The clones may hold uncommitted agent edits, and builds the
`kmp-mcp` servers had started (Gradle, Xcode, Maven, npm), and the Gradle and Kotlin daemons, can outlive the run (a
server killed in the middle of a build does not stop the build). Before the next run:

1. wait for the builds to end, or look for them with `ps` and `./gradlew --stop` in the clones that have a Gradle build;
2. put each clone back (`git restore .`, `git clean -fd`), keeping the iOS propagation artifacts if you want them (or
   run `uv run kmp-mcp build-all --root . --propagate` again);
3. start the run. The lock needs no cleanup, the operating system released it.

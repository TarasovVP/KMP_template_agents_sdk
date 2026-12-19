# The pipeline

`kmp-sdk run "<task>"` runs [`Pipeline.run`](../src/kmp_sdk/orchestrator.py). All steps are code; only the planner and
the agents call a model. Every step is written to the [run record](runs.md) and printed to stderr as it starts and ends.

One MCP session to `kmp-mcp serve --role orchestrator` lives for the whole run and serves `git_status`, `git_diff`,
`contract`, `propagate`, `build_all` and `commit`. It is started with the full environment (the build tools need
`ANDROID_HOME`, `JAVA_HOME` and the Xcode and npm setup), and its calls may take up to 2 hours (the `timeout` of v2).

## 1. Preflight (skipped by `--dry-run`)

- All five clones must be clean. The one allowed exception is what `propagate` leaves in the iOS clone: files under
  `Packages/KMPTemplate/` named `.shared-rev` or inside `shared.xcframework/`. `.idea`, `xcuserdata` and `.kotlin` paths
  are never counted. Otherwise the run stops with `dirty_start`; it never touches or commits changes it did not make.
- `.build/ios-dd`, `logs/mcp-state.json` and `runs/` of this repository must be git-ignored, and nothing under `.build`,
  `logs` or `runs` may be tracked. The commit gate fingerprints this repository, and the iOS build writes into
  `.build/`. Otherwise the run stops with `harness_not_ignored`.

## 2. Plan

The planner (Opus, read-only) reads the code and answers with a structured plan: `contract_change`, `shared_task`
(null if shared does not change), `platform_tasks` for android, ios, desktop and web (each a task or null),
`commit_message` and `rationale`. The plan is validated in code ([plan.py](../src/kmp_sdk/plan.py)): `shared_task` is set
exactly when `contract_change` is true, no task is empty, and at least one task exists. An invalid plan ends the run.
`--dry-run` stops here and prints the plan.

## 3. Shared and propagate

If the plan has a shared task, the shared agent runs first and its report is verified (step 5). Only then `propagate` runs
(the XCFramework, mavenLocal and the JS build for the consumers). If `propagate` fails, the failure text goes back to
the web agent when it mentions `package.json`, otherwise to the shared agent, and `propagate` runs again. With no shared
task neither the shared agent nor `propagate` runs.

## 4. Platform agents

One agent per platform that has a task. By default they run concurrently (`--parallel`); `--sequential` runs them one
after another in the order android, ios, desktop, web. Each gets the plan's task, plus the shared agent's report if
there was one, with the instruction to check what is really exported with `exported_api`. All started agents finish
before a failure is raised, so none is left editing.

## 5. Report verification

After each agent run the pipeline compares its report with the real changes of its clone. "Real changes" are the files
whose `git status` entry or content hash differs from the snapshot taken before the agent's first attempt (a retry that
only corrects the report still sees the earlier edits). A report is returned to the agent with feedback if:

- it says `done` and nothing changed (empty diff);
- it lists a file that did not change, or leaves out a file that did.

Reported paths are normalised first (an absolute clone path, `./`, and a leading repository name are stripped, except
when the path as written is a real change: the iOS repository has a folder named like itself). `status: blocked` stops
the run at once with `blocked`.

## 6. `build_all` and retries

`build_all` builds all five projects. If it is red, only the projects that failed are returned to their agents, each
with its parsed errors (file, line, message) or the end of the log; then `build_all` runs again, and `propagate` runs
again first if shared was among them. A failed project that is not an agent's project stops the run (`build_failed`).

**The limit is two returns per agent for the whole run**, counting verification failures, propagation failures and
build failures together. When it is used up the run stops (`verification_failed`, `build_failed` or
`propagate_failed`).

## 7. Commit gate and commits

`commit` is the `kmp-mcp` tool, which refuses unless the last `build_all` was green, all six repositories (this one
included) are exactly as that build saw them, and shared's inputs are unchanged since the last successful `propagate`.
The pipeline commits in the order shared, ios, android, desktop, web, each with an explicit list of the changed paths,
and skips a repository without changes. Every commit uses the plan's one message. The iOS commit appends
`XCFramework built from shared rev <rev> (shared <commit>).` when it contains `.shared-rev`.

If the first commit is refused because shared was not propagated and nothing is committed yet, the pipeline runs
`propagate` and `build_all` once more and tries again. Any other refusal stops the run (`commit_refused`) and leaves the
edits uncommitted in the clones.

## Outcomes

`committed` (with the hash per repository) or `stopped` with a reason: `dirty_start`, `harness_not_ignored`, `blocked`,
`verification_failed`, `propagate_failed`, `build_failed`, `commit_refused`, `commit_failed`, or `error` (an agent run
failed, a report or plan was invalid, or an MCP call failed). `dry_run` is the outcome of `--dry-run`. Nothing is rolled
back on a stop: the clones keep the agents' edits.

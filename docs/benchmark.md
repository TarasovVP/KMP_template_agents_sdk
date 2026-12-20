# Benchmark: v1 vs v2 vs v3 on the OS-version task

Task (identical in all three): "Add the OS version to the contract and display it on all four screens."
All three started from the same five commits (shared `a031942`, android `b732ba3`, ios `23532b4`, desktop `bc57073`,
web `2244465`) and ran once. v1 = Claude Code agents with Bash + hooks, v2 = the same team through one MCP server,
v3 = this repository: the orchestrator is Python code on the Claude Agent SDK, the LLM only plans and edits, and each
agent has its own `kmp-mcp --role` server. v3 data: `runs/20261219-204354/run.json` and `report.md`.

**The v3 run was measured on the code of commit `af0cb35`** ("Check ignored build outputs and flag sleep gaps"). The
commits after it are robustness fixes made after a code review; none of them was part of the measurement, and no
benchmark run was repeated on them: path guard against case variants of `.git`, committing only verified changes,
partial commits in the outcome, one change baseline per agent per run, agent timeouts / a cost cap / a planner turn limit,
a run lock and recorded crashes, refusing a detached HEAD, a sleep clock, stricter build and commit failure handling,
a report that survives partial records, contract tests against the real commit gate, and documentation. The ones that can
change what a normal run does are the planner's turn limit (60; it used 21 turns) and cost caps, and the rule that
iOS propagation artifacts are committed only when shared changed (it did in the measured run).

## Comparison

v1/v2 figures are copied from the earlier v1/v2 comparison (Phase C of session `1c86ea9e`); v3 figures come from `runs/20261219-204354/report.json`.

| | v1 (Bash + hooks) | v2 (MCP) | v3 (Agent SDK) |
|---|---|---|---|
| **Wall time** (task to final outcome) | 6:17 | 5:32 | **3:35** (215 s) |
| Build time inside the run (propagate + build_all) | 6.5 s + 16.9 s | 6.3 s + 14.0 s | 5.6 s + 11.7 s |
| **Total cost** | $1.387 | $1.167 | **$0.665** (SDK says $0.666) |
| Coordination cost (v1/v2: orchestrator LLM; v3: planner) | $0.927 | $0.787 | $0.331 |
| Coordination share of the cost | 66.9% | 67.5% | 49.7% (the code-driven steps cost 0 tokens) |
| shared agent | $0.350 (24 calls) | $0.275 (23 calls) | $0.271 (23 calls, 25 turns) |
| android agent | $0.055 (7 calls) | $0.057 (9 calls) | $0.041 (8 calls, 10 turns) |
| ios agent | $0.048 (7 calls) | $0.041 (5 calls) | $0.019 (4 calls, 6 turns) |
| web agent (Haiku) | $0.004 (10 calls) | $0.004 (10 calls) | $0.002 (9 calls, 11 turns) |
| desktop agent (Haiku) | $0.003 (5 calls) | $0.003 (7 calls) | $0.002 (7 calls, 9 turns) |
| Coordinator calls | 59 | 53 | 19 (planner; 21 turns) |
| Total tool calls | 112 | 107 | 70 |
| Total turns | not recorded | not recorded | 82 |
| Tokens in / out | 128 / 27.7k | 104 / 23.0k | 9.9k / 17.3k |
| Tokens cache write / read | 141.1k / 1.453M | 137.9k / 0.989M | 59.2k / 269k |
| Retries (tasks returned to an agent) | 0 | 0 | 0 |
| Denials | 6 (Bash whitelist) | 0 | 0 |
| Agent runs | 6 | 6 | 6 (planner + 5 agents) |
| Own verification afterwards | build and smokes green | build and smokes green | build and smokes green (below) |

v3 against v2: cost -43%, wall time -35%. Against v1: cost -52%, wall time -43%.

### Caveats
- **One run per variant.** A guideline, not a benchmark. The v3 run was the fourth attempt in its environment: three earlier
  attempts (one interrupted, one stopped at the dirty-start check, one refused by the commit gate) are excluded (`runs/excluded/`); the clones were reset and
  re-propagated before this run, Gradle daemons and the iOS derived data were warm, as v2's were.
- **The share is not the same quantity.** In v1/v2 the "orchestrator share" is the cost of the main-session LLM, which also
  read files, verified reports and committed. In v3 the orchestrator is code (0 tokens); the planner only plans, and
  verification, propagate, build and commit are code. The planner's 49.7% is the v3 analogue, not a like-for-like
  win over 66.9% / 67.5%. The smaller absolute cost ($0.331 against $0.787 / $0.927) is the comparable part.
- **Cache lifetime.** Every v3 cache write was a 1-hour write (SDK default). In v1/v2 the sub-agents' writes were 5-minute
  (the orchestrator's 1-hour). The same table of prices was applied, per lifetime. Priced entirely at the 5-minute
  rate, v3 would cost about $0.53.
- **Haiku pricing.** No 1-hour cache write price for Haiku was given; v3's Haiku writes (4.5k and 4.2k tokens for web and
  desktop) were priced at the 5-minute rate. The SDK's own figures for the two Haiku agents are higher by $0.00065 in total, which is the whole
  gap between $0.665 and $0.666 (the SDK has its own price for those writes).
- **Token counting differs.** v1/v2 count usage once per message id from Claude Code transcripts. v3 uses the
  `ResultMessage` of each run (the SDK's stream carries only partial output counts). It includes small Haiku utility
  calls (1.2k-2.1k input tokens per run, under $0.0003 each) that transcripts do not show, so "tokens in" is not comparable
  (v1/v2 count 100-ish uncached input tokens).
- **Tool calls** are tool_use blocks per id, without the final structured-report call.
- **Commit messages.** v3 uses one message from the plan for all five repositories (plus the shared-revision line in ios).
  v2 and v1 wrote a message per repository.
- **Denials.** v2 and v3 have no shell, so zero denials is structural. v1's six were rejected Bash commands.
- **Build time** is the orchestrator's own propagate and build_all calls; the agents' own builds are in the agent phases.
- **Different code.** The shared implementations are not equivalent (below), so per-agent cost differences partly reflect
  different designs.

## Verification of the v3 result

**Build** (`build_all` of the run, 20:47:11-20:47:23): ok in all five projects (shared 1.7 s, android 0.9 s, desktop 3.7 s,
ios 2.6 s, web 1.5 s); `propagate` ok in 5.6 s. The commit gate accepted all five commits.

**Behaviour** (read-only, through `kmp-mcp` servers after the run, plus the same checks as the v1/v2 comparison):

| Check | Result |
|---|---|
| `smoke_web` browser | ok, `getOsVersion() = Unknown` |
| `smoke_web` node | ok, `getOsVersion() = Node (darwin)` |
| `smoke_desktop` | ok, `getOsVersion() = Mac OS X 26.0.1` |
| `exported_api(swift)` | `getOsVersion()` on `SystemInfo` (`shared.h:174`) |
| `exported_api(js)` | `export declare function getOsVersion(): string` (`.d.ts:5`) |
| Used on the four screens | `MainActivity.kt:31`, `Main.java:18`, `ContentView.swift:18`, `app.js:1,10` + `index.html` (`kmp_os`) |

**Commits** (one per repository on `bench/os-version`, on top of the start commit, all five clones clean afterwards):

| Repo | Commit | Files |
|---|---|---|
| shared | `ffed3ab` | 7: `OsVersion.kt` (new), `SystemInfo.kt`, `SystemInfoFacade.kt`, `Platform.{android,ios,jvm,js}.kt` |
| ios | `72f7d3b` | 7: `ContentView.swift`, `.shared-rev`, `shared.xcframework` (2 binaries, 2 headers, `Info.plist`) |
| android | `62f6eee` | `MainActivity.kt` |
| desktop | `aca55c6` | `Main.java` |
| web | `89d8df0` | `app.js`, `index.html` |

No stray files: each commit's file list equals the agent's reported `files_changed` (plus the propagation artifacts in
ios), checked by the pipeline against git status. The ios message ends with the shared revision line, as in v2:
"XCFramework built from shared rev 63a557a8… (shared ffed3ab)", and `.shared-rev` holds the same revision.

## Diff against v2 (same start commits)

**Identical to v2:** android (`MainActivity.kt`, same 4 added and 2 removed lines), desktop (`Main.java`), web
(`app.js`, `index.html`) and the ios `ContentView.swift` line. The shared public API is the same: `SystemInfo.getOsVersion()`
on all targets, the JS export `getOsVersion()`, an `internal expect fun platformOsVersion()` with one actual per
platform, `getInfo()` unchanged.

**Differences that matter** (all in shared; none changes the contract):
- Node: v3 returns `Node (darwin)` (`process.platform`, as v1 did); v2 returned `Node v18.20.8` (`process.version`).
- Browser: v3 returns the OS parsed from the user agent (`iOS 17.2`, `Android 14`, `Windows NT 10.0`, `Mac OS X 10.15.7`,
  `CrOS`, `Linux`) and `Unknown` otherwise; v2 returned `Windows 10.0`, `iOS 17.2`, `macOS 10.15.7`, `ChromeOS`, `Linux`
  and `Browser (unknown OS)` when there is no user agent.
- Android: v3 does not guard a blank `Build.VERSION.RELEASE` (v2 falls back to `unknown`).
- JVM: v3 trims `"<os.name> <os.version>"` (can be just the name); v2 substitutes `unknown OS` / `unknown version` for missing parts.
- JS: v3 wraps the whole actual in `try/catch` returning `Unknown`; v2 checks for null explicitly.

**Only wording or formatting:** KDoc and comment text, the examples in them (iOS 17.2 against 18.2, etc.), the name of
the helper functions and regex constants.

**Extra or missing files:** none in shared, android, desktop or web. ios has one extra modified file in v3,
`shared.xcframework/Info.plist`, whose only change is the order of its two library entries (an ordering change; the cause was not investigated); the binaries and headers differ from v2's only because the shared sources differ.

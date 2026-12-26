# Benchmark: v1 vs v2 vs v3 on the OS-version task

Task (identical in all three): "Add the OS version to the contract and display it on all four screens."
All three started from the same five commits (shared `a031942`, android `b732ba3`, ios `23532b4`, desktop `bc57073`,
web `2244465`) and ran once. v1 = Claude Code agents with Bash + hooks, v2 = the same team through one MCP server,
v3 = this repository: the orchestrator is Python code on the Claude Agent SDK, the LLM only plans and edits, and each
agent has its own `kmp-mcp --role` server.

**v3 was measured on commit `01413e0`.** Later commits moved the MCP server into this repository, added robustness
fixes and removed two conflicting lines from the agent prompts; none of them changes the steps of a run without failures.
Data: `runs/20261220-102654/run.json` and `report.json`, branch `bench/os-version-2` in the five clones.

**The v3 run's environment.** `~/.gradle/caches` had been deleted by something outside this repository (cause not found; an
earlier attempt, `runs/excluded/20261220-100545`, stopped as `blocked` because Gradle's cache was gone and is excluded).
The caches were rebuilt online with `kmp-mcp build-all --root . --propagate` (`~/.gradle/caches` is now 2.4 GB, `modules-2`
789 MB), the clones were reset to the start commits and propagated again, and the Gradle daemons were warmed. So the caches
were warm, but rebuilt that day.

## Comparison

v1/v2 figures are copied from the earlier v1/v2 comparison (Phase C of session `1c86ea9e`); v3 figures come from
`runs/20261220-102654/report.json`.

| | v1 (Bash + hooks) | v2 (MCP) | v3 (Agent SDK) |
|---|---|---|---|
| **Wall time** (task to final outcome) | 6:17 | 5:32 | **4:06** (246 s) |
| Build time inside the run (propagate + build_all) | 6.5 s + 16.9 s | 6.3 s + 14.0 s | 6.6 s + 12.2 s |
| **Total cost** | $1.387 | $1.167 | **$0.700** (SDK says $0.702) |
| Coordination cost (v1/v2: orchestrator LLM; v3: planner) | $0.927 | $0.787 | $0.316 |
| Coordination share of the cost | 66.9% | 67.5% | 45.1% (the code-driven steps cost 0 tokens) |
| shared agent | $0.350 (24 calls) | $0.275 (23 calls) | $0.286 (24 calls, 26 turns) |
| android agent | $0.055 (7 calls) | $0.057 (9 calls) | $0.057 (8 calls, 10 turns) |
| ios agent | $0.048 (7 calls) | $0.041 (5 calls) | $0.036 (4 calls, 6 turns) |
| web agent (Haiku) | $0.004 (10 calls) | $0.004 (10 calls) | $0.003 (9 calls, 12 turns) |
| desktop agent (Haiku) | $0.003 (5 calls) | $0.003 (7 calls) | $0.002 (7 calls, 9 turns) |
| Coordinator calls | 59 | 53 | 18 (planner; 20 turns) |
| Total tool calls | 112 | 107 | 70 |
| Total turns | not recorded | not recorded | 83 |
| Tokens in / out | 128 / 27.7k | 104 / 23.0k | 10.0k / 18.2k |
| Tokens cache write / read | 141.1k / 1.453M | 137.9k / 0.989M | 76.3k / 269k |
| Retries (tasks returned to an agent) | 0 | 0 | 0 |
| Denials | 6 (Bash whitelist) | 0 | 0 |
| Agent runs | 6 | 6 | 6 (planner + 5 agents) |
| Own verification afterwards | build and smokes green | build and smokes green | build and smokes green (below) |

v3 against v2: cost -40.0%, wall time -25.9%. Against v1: cost -49.5%, wall time -34.7%. (Computed from the unrounded
figures: v1 377 s and $1.387, v2 332 s and $1.167, v3 246.1 s and $0.7003.)

### Caveats
- **One run per version.** A guideline, not a benchmark: no spread is known for any of the three. The clones were reset and
  re-propagated before the v3 run, and the Gradle daemons and the iOS derived data were warm, as v2's were.
- **The share is not the same quantity.** In v1/v2 the "orchestrator share" is the cost of the main-session LLM, which also
  read files, verified reports and committed. In v3 the orchestrator is code (0 tokens); the planner only plans, and
  verification, propagate, build and commit are code. The planner's 45.1% is the v3 analogue, not a like-for-like
  win over 66.9% / 67.5%. The smaller absolute cost ($0.316 against $0.787 / $0.927) is the comparable part.
- **Cache lifetime.** Every v3 cache write was a 1-hour write (SDK default). In v1/v2 the sub-agents' writes were 5-minute
  (the orchestrator's 1-hour). The same table of prices was applied, per lifetime. Priced entirely at the 5-minute
  rate, v3 would cost about $0.55.
- **Haiku pricing.** No 1-hour cache write price for Haiku was given; v3's Haiku writes (9.2k and 7.7k tokens for web and
  desktop) were priced at the 5-minute rate. The SDK's own figures for the two Haiku agents are higher by $0.00127 in
  total, which is the whole gap between $0.700 and $0.702 (the SDK has its own price for those writes).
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

Run `runs/20261220-102654` on branch `bench/os-version-2`: committed, 5 commits, 0 retries, 0 denials, no sleep or clock-gap flag in the report (the run
record has the awake-clock readings), all five agent reports verified `ok` by the pipeline.

**Build** (`build_all` of the run, 10:30:42-10:30:54): ok in all five projects (shared 1.9 s, android 0.9 s, desktop 3.7 s,
ios 2.6 s, web 1.7 s); `propagate` ok in 6.5 s. The commit gate accepted all five commits.

**Behaviour** (read-only, through `kmp-mcp` servers after the run, plus the same checks as the v1/v2 comparison):

| Check | Result |
|---|---|
| `smoke_web` browser | ok, `getOsVersion() = Unknown` |
| `smoke_web` node | ok, `getOsVersion() = Node v18.20.8` |
| `smoke_desktop` | ok, `getOsVersion() = Mac OS X 26.0.1` |
| `exported_api(swift)` | `getOsVersion()` on `SystemInfo` (`shared.h:174`) |
| `exported_api(js)` | `export declare function getOsVersion(): string` (`.d.ts:5`) |
| Used on the four screens | `MainActivity.kt:31`, `Main.java:18`, `ContentView.swift:18`, `app.js:1,10` + `index.html` (`kmp_os`) |

**Commits** (one per repository on `bench/os-version-2`, on top of the start commit, author = committer, all five clones
clean afterwards, dated 10:30:56-10:31:00):

| Repo | Commit | Files |
|---|---|---|
| shared | `3590804` | 7: `OsVersion.kt` (new), `SystemInfo.kt`, `SystemInfoFacade.kt`, `Platform.{android,ios,jvm,js}.kt` |
| ios | `735a6d6` | 7: `ContentView.swift`, `.shared-rev`, `shared.xcframework` (2 binaries, 2 headers, `Info.plist`) |
| android | `34110a5` | `MainActivity.kt` |
| desktop | `f8e90cb` | `Main.java` |
| web | `8432310` | `app.js`, `index.html` |

No stray files: each file list equals the agent's reported `files_changed` (plus the propagation artifacts in ios). The
ios message ends with "XCFramework built from shared rev ec05f18c… (shared 3590804)", and `.shared-rev` holds the same
revision.

## Diff against v2 (same start commits)

**Identical to v2:** android (`MainActivity.kt`), desktop (`Main.java`), web (`app.js`, `index.html`) and the ios
`ContentView.swift` are byte-identical to v2's files. The shared public API is the same: `SystemInfo.getOsVersion()`
on all targets, the JS export `getOsVersion()`, an `internal expect fun platformOsVersion()` with one actual per
platform, `getInfo()` unchanged.

**Differences that matter** (all in shared; none changes the contract):
- Node: both return `Node <process.version>`; when `process.version` is missing v3 returns `Node`, v2 `Node (unknown version)`.
- Browser: v3 returns the OS parsed from the user agent (`Windows NT 10.0`, `iOS 17.2`, `Mac OS X 10.15.7`, `Android 14`,
  `ChromeOS <version>` or `ChromeOS`, `Linux`) and `Unknown` otherwise; v2 returned `Windows 10.0`, `iOS 17.2`,
  `macOS 10.15.7`, `Android 14`, `ChromeOS`, `Linux` and `Browser (unknown OS)` when nothing matches.
- Android: v3 returns `API <n>` when `Build.VERSION.RELEASE` is blank; v2 returns `Android unknown (API <n>)`.
- JVM: v3 trims `"<os.name> <os.version>"` (can be just the name); v2 substitutes `unknown OS` / `unknown version` for missing parts.
- JS: v3 wraps the whole actual in `try/catch` returning `Unknown`; v2 checks for null explicitly.

**Only wording or formatting:** KDoc and comment text, the examples in them, the names of the helper functions and regex
constants.

**Extra or missing files:** none in shared, android, desktop or web. ios has one extra modified file in v3,
`shared.xcframework/Info.plist`, whose only change is the order of its two library entries (the cause was not investigated);
the binaries have the same sizes as v2's, and each header gains one line. The `.shared-rev` differs because the shared
sources differ.

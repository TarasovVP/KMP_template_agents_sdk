# Benchmark: v1 vs v2 vs v3 on the OS-version task

Task (identical in all three): "Add the OS version to the contract and display it on all four screens."
All three started from the same five commits (shared `a031942`, android `b732ba3`, ios `23532b4`, desktop `bc57073`,
web `2244465`). v1 and v2 ran once; v3 ran twice. v1 = Claude Code agents with Bash + hooks, v2 = the same team through
one MCP server, v3 = this repository: the orchestrator is Python code on the Claude Agent SDK, the LLM only plans and
edits, and each agent has its own `kmp-mcp --role` server.

There are two v3 runs, both with the same task, start commits and machine:

| | measured run | control run |
|---|---|---|
| Record | `runs/20261219-204354` | `runs/20261220-102654` |
| Code | commit `af0cb35` | final code, commit `01413e0` |
| Branch in the clones | `bench/os-version` | `bench/os-version-2` |
| Environment | after three excluded attempts; clones re-propagated; Gradle daemons warm | after a Gradle cache rebuild (below) and one more excluded attempt; clones re-propagated; Gradle daemons warm |

**The measured run used the code of commit `af0cb35`** ("Check ignored build outputs and flag sleep gaps"). The
commits after it are robustness fixes made after a code review, and the control run is the check that they did not change
the result: path guard against case variants of `.git`, committing only verified changes,
partial commits in the outcome, one change baseline per agent per run, agent timeouts / a cost cap / a planner turn limit,
a run lock and recorded crashes, refusing a detached HEAD, a sleep clock, stricter build and commit failure handling,
a report that survives partial records, contract tests against the real commit gate, and documentation. The ones that can
change what a normal run does are the planner's turn limit (60; it used 21 turns in the measured run, 20 in the control
run), the cost caps (5 USD per agent run; the largest agent run cost $0.33), the rule that iOS propagation artifacts
are committed only when shared changed (it did in both runs), and the reworded Feedback and iOS sections of the agent
prompts (`files_changed` lists every changed file since the task started). Their effect on the result cannot be separated from
run-to-run variation with one control run.

**The control run's environment.** Between the preparation and the control run, `~/.gradle/caches` was deleted by something
outside this repository (cause not found; an earlier attempt, `runs/excluded/20261220-100545`, stopped as `blocked`
because Gradle's cache was gone). The caches were rebuilt online with `kmp-mcp build-all --root . --propagate` before the
control run (`~/.gradle/caches` is now 2.4 GB, `modules-2` 789 MB), the clones were reset to the start commits and
propagated again. So the control run's Gradle caches were warm, but rebuilt that day, not carried over from earlier runs.

## Comparison

v1/v2 figures are copied from the earlier v1/v2 comparison (Phase C of session `1c86ea9e`); v3 figures come from
`runs/20261219-204354/report.json` (measured) and `runs/20261220-102654/report.json` (control).

| | v1 (Bash + hooks) | v2 (MCP) | v3 measured (`af0cb35`) | v3 control (`01413e0`) |
|---|---|---|---|---|
| **Wall time** (task to final outcome) | 6:17 | 5:32 | **3:35** (215 s) | **4:06** (246 s) |
| Build time inside the run (propagate + build_all) | 6.5 s + 16.9 s | 6.3 s + 14.0 s | 5.6 s + 11.7 s | 6.6 s + 12.2 s |
| **Total cost** | $1.387 | $1.167 | **$0.665** (SDK says $0.666) | **$0.700** (SDK says $0.702) |
| Coordination cost (v1/v2: orchestrator LLM; v3: planner) | $0.927 | $0.787 | $0.331 | $0.316 |
| Coordination share of the cost | 66.9% | 67.5% | 49.7% (the code-driven steps cost 0 tokens) | 45.1% |
| shared agent | $0.350 (24 calls) | $0.275 (23 calls) | $0.271 (23 calls, 25 turns) | $0.286 (24 calls, 26 turns) |
| android agent | $0.055 (7 calls) | $0.057 (9 calls) | $0.041 (8 calls, 10 turns) | $0.057 (8 calls, 10 turns) |
| ios agent | $0.048 (7 calls) | $0.041 (5 calls) | $0.019 (4 calls, 6 turns) | $0.036 (4 calls, 6 turns) |
| web agent (Haiku) | $0.004 (10 calls) | $0.004 (10 calls) | $0.002 (9 calls, 11 turns) | $0.003 (9 calls, 12 turns) |
| desktop agent (Haiku) | $0.003 (5 calls) | $0.003 (7 calls) | $0.002 (7 calls, 9 turns) | $0.002 (7 calls, 9 turns) |
| Coordinator calls | 59 | 53 | 19 (planner; 21 turns) | 18 (planner; 20 turns) |
| Total tool calls | 112 | 107 | 70 | 70 |
| Total turns | not recorded | not recorded | 82 | 83 |
| Tokens in / out | 128 / 27.7k | 104 / 23.0k | 9.9k / 17.3k | 10.0k / 18.2k |
| Tokens cache write / read | 141.1k / 1.453M | 137.9k / 0.989M | 59.2k / 269k | 76.3k / 269k |
| Retries (tasks returned to an agent) | 0 | 0 | 0 | 0 |
| Denials | 6 (Bash whitelist) | 0 | 0 | 0 |
| Agent runs | 6 | 6 | 6 (planner + 5 agents) | 6 (planner + 5 agents) |
| Own verification afterwards | build and smokes green | build and smokes green | build and smokes green (below) | build and smokes green (below) |

Percentages are computed from the unrounded figures (v1 377 s and $1.387, v2 332 s and $1.167):

| v3 against | cost, measured | cost, control | wall time, measured | wall time, control |
|---|---|---|---|---|
| v2 | -43.0% | -40.0% | -35.2% | -25.9% |
| v1 | -52.0% | -49.5% | -43.0% | -34.7% |

So v3 is 40-43% cheaper than v2 and 49-52% cheaper than v1, and 26-35% faster than v2 and 35-43% faster than v1 on these
two runs. The control run was 14% slower (+31 s, of which the shared agent +30 s) and 5% more expensive (+$0.035) than the
measured run. The agents' own cost shifted too: android $0.041 to $0.057, ios $0.019 to $0.036 (more cache-write tokens:
9.9k and 6.7k against 5.8k and 2.4k), planner $0.331 to $0.316. Two runs show a spread, not a distribution.

### Caveats
- **One run each of v1 and v2, two of v3.** A guideline, not a benchmark; the v3 figures are a range of two runs, and v1
  and v2 have no spread at all. The measured run was the fourth attempt in its environment: three earlier attempts (one
  interrupted, one stopped at the dirty-start check, one refused by the commit gate) are excluded (`runs/excluded/`); the
  clones were reset and re-propagated before it, Gradle daemons and the iOS derived data were warm, as v2's were. The
  control run was the second attempt of its own: the first stopped as `blocked` because of the deleted Gradle cache
  (excluded, with its record).
- **The share is not the same quantity.** In v1/v2 the "orchestrator share" is the cost of the main-session LLM, which also
  read files, verified reports and committed. In v3 the orchestrator is code (0 tokens); the planner only plans, and
  verification, propagate, build and commit are code. The planner's 49.7% is the v3 analogue, not a like-for-like
  win over 66.9% / 67.5%. The smaller absolute cost ($0.331 against $0.787 / $0.927) is the comparable part.
- **Cache lifetime.** Every v3 cache write was a 1-hour write (SDK default). In v1/v2 the sub-agents' writes were 5-minute
  (the orchestrator's 1-hour). The same table of prices was applied, per lifetime. Priced entirely at the 5-minute
  rate, v3 would cost about $0.53 (measured) and about $0.55 (control).
- **Haiku pricing.** No 1-hour cache write price for Haiku was given; v3's Haiku writes (measured: 4.5k and 4.2k tokens for
  web and desktop; control: 9.2k and 7.7k) were priced at the 5-minute rate. The SDK's own figures for the two Haiku agents are
  higher by $0.00065 (measured) and $0.00127 (control), which is the whole gap between $0.665 and $0.666, and between
  $0.700 and $0.702 (the SDK has its own price for those writes).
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

## Verification of the v3 result (measured run)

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

## Verification of the control run

Run `runs/20261220-102654`: committed, 5 commits, 0 retries, 0 denials, no sleep or clock-gap flag in the report (the run
record has the awake-clock readings), all five agent reports verified `ok` by the pipeline.

**Build** (`build_all` of the run, 10:30:42-10:30:54): ok in all five projects (shared 1.9 s, android 0.9 s, desktop 3.7 s,
ios 2.6 s, web 1.7 s); `propagate` ok in 6.5 s. The commit gate accepted all five commits.

**Behaviour** (the same read-only checks, through `kmp-mcp` servers after the run):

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
revision. The message of the five commits is the plan's one message.

**Against the measured run** (`bench/os-version` and `bench/os-version-2`): the android, desktop, web and ios `ContentView.swift`
commits are **byte-identical**. The ios commit differs only in `.shared-rev` (a different shared source gives a different
revision) and the two `shared` binaries (same size, different bytes). The shared commit differs in 5 of its 7 files
(40 insertions, 32 deletions between them), and both implement the same public API (`SystemInfo.getOsVersion()`, the JS
export `getOsVersion()`, an `internal expect fun platformOsVersion()` with one actual per platform, `getInfo()` unchanged).
What differs in behaviour:
- Node: control returns `Node v18.20.8` (`process.version`, as v2 did); measured returned `Node (darwin)` (`process.platform`, as v1).
- Browser: control checks Windows, then iOS, then macOS, then Android, and also returns `ChromeOS <version>` when there is one;
  measured returned plain `CrOS`, `Mac OS X` or `Android` when the version did not parse.
- Android: control falls back to `API <n>` when `Build.VERSION.RELEASE` is blank; measured printed `Android  (API n)`.
- JVM, iOS: the same value; only the comment, a KDoc example and the `unknown OS` text differ.

It does not matter for the benchmark: the contract is identical, the screens are identical, both pass every smoke, and the
differences are in the wording of values on platforms the smokes do not reach (Android and iOS were built but not run on a device).

## Diff against v2 (same start commits), measured run

(For the control run the same holds for android, desktop, web and `ContentView.swift`, since they are byte-identical to the
measured run's; its shared code differs from v2 in the places listed above.)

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

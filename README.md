# kmp-agents-sdk

Version 3 of the KMP agent team: the orchestrator is plain Python on the Claude Agent SDK. The LLM is used only for
planning and for code edits by the shared and platform agents; each agent gets its own `kmp-mcp` server started with its
own `--role`, so the server enforces permissions.

Earlier versions: v1 `KMP_template_agents` (Bash + hooks), v2 `KMP_template_agents_mcp` (one MCP server for the team).

**Work in progress.** Only the skeleton exists: `kmp-sdk run` prints "not implemented". The agent instructions are in
`prompts/`, each with a note on the v2 file it came from.

## Install

```
git clone <this repository> ~/kmp-agents-sdk
cd ~/kmp-agents-sdk
uv sync
scripts/clone-projects.sh                  # add --bench-start to check out the benchmark start commits
npm --prefix KMP_template_web install --ignore-scripts
```

`clone-projects.sh` clones the five project repositories (`KMP_template_{shared,android,ios,desktop,web}`) inside this
directory and skips the ones that exist. They are not tracked (see `.gitignore`). The Android SDK is found through
`ANDROID_HOME` (or `local.properties` in the shared and Android projects).

```
uv run kmp-sdk agent web "<task>"          # one agent
uv run kmp-sdk run "<task>" --dry-run     # the plan only
uv run kmp-sdk run "<task>" [--sequential] # the whole pipeline (edits the clones, commits on a green build)
```

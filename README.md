# kmp-agents-sdk

Version 3 of the KMP agent team: the orchestrator is plain Python on the Claude Agent SDK. The LLM is used only for
planning and for code edits by the shared and platform agents; each agent gets its own `kmp-mcp` server started with its
own `--role`, so the server enforces permissions.

Earlier versions: v1 `KMP_template_agents` (Bash + hooks), v2 `KMP_template_agents_mcp` (one MCP server for the team).

**Work in progress.** Only the skeleton exists: `kmp-sdk run` prints "not implemented". The agent instructions are in
`prompts/`, each with a note on the v2 file it came from.

The five project clones (`KMP_template_{shared,android,ios,desktop,web}`) live inside this directory and are not tracked.
Clone them from `github.com/TarasovVP/` as in v2's `scripts/clone-projects.sh` and check out the benchmark start commits.

```
uv sync
uv run kmp-sdk run
```

import asyncio
import os
from pathlib import Path

import pytest
from kmp_mcp import policy

from kmp_sdk import agents, config
from kmp_sdk.reports import REPORT_SCHEMA, AgentReport, ReportError

ROOT = config.ROOT


def test_clone_dirs_match_policy():
    for role in config.AGENT_ROLES:
        assert config.CLONE_DIRS[role] == policy.REPO_DIRS[role]
        assert role in policy.ROLES


@pytest.mark.parametrize("role", config.AGENT_ROLES)
def test_mcp_tools_equal_policy(role):
    options = agents.build_options(role)
    mcp = [t for t in options.allowed_tools if t.startswith("mcp__")]
    assert sorted(mcp) == sorted(f"mcp__kmp__{t}" for t in policy.tools_for(role))
    server = options.mcp_servers["kmp"]
    assert server["args"] == ["serve", "--role", role, "--root", str(ROOT)]
    assert options.strict_mcp_config


@pytest.mark.parametrize("role", config.AGENT_ROLES)
def test_no_forbidden_builtins(role):
    options = agents.build_options(role)
    assert options.tools == ["Read", "Edit", "Write"]
    builtin_allowed = {t for t in options.allowed_tools if not t.startswith("mcp__")}
    assert builtin_allowed == {"Read", "Edit", "Write", "StructuredOutput"}
    for tool in ("Bash", "WebFetch", "WebSearch", "Task", "Agent"):
        assert tool not in options.tools and tool not in options.allowed_tools
        assert tool in options.disallowed_tools
    assert options.permission_mode == "dontAsk"
    assert options.setting_sources == []
    assert options.env["CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS"] == "0"
    assert options.cwd == str(ROOT / config.CLONE_DIRS[role])
    assert "mcp__kmp__commit" not in options.allowed_tools


def test_models_and_turns():
    assert config.MODELS == {"planner": "opus", "shared": "opus", "ios": "sonnet", "android": "sonnet",
                             "desktop": "haiku", "web": "haiku"}
    assert all(config.MAX_TURNS[r] == 40 for r in config.AGENT_ROLES)


def test_prompts_exist_and_have_no_provenance_comment():
    for role in (*config.AGENT_ROLES, "planner"):
        text = agents.system_prompt(role)
        assert text.strip() and "<!--" not in text


@pytest.fixture
def clones(tmp_path):
    for d in policy.REPO_DIRS.values():
        if d != ".":
            (tmp_path / d / ".git" / "hooks").mkdir(parents=True)
            (tmp_path / d / "src").mkdir()
    return tmp_path


def test_guard_allows_own_clone(clones):
    cwd = clones / "KMP_template_web"
    assert agents.check_write("web", str(cwd / "src/app.js"), cwd, clones) is None
    assert agents.check_write("web", "src/new.js", cwd, clones) is None


def test_guard_denies_other_clone_harness_and_git(clones):
    cwd = clones / "KMP_template_web"
    assert agents.check_write("web", str(clones / "KMP_template_android/src/x.kt"), cwd, clones)
    assert agents.check_write("web", "../KMP_template_android/src/x.kt", cwd, clones)
    assert agents.check_write("web", str(clones / "pyproject.toml"), cwd, clones)       # the harness repo
    assert agents.check_write("web", str(clones / "prompts/web.md"), cwd, clones)
    assert agents.check_write("web", ".git/hooks/pre-commit", cwd, clones)
    assert agents.check_write("web", str(cwd / ".git/config"), cwd, clones)
    assert agents.check_write("web", "", cwd, clones)


def test_guard_denies_symlink_escape(clones):
    cwd = clones / "KMP_template_web"
    os.symlink(clones / "KMP_template_android", cwd / "link")
    assert agents.check_write("web", "link/src/x.kt", cwd, clones)
    os.symlink(cwd / ".git", cwd / "gitlink")
    assert agents.check_write("web", "gitlink/config", cwd, clones)


def test_guard_hook_output(clones):
    guard = agents.make_path_guard("web", clones)
    cwd = str(clones / "KMP_template_web")
    ok = asyncio.run(guard({"tool_input": {"file_path": "src/a.js"}, "cwd": cwd}, "id", None))
    assert ok == {}
    bad = asyncio.run(guard({"tool_input": {"file_path": "../KMP_template_ios/a"}, "cwd": cwd}, "id", None))
    assert bad["hookSpecificOutput"]["permissionDecision"] == "deny"


VALID = {"status": "done", "summary": "ok", "files_changed": ["a.js"], "notes": []}


def test_report_accepts_valid():
    import json
    assert AgentReport.from_data(VALID).status == "done"
    assert AgentReport.from_json(json.dumps(VALID)).files_changed == ["a.js"]
    assert AgentReport.from_data({**VALID, "status": "blocked"}).status == "blocked"
    assert set(REPORT_SCHEMA["required"]) == set(VALID)


@pytest.mark.parametrize("bad", [
    "not json", "[]", "null", "{}",
    {**VALID, "status": "partial"},
    {**VALID, "summary": " "},
    {**VALID, "files_changed": "a.js"},
    {**VALID, "notes": [1]},
    {**VALID, "extra": 1},
    {k: v for k, v in VALID.items() if k != "notes"},
])
def test_report_rejects_invalid(bad):
    with pytest.raises(ReportError):
        AgentReport.from_json(bad) if isinstance(bad, str) else AgentReport.from_data(bad)


@pytest.mark.parametrize("name", [".GIT/config", ".Git/hooks/pre-commit", "sub/.gIt/config", ".git/config", "a/.GIT"])
def test_guard_denies_case_variants_of_git(clones, name):
    cwd = clones / "KMP_template_web"
    assert agents.check_write("web", name, cwd, clones)
    assert agents.check_write("web", str(cwd / name), cwd, clones)


def test_guard_denies_the_real_git_directory_under_another_spelling(clones):
    # on a case-insensitive volume the filesystem itself says .GIT is .git; skipped elsewhere
    cwd = clones / "KMP_template_web"
    if not (cwd / ".GIT").exists():
        pytest.skip("case-sensitive filesystem")
    assert agents.check_write("web", ".GIT/config", cwd, clones)


def test_guard_still_allows_names_that_only_contain_git(clones):
    cwd = clones / "KMP_template_web"
    for name in (".gitignore", ".github/workflows/x.yml", "src/digit.js", "gitlab/a.txt", ".gitattributes"):
        assert agents.check_write("web", name, cwd, clones) is None, name


@pytest.mark.parametrize("role", config.AGENT_ROLES)
def test_every_write_tool_is_guarded_and_forbidden_or_absent(role):
    options = agents.build_options(role)
    matcher = options.hooks["PreToolUse"][0].matcher
    assert set(matcher.split("|")) == {"Edit", "Write", "MultiEdit", "NotebookEdit"}
    assert options.hooks["PreToolUse"][0].on_failure == "block"
    for tool in ("MultiEdit", "NotebookEdit"):
        assert tool in options.disallowed_tools and tool not in options.tools and tool not in options.allowed_tools


def test_planner_has_a_turn_limit_and_every_run_a_budget_cap():
    assert config.MAX_TURNS["planner"] is not None
    for role in ("planner", *config.AGENT_ROLES):
        assert agents.build_options(role).max_budget_usd == config.DEFAULT_BUDGET_USD


def test_limits_can_be_overridden_and_bad_values_are_refused(monkeypatch):
    assert config.timeout_s("planner") == 900 and config.timeout_s("web") == 3600
    monkeypatch.setenv("KMP_SDK_PLANNER_TIMEOUT_S", "30")
    monkeypatch.setenv("KMP_SDK_AGENT_TIMEOUT_S", "120.5")
    monkeypatch.setenv("KMP_SDK_MAX_BUDGET_USD", "1.25")
    assert config.timeout_s("planner") == 30 and config.timeout_s("ios") == 120.5
    assert agents.build_options("web").max_budget_usd == 1.25
    for bad in ("abc", "0", "-3"):
        monkeypatch.setenv("KMP_SDK_AGENT_TIMEOUT_S", bad)
        with pytest.raises(ValueError):
            config.timeout_s("web")


def test_a_hung_agent_run_is_cancelled_and_logged(monkeypatch, tmp_path):
    cancelled = []

    async def hangs(prompt, options):
        try:
            await asyncio.sleep(60)
            yield None
        finally:
            cancelled.append(True)
    monkeypatch.setattr(agents, "query", hangs)
    with pytest.raises(agents.AgentTimeout, match="did not finish within"):
        asyncio.run(agents.run_agent("web", "task", tmp_path, tmp_path / "logs", timeout_s=0.1))
    assert cancelled == [True]                      # the generator (and so the CLI process) was closed
    log = (next((tmp_path / "logs").glob("*-web.jsonl"))).read_text()
    assert '"timeout": true' in log and '"max_budget_usd"' in log


def test_budget_exhaustion_is_its_own_error():
    from claude_agent_sdk import ResultMessage
    result = ResultMessage(subtype="error_max_budget_usd", duration_ms=1, duration_api_ms=1, is_error=True, num_turns=3,
                           session_id="s", errors=["budget"])
    with pytest.raises(agents.AgentBudgetExceeded):
        agents.report_from_result(result, "web")


def test_the_server_command_is_next_to_the_running_python_not_a_fixed_venv_path(monkeypatch):
    import importlib
    import sys
    from pathlib import Path
    assert config.KMP_MCP == Path(sys.executable).parent / "kmp-mcp" and config.KMP_MCP.exists()
    assert agents.mcp_server("web")["command"] == str(config.KMP_MCP)
    monkeypatch.setattr(sys, "executable", "/elsewhere/env/bin/python")
    try:
        assert importlib.reload(config).KMP_MCP == Path("/elsewhere/env/bin/kmp-mcp")      # any venv location
    finally:
        monkeypatch.undo()
        importlib.reload(config)
    assert config.KMP_MCP.exists()

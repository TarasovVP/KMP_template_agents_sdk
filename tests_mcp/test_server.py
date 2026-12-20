import json

import anyio
import pytest
from mcp.client import Client

from kmp_mcp import cli, policy
from kmp_mcp.core import Harness
from kmp_mcp.server import build_server
from test_core import FAIL, OK, fake_plan


def session(root, role, *calls):
    """Connect an in-memory client; return the tool names and the result of each (name, arguments) call."""
    async def run():
        async with Client(build_server(root, role)) as client:
            tools = (await client.list_tools()).tools
            return tools, [await client.call_tool(name, arguments) for name, arguments in calls]
    return anyio.run(run)


def text(result):
    return result.content[0].text


def denials(root):
    log = root / "logs" / "hook-denials.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.mark.parametrize("role", policy.ROLES)
def test_a_role_sees_only_its_tools(root, role):
    tools, _ = session(root, role)
    assert sorted(t.name for t in tools) == sorted(policy.tools_for(role))
    assert all(t.description for t in tools)


def test_all_serves_every_tool_and_any_repository(root):
    tools, [status] = session(root, "all", ("git_status", {"repo": "web"}))
    assert sorted(t.name for t in tools) == sorted(policy.tools_for("all"))
    assert not status.is_error


def test_a_refusal_of_the_shared_server_does_not_guess_who_called(root):
    _, [result] = session(root, "all", ("search", {"pattern": "x", "path": "/etc"}))
    assert result.is_error and "NOT_DONE" in text(result) and "tell the user" in text(result)
    [entry] = denials(root)
    assert entry["agent_type"] == "unknown" and entry["scope"] == "all"


def test_arguments_are_enums(root):
    tools, _ = session(root, "shared")
    schema = {t.name: t.input_schema["properties"] for t in tools}
    assert schema["build_shared"]["task"]["enum"] == ["assemble", "xcframework", "js"]
    assert schema["smoke_web"]["mode"]["enum"] == ["browser", "node"]
    assert schema["git_diff"]["repo"]["enum"] == list(policy.REPO_DIRS)
    assert schema["exported_api"]["platform"]["enum"] == ["swift", "js"]


def test_calls(root):
    _, [status, found] = session(root, "ios", ("git_status", {"repo": "ios"}),
                                 ("search", {"pattern": "ios", "path": "KMP_template_ios"}))
    assert not status.is_error and "##" in text(status)
    assert found.structured_content["matches"][0]["file"] == "KMP_template_ios/file.txt"


@pytest.mark.parametrize("tool,arguments,reason", [
    ("build_android", {"target": "assemble"}, "no tool"),
    ("git_status", {"repo": "web"}, "own repository"),
    ("git_diff", {"repo": "nope"}, "invalid arguments"),
    ("search", {"pattern": "x", "path": "/etc"}, "outside the harness root"),
])
def test_every_refusal_is_logged_and_says_what_to_do(root, tool, arguments, reason):
    _, [result] = session(root, "ios", (tool, arguments))
    assert result.is_error
    assert text(result).startswith("DENIED:") and reason in text(result) and "NOT_DONE" in text(result)
    [entry] = denials(root)
    assert entry["tool_name"] == tool and entry["agent_type"] == "ios-agent" and entry["source"] == "mcp"


def test_ordinary_errors_reach_the_model_and_are_not_denials(root):
    _, [bad, missing] = session(root, "ios", ("search", {"pattern": "(", "path": "."}),
                                ("exported_api", {"platform": "swift"}))
    assert bad.is_error and "invalid regex" in text(bad)
    assert missing.is_error and "propagate" in text(missing)
    assert denials(root) == []


def test_commit_gate_through_the_server(root):
    _, [result] = session(root, "orchestrator", ("commit", {"repo": "ios", "paths": ["file.txt"], "message": "m"}))
    assert not result.is_error and result.structured_content["error"] == "nothing to commit in these paths"
    (root / "KMP_template_ios" / "file.txt").write_text("changed\n")
    _, [refused] = session(root, "orchestrator", ("commit", {"repo": "ios", "paths": ["file.txt"], "message": "m"}))
    assert refused.is_error and "build_all" in text(refused) and "tell the user" in text(refused)


# --- CLI

def patch_builds(monkeypatch, **plan):
    monkeypatch.setattr(Harness, "build_plan", lambda self: fake_plan(**plan))
    monkeypatch.setattr(Harness, "propagate_stages", lambda self: [[OK]])


def test_build_all_table(root, monkeypatch, capsys):
    patch_builds(monkeypatch)
    assert cli.main(["build-all", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "==> shared" in out and "project    | result | time" in out
    assert "web        | ok     |" in out and f"logs: {root}/logs/" in out and "propagate" not in out


def test_build_all_table_red_with_propagate(root, monkeypatch, capsys):
    patch_builds(monkeypatch, ios=("ios", [[FAIL]], ["xcode"]))
    monkeypatch.setenv("KMP_AGENTS_ROOT", str(root))
    assert cli.main(["build-all", "--propagate"]) == 1
    out = capsys.readouterr().out
    assert "propagate  | ok" in out and "ios        | FAIL" in out and "    | /x/A.swift:3:1: error: boom" in out
    assert len(list((root / "logs").glob("2*"))) == 1


def test_no_root_is_an_error(monkeypatch):
    monkeypatch.delenv("KMP_AGENTS_ROOT", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["serve", "--role", "ios"])

import json
import os
import sys
import threading

import pytest

from kmp_mcp import core
from kmp_mcp.core import Denied, Harness
from conftest import git

PY = sys.executable
OK = [PY, "-c", "print('built')"]
FAIL = [PY, "-c", "import sys; print('/x/A.swift:3:1: error: boom'); sys.exit(1)"]


def fake_plan(**overrides):
    plan = {name: (name, [[OK]], ["xcode"]) for name in ("shared", "android", "desktop", "ios", "web")}
    return plan | overrides


@pytest.fixture
def harness(root, monkeypatch):
    h = Harness(root)
    monkeypatch.setattr(h, "build_plan", lambda: fake_plan())
    monkeypatch.setattr(h, "propagate_stages", lambda: [[OK]])
    return h


def green(harness):
    assert harness.propagate()["ok"]
    assert harness.build_all()["ok"]


def change(root, repo, text="changed\n"):
    (root / repo / "file.txt").write_text(text)


# --- runner

def test_build_result(harness):
    result = harness.run_build("ios", "ios", [[FAIL]], ["xcode"])
    assert result["ok"] is False
    assert result["errors"] == [{"file": "/x/A.swift", "line": 3, "message": "boom"}]
    assert result["tail"] == "/x/A.swift:3:1: error: boom"
    assert result["duration_s"] >= 0
    assert result["log_path"].startswith(str(harness.root / "logs"))


def test_successful_build_reports_no_errors_even_if_the_log_looks_like_one(harness):
    noisy = [PY, "-c", "print('/x/A.swift:3:1: error: not really')"]
    assert harness.run_build("ios", "ios", [[noisy]], ["xcode"])["errors"] == []


def test_later_stages_are_skipped_after_a_failure_but_a_stage_runs_fully(harness):
    def say(word, code=0):
        return [PY, "-c", f"print('{word}'); raise SystemExit({code})"]
    result = harness.run_build("web", "web", [[say("one", 1), say("two")], [say("three")]], ["npm"])
    assert result["tail"].split() == ["one", "two"]


def test_timeout_kills_the_command(harness, monkeypatch):
    monkeypatch.setattr(core, "TIMEOUT_S", 0.5)
    result = harness.run_build("ios", "ios", [[[PY, "-c", "import time; time.sleep(30)"]]], ["xcode"])
    assert not result["ok"] and "timed out" in result["tail"] and result["duration_s"] < 10


def test_missing_executable(harness):
    result = harness.run_build("ios", "ios", [[["no-such-tool"]]], ["xcode"])
    assert not result["ok"] and "no-such-tool" in result["tail"]


def test_commands_get_the_root_and_no_stdin(harness):
    probe = [PY, "-c", "import os, sys; print(os.environ['KMP_AGENTS_ROOT'], repr(sys.stdin.read()))"]
    assert harness.run_build("ios", "ios", [[probe]], [])["tail"] == f"{harness.root} ''"


def test_two_builds_in_the_same_second_keep_both_logs(harness):
    first = harness.run_build("ios", "ios", [[OK]], [])
    second = harness.run_build("ios", "ios", [[OK]], [])
    assert first["log_path"] != second["log_path"]


def test_build_all_runs_every_project_after_a_failure(harness, monkeypatch):
    monkeypatch.setattr(harness, "build_plan", lambda: fake_plan(shared=("shared", [[FAIL]], ["xcode"])))
    result = harness.build_all()
    assert result["ok"] is False
    assert [p["name"] for p in result["projects"]] == ["shared", "android", "desktop", "ios", "web"]
    assert [p["ok"] for p in result["projects"]] == [False, True, True, True, True]
    assert "boom" in result["projects"][0]["tail"] and "tail" not in result["projects"][1]


def test_real_commands_match_v1(root):
    plan = Harness(root).build_plan()
    assert plan["shared"][1] == [[["./gradlew", "--console=plain", "assemble"]]]
    assert plan["android"][1] == [[["./gradlew", "--console=plain", ":app:assembleDebug", ":app:testDebugUnitTest"]]]
    assert plan["desktop"][1][0] == [["mvn", "-B", "-o", "compile"]]
    ios = plan["ios"][1][0][0]
    assert ios[0] == "xcodebuild" and ios[-2:] == ["CODE_SIGNING_ALLOWED=NO", "build"] and "-quiet" not in ios
    assert ios[ios.index("-derivedDataPath") + 1] == str(root / ".build" / "ios-dd")
    assert plan["web"][1][0] == [["npm", "run", "build"]]
    assert [argv[-1] for argv in plan["web"][1][1]] == ["browser", "node"]
    assert "-quiet" in core.xcodebuild(root, quiet=True)


# --- git

def test_status_and_diff_of_own_repo_only(harness, root):
    change(root, "KMP_template_ios")
    assert "file.txt" in harness.git_status("ios", "ios")
    assert "+changed" in harness.git_diff("ios", "ios")
    for call in (harness.git_status, harness.git_diff):
        with pytest.raises(Denied):
            call("ios", "web")
        call("orchestrator", "web")
    with pytest.raises(Denied):
        harness.git_status("ios", "harness")


# --- commit

def test_commit_explicit_path(harness, root):
    change(root, "KMP_template_ios")
    green(harness)
    result = harness.commit("ios", ["file.txt"], "msg")
    assert result["ok"] and result["files"] == ["file.txt"]
    assert git(root / "KMP_template_ios", "log", "-1", "--format=%s %h").strip() == f"msg {result['commit']}"


def test_commit_leaves_other_staged_files_alone(harness, root):
    repo = root / "KMP_template_ios"
    (repo / "other.txt").write_text("x\n")
    git(repo, "add", "other.txt")
    change(root, "KMP_template_ios")
    green(harness)
    assert harness.commit("ios", ["file.txt"], "msg")["ok"]
    assert git(repo, "status", "--porcelain").strip() == "A  other.txt"


def test_commit_directory_with_new_and_deleted_files(harness, root):
    repo = root / "KMP_template_ios"
    (repo / "dir").mkdir()
    (repo / "dir" / "old").write_text("1\n")
    git(repo, "add", "dir/old")
    git(repo, "commit", "-qm", "dir")
    (repo / "dir" / "old").unlink()
    (repo / "dir" / "new").write_text("2\n")
    green(harness)
    assert sorted(harness.commit("ios", ["dir"], "msg")["files"]) == ["dir/new", "dir/old"]


@pytest.mark.parametrize("path", [
    ".", "", "-A", "*.txt", "file?.txt", ":/", "../KMP_template_web/file.txt", "/etc/hosts",
    "xcuserdata/a", "App.xcodeproj/xcuserdata/a", ".idea/x", "src/.idea/x",
])
def test_forbidden_paths(harness, path):
    green(harness)
    with pytest.raises(Denied):
        harness.commit("ios", [path], "msg")


@pytest.mark.parametrize("path", ["logs/x", "logs/2026/x.log", ".build/x", "xcuserdata/a", "docs/.idea/x"])
def test_forbidden_paths_in_the_harness_repository(harness, path):
    green(harness)
    with pytest.raises(Denied):
        harness.commit("harness", [path], "msg")


@pytest.mark.parametrize("repo, path", [("android", "app/src/main/java/logs/LogScreen.kt"),
                                        ("ios", "App/logs/Log.swift"), ("ios", "logs/Log.swift"),
                                        ("web", "src/.build/tool.js")])
def test_logs_and_build_are_ordinary_names_below_the_harness_root(harness, root, repo, path):
    file = root / harness.repo(repo).relative_to(root) / path
    file.parent.mkdir(parents=True)
    file.write_text("x\n")
    green(harness)
    result = harness.commit(repo, [path], "msg")
    assert result["ok"] and result["files"] == [path]


@pytest.mark.parametrize("path", ["docs/logs/notes.md", "kmp_mcp/.build/x.py"])
def test_nested_logs_and_build_pass_the_path_check_in_the_harness_too(harness, path):
    # (the harness .gitignore still keeps such directories out of git; the path check must not be what says no)
    assert harness._check_path("harness", path) == path


def test_directory_with_logs_inside_is_committable(harness, root):
    nested = root / "KMP_template_android" / "src" / "logs"
    nested.mkdir(parents=True)
    (nested / "LogScreen.kt").write_text("x\n")
    green(harness)
    assert harness.commit("android", ["src"], "msg")["files"] == ["src/logs/LogScreen.kt"]


def test_forbidden_file_inside_a_committed_directory(harness, root):
    nested = root / "KMP_template_ios" / "App" / "xcuserdata"
    nested.mkdir(parents=True)
    (nested / "state").write_text("x\n")
    green(harness)
    with pytest.raises(Denied, match="xcuserdata"):
        harness.commit("ios", ["App"], "msg")


def test_symlink_out_of_the_repo(harness, root):
    os.symlink("/tmp", root / "KMP_template_ios" / "out")
    green(harness)
    with pytest.raises(Denied):
        harness.commit("ios", ["out/x"], "msg")


@pytest.mark.parametrize("path", [".", "./", "sub/..", "KMP_template_web/.."])
def test_symlinked_project_directory_does_not_accept_its_root(harness, root, path):
    real = root / "elsewhere" / "web"
    real.parent.mkdir()
    (root / "KMP_template_web").rename(real)
    os.symlink(real, root / "KMP_template_web")
    (real / "other.txt").write_text("x\n")
    green(harness)
    with pytest.raises(Denied, match="repository root"):
        harness.commit("web", [path], "msg")
    assert git(real, "log", "--oneline").count("\n") == 1   # nothing was committed


def test_symlinked_project_directory_still_commits_explicit_files(harness, root):
    real = root / "elsewhere" / "web"
    real.parent.mkdir()
    (root / "KMP_template_web").rename(real)
    os.symlink(real, root / "KMP_template_web")
    change(root, "KMP_template_web")
    green(harness)
    assert harness.commit("web", ["file.txt"], "msg")["files"] == ["file.txt"]


def test_nothing_to_commit(harness):
    green(harness)
    assert harness.commit("ios", ["file.txt"], "msg")["ok"] is False


def plant(repo, tmp_path):
    """A hook and an fsmonitor command, as a compromised agent could leave in .git; they leave a marker when run."""
    marker = tmp_path / "ran"
    script = repo / ".git" / "planted.sh"
    script.write_text(f"#!/bin/sh\necho $0 >> {marker}\n")
    script.chmod(0o755)
    for hook in ("pre-commit", "commit-msg", "post-commit"):
        (repo / ".git" / "hooks" / hook).write_text(f"#!/bin/sh\necho {hook} >> {marker}\n")
        (repo / ".git" / "hooks" / hook).chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(script))
    return marker


def test_planted_hooks_and_fsmonitor_do_not_run(harness, root, tmp_path):
    repo = root / "KMP_template_ios"
    marker = plant(repo, tmp_path)
    git(repo, "config", "core.hooksPath", str(repo / ".git" / "hooks"))
    change(root, "KMP_template_ios")
    harness.git_status("ios", "ios")
    harness.git_diff("ios", "ios")
    green(harness)
    assert harness.commit("ios", ["file.txt"], "msg")["ok"]
    assert not marker.exists(), marker.read_text()


def test_scripts_run_with_git_neutralised(harness, root, tmp_path):
    repo = root / "KMP_template_ios"
    marker = plant(repo, tmp_path)
    command = [PY, "-c", "import subprocess; subprocess.run(['git', 'status'], check=True)"]
    result = harness.run_build("x", "ios", [[command]], [])
    assert result["ok"] and not marker.exists()


def test_commit_passes_no_verify(harness, root, monkeypatch):
    change(root, "KMP_template_ios")
    green(harness)
    seen = []
    original = harness._git
    monkeypatch.setattr(harness, "_git", lambda repo, *a, **k: (seen.append(a), original(repo, *a, **k))[1])
    assert harness.commit("ios", ["file.txt"], "msg")["ok"]
    assert any(a[0] == "commit" and "--no-verify" in a for a in seen)


# --- commit gate

def refused(harness, match):
    with pytest.raises(Denied, match=match):
        harness.commit("ios", ["file.txt"], "msg")


def test_gate_needs_propagate_and_build_all(harness, root):
    change(root, "KMP_template_ios")
    refused(harness, "build_all")
    assert harness.build_all()["ok"]
    refused(harness, "propagate")


def test_gate_red_build(harness, root, monkeypatch):
    change(root, "KMP_template_ios")
    green(harness)
    monkeypatch.setattr(harness, "build_plan", lambda: fake_plan(web=("web", [[FAIL]], [])))
    harness.build_all()
    refused(harness, "build_all")


@pytest.mark.parametrize("edit", ["tracked", "untracked-new", "untracked-content", "commit-elsewhere", "staged"])
def test_gate_changed_after_green(harness, root, edit):
    change(root, "KMP_template_ios")
    web = root / "KMP_template_web"
    (web / "draft").write_text("1\n")
    green(harness)
    if edit == "tracked":
        change(root, "KMP_template_web")
    elif edit == "untracked-new":
        (web / "draft2").write_text("1\n")
    elif edit == "untracked-content":
        (web / "draft").write_text("2\n")
    elif edit == "staged":
        git(web, "add", "draft")
    else:
        git(web, "commit", "-qm", "by hand", "--allow-empty")
    refused(harness, "changed since")


def test_gate_edit_during_build_all_is_not_blessed(harness, root, monkeypatch):
    change(root, "KMP_template_ios")
    edit = [PY, "-c", f"open({str(root / 'KMP_template_ios' / 'file.txt')!r}, 'w').write('edited mid-build\\n')"]
    monkeypatch.setattr(harness, "build_plan", lambda: fake_plan(android=("android", [[edit]], [])))
    assert harness.propagate()["ok"]
    assert harness.build_all()["ok"]
    assert (root / "KMP_template_ios" / "file.txt").read_text() == "edited mid-build\n"
    refused(harness, "changed since the last green build_all.*ios")


def test_gate_allows_several_repos_in_a_row(harness, root):
    for repo in ("KMP_template_ios", "KMP_template_web"):
        change(root, repo)
    green(harness)
    assert harness.commit("ios", ["file.txt"], "one")["ok"]
    assert harness.commit("web", ["file.txt"], "two")["ok"]


def test_gate_shared_changed_after_propagate(harness, root):
    assert harness.propagate()["ok"]
    source = root / "KMP_template_shared" / "shared" / "src" / "jvmMain"
    source.mkdir(parents=True)
    (source / "A.kt").write_text("val a = 1\n")
    change(root, "KMP_template_ios")
    assert harness.build_all()["ok"]
    refused(harness, "propagate")


def test_gate_failed_propagate_clears_the_state(harness, root, monkeypatch):
    change(root, "KMP_template_ios")
    green(harness)
    monkeypatch.setattr(harness, "propagate_stages", lambda: [[FAIL]])
    assert not harness.propagate()["ok"]
    refused(harness, "build_all")


# --- denial log

def test_denial_line_in_v1_format(harness):
    message = harness.deny("ios", "commit", "x" * 500, "no such luck")
    assert message.startswith("DENIED: no such luck\n") and "NOT_DONE" in message
    [line] = (harness.root / "logs" / "hook-denials.jsonl").read_text().splitlines()
    entry = json.loads(line)
    assert list(entry) == ["ts", "agent_type", "scope", "tool_name", "target", "reason", "source"]
    assert entry["agent_type"] == "ios-agent" and entry["scope"] == "ios" and entry["source"] == "mcp"
    assert len(entry["target"]) == 300 and entry["reason"] == "DENIED: no such luck"


def test_orchestrator_denial_says_tell_the_user(harness):
    assert "tell the user" in harness.deny("orchestrator", "commit", "x", "no")


def test_parallel_commits_do_not_lose_gate_state(harness, root):
    repos = ["shared", "android", "ios", "desktop", "web"]
    for repo in repos:
        change(root, f"KMP_template_{repo}")
    green(harness)
    results = []
    threads = [threading.Thread(target=lambda r=r: results.append(harness.commit(r, ["file.txt"], "m"))) for r in repos]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 5 and all(r["ok"] for r in results)
    saved = json.loads(harness.state_file.read_text())["repos"]
    assert saved == {name: harness._fingerprint(name) for name in saved}


def test_tail_has_no_ansi_colours(harness):
    coloured = [PY, "-c", "print('\\x1b[33mwarning\\x1b[39m')"]
    assert harness.run_build("web", "web", [[coloured]], [])["tail"] == "warning"

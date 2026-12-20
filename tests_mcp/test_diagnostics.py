from pathlib import Path

from kmp_mcp.diagnostics import MAX_ERRORS, parse

FIXTURES = Path(__file__).parent / "fixtures"
HARNESS = "/Users/dev/harness"


def errors(name, *toolchains):
    return parse((FIXTURES / name).read_text(), toolchains)


def test_kotlin_error_line():
    assert errors("synthetic-kotlin.log", "gradle") == [{
        "file": f"{HARNESS}/KMP_template_shared/shared/src/commonMain/kotlin/SystemInfo.kt",
        "line": 12, "message": "Unresolved reference 'foo'."}]


def test_gradle_failure_without_source_error_reports_what_went_wrong():
    [error] = errors("gradle-environment.log", "gradle")
    assert error["file"] is None
    assert error["message"].startswith("Could not read workspace metadata")
    assert "No such file or directory" in error["message"]


def test_javac_error_is_reported_once():
    assert errors("synthetic-javac.log", "maven")[0] == {
        "file": f"{HARNESS}/KMP_template_desktop/src/main/java/Main.java", "line": 14, "message": "cannot find symbol"}
    assert len([e for e in errors("synthetic-javac.log", "maven") if e["line"] == 14]) == 1


def test_missing_offline_dependency_says_what_to_do():
    message = errors("synthetic-maven-offline.log", "maven")[0]["message"]
    assert "com.example:lib:jar:2.0" in message
    assert "offline" in message and "NOT_DONE" in message


def test_swift_error_line():
    assert errors("synthetic-swift.log", "xcode") == [{
        "file": f"{HARNESS}/KMP_template_ios/KMP_template_ios/ContentView.swift",
        "line": 11, "message": "value of type 'SystemInfo' has no member 'getFoo'"}]


def test_vite_unresolved_import():
    [error] = errors("vite-unresolved-import.log", "npm")
    assert error["file"] == f"{HARNESS}/KMP_template_web/app.js"
    assert 'failed to resolve import "KMP_template_shared-shared"' in error["message"]


def test_vite_syntax_error_with_position():
    text = "error during build:\n[vite:esbuild] Transform failed with 1 error:\n/x/app.js:3:7: ERROR: Expected \";\"\n"
    assert parse(text, ["npm"]) == [{"file": "/x/app.js", "line": 3, "message": 'Expected ";"'}]


def test_npm_error_and_ansi_colours():
    assert parse("\x1b[31mnpm error\x1b[0m code E404\n", ["npm"])[0]["message"] == "code E404"


def test_smoke_failure():
    [error] = errors("synthetic-smoke.log", "smoke")
    assert error["file"] is None and error["message"].startswith("SMOKE FAIL (web/node)")


def test_propagate_messages():
    text = "cannot resolve desktop dependencies online: boom\nJS dependency mismatch between a and b:\n  x: missing in KMP_template_web/package.json, needs \"1\"\n"
    messages = [e["message"] for e in parse(text, ["propagate"])]
    assert messages[0].startswith("cannot resolve desktop")
    assert any("x: missing" in m for m in messages)


def test_successful_logs_have_no_errors():
    assert errors("web-ok.log", "npm", "smoke") == []
    assert errors("desktop-ok.log", "maven", "smoke") == []


def test_error_count_is_capped():
    text = "".join(f"/a/B.swift:{i}:1: error: m{i}\n" for i in range(100))
    assert len(parse(text, ["xcode"])) == MAX_ERRORS == 20

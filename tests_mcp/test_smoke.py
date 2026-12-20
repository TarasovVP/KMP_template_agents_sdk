"""The behaviour smokes find the shared functions themselves: run the real scripts against small fake packages."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SMOKE = Path(__file__).resolve().parent.parent / "src" / "kmp_mcp" / "scripts" / "smoke"


def run(argv, root, path_prefix=None, extra_env=None):
    env = os.environ | {"KMP_AGENTS_ROOT": str(root)} | (extra_env or {})
    if path_prefix:
        env["PATH"] = f"{path_prefix}{os.pathsep}{env['PATH']}"
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env)


# --- web ---

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

# name -> (JavaScript body, .d.ts return type)
WEB_API = {
    "getInfo": ("return 'Hello from KMP module!';", "string"),
    "getDeviceModel": ("return typeof navigator === 'undefined' || !navigator.userAgent.includes('web-smoke')"
                       " ? 'Node' : 'Browser';", "string"),
    "getOsVersion": ("return 'SomeOS 1';", "string"),
}


def web_smoke(tmp_path, mode, api, extra_js="", extra_dts="", extra_env=None):
    package = tmp_path / "KMP_template_web" / "node_modules" / "KMP_template_shared-shared"
    package.mkdir(parents=True)
    (tmp_path / "KMP_template_web" / "package.json").write_text("{}")
    (package / "package.json").write_text(json.dumps({"main": "index.mjs", "types": "index.d.ts"}))
    (package / "index.mjs").write_text(
        "".join(f"export function {name}() {{ {body} }}\n" for name, (body, _) in api.items()) + extra_js)
    (package / "index.d.ts").write_text(
        "".join(f"export declare function {name}(): {kind};\n" for name, (_, kind) in api.items()) + extra_dts)
    return run(["bash", str(SMOKE / "web-smoke.sh"), mode], tmp_path, extra_env=extra_env)


def fails(done):
    return [line for line in done.stdout.splitlines() + done.stderr.splitlines() if line.startswith("SMOKE FAIL")]


@needs_node
@pytest.mark.parametrize("mode", ["browser", "node"])
def test_web_calls_and_prints_every_function_without_arguments(tmp_path, mode):
    api = WEB_API | {"getTimeZone": ("return 'Europe/Kyiv';", "string"),
                     "getLater": ("return Promise.resolve('awaited');", "Promise<string>")}
    done = web_smoke(tmp_path, mode, api,
                     extra_js="export function echo(x) { throw new Error('needs an argument'); }\n"
                              "export class Thing {}\n",
                     extra_dts="export declare function echo(x: string): string;\nexport declare class Thing {}\n")
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert "getTimeZone() = Europe/Kyiv" in lines and "getLater() = awaited" in lines
    assert "getOsVersion() = SomeOS 1" in lines
    assert f"getDeviceModel() = {'Browser' if mode == 'browser' else 'Node'}" in lines
    assert "echo" not in done.stdout and "Thing" not in done.stdout
    assert lines[-1] == f"SMOKE OK (web/{mode})"


def with_builtin_navigator(tmp_path):
    """What Node 21+ looks like: a navigator exists before the smoke starts, and says Node."""
    preload = tmp_path / "builtin-navigator.mjs"
    preload.write_text("Object.defineProperty(globalThis, 'navigator',"
                       " { value: { userAgent: 'Node.js/22' }, configurable: true });\n")
    return {"NODE_OPTIONS": f"--import {preload}"}


@needs_node
def test_web_browser_mode_stubs_navigator_even_if_node_has_one(tmp_path):
    done = web_smoke(tmp_path, "browser", WEB_API, extra_env=with_builtin_navigator(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "getDeviceModel() = Browser" in done.stdout.splitlines()


@needs_node
def test_web_node_mode_keeps_the_navigator_it_finds(tmp_path):
    done = web_smoke(tmp_path, "node", WEB_API, extra_env=with_builtin_navigator(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "getDeviceModel() = Node" in done.stdout.splitlines()


@needs_node
@pytest.mark.parametrize("body, said", [("throw new Error('boom');", "boom"), ("return '';", "empty string"),
                                        ("return Promise.reject(new Error('later'));", "later")])
def test_web_fails_when_a_new_function_throws_or_returns_nothing(tmp_path, body, said):
    api = WEB_API | {"getBroken": (body, "string"), "getTimeZone": ("return 'Europe/Kyiv';", "string")}
    done = web_smoke(tmp_path, "node", api)
    assert done.returncode == 1
    [failure] = fails(done)
    assert "getBroken()" in failure and said in failure
    assert "getTimeZone() = Europe/Kyiv" in done.stdout   # the others are still called and shown


@needs_node
@pytest.mark.parametrize("body, said", [("return null;", "null"), ("return undefined;", "undefined"), ("", "undefined"),
                                        ("return Promise.resolve(null);", "null")])
def test_web_fails_when_a_new_function_returns_null_or_undefined(tmp_path, body, said):
    api = WEB_API | {"getBroken": (body, "string"), "getTimeZone": ("return 'Europe/Kyiv';", "string")}
    done = web_smoke(tmp_path, "node", api)
    assert done.returncode == 1
    [failure] = fails(done)
    assert "getBroken() returned " + said in failure
    assert "getTimeZone() = Europe/Kyiv" in done.stdout


@needs_node
@pytest.mark.parametrize("name", ["getInfo", "getDeviceModel", "getOsVersion"])
def test_web_fails_when_a_specific_function_returns_null(tmp_path, name):
    done = web_smoke(tmp_path, "node", WEB_API | {name: ("return null;", "string")})
    assert done.returncode == 1 and any(name in line for line in fails(done))


@needs_node
def test_web_fails_when_a_declared_function_is_not_exported(tmp_path):
    done = web_smoke(tmp_path, "node", WEB_API, extra_dts="export declare function getGhost(): string;\n")
    assert done.returncode == 1 and "getGhost()" in fails(done)[0]


@needs_node
@pytest.mark.parametrize("name", ["getInfo", "getDeviceModel", "getOsVersion"])
def test_web_still_requires_the_specific_functions(tmp_path, name):
    done = web_smoke(tmp_path, "node", {k: v for k, v in WEB_API.items() if k != name})
    assert done.returncode == 1 and any(name in line for line in fails(done))


@needs_node
@pytest.mark.parametrize("name, body", [("getInfo", "return 'Bye';"), ("getDeviceModel", "return 'Browser';")])
def test_web_still_checks_the_specific_values(tmp_path, name, body):
    done = web_smoke(tmp_path, "node", WEB_API | {name: (body, "string")})
    assert done.returncode == 1 and any(name in line for line in fails(done))


# --- desktop ---

needs_jdk = pytest.mark.skipif(not (shutil.which("javac") and shutil.which("java")), reason="needs a JDK")

DESKTOP_API = {
    "getInfo": 'return "Hello from KMP module!";',
    "getDeviceModel": 'return "Desktop (Some OS)";',
    "getOsVersion": 'return "SomeOS 1";',
}


def desktop_smoke(tmp_path, api, extra=""):
    desktop = tmp_path / "KMP_template_desktop"
    classes = desktop / "target" / "classes"
    classes.mkdir(parents=True)
    source = tmp_path / "SystemInfo.java"
    source.write_text("package com.tarasovvp.kmptemplate;\npublic final class SystemInfo {\n"
                      + "".join(f"public String {name}() {{ {body} }}\n" for name, body in api.items())
                      + extra + "}\n")
    subprocess.run(["javac", "-d", str(classes), str(source)], check=True, timeout=120)
    # the only thing the script asks Maven for is the dependency classpath: none here
    mvn = tmp_path / "bin" / "mvn"
    mvn.parent.mkdir()
    mvn.write_text('#!/bin/sh\nfor a; do case "$a" in -Dmdep.outputFile=*) : > "${a#*=}" ;; esac; done\n')
    mvn.chmod(0o755)
    return run(["bash", str(SMOKE / "desktop-smoke.sh")], tmp_path, path_prefix=mvn.parent)


@needs_jdk
def test_desktop_calls_and_prints_every_public_string_method_without_arguments(tmp_path):
    done = desktop_smoke(tmp_path, DESKTOP_API | {"getTimeZone": 'return "Europe/Kyiv";'},
                         extra='public String echo(String x) { throw new RuntimeException(); }\n'
                               'public int count() { throw new RuntimeException(); }\n'
                               'String hidden() { throw new RuntimeException(); }\n')
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert "getTimeZone() = Europe/Kyiv" in lines and "getOsVersion() = SomeOS 1" in lines
    assert "getDeviceModel() = Desktop (Some OS)" in lines
    called = [line.split("()")[0] for line in lines if "() = " in line]
    assert called == ["getDeviceModel", "getInfo", "getOsVersion", "getTimeZone"]   # not Object's toString()
    assert lines[-1] == "SMOKE OK (desktop)"


@needs_jdk
@pytest.mark.parametrize("body, said", [('throw new IllegalStateException("boom");', "boom"),
                                        ('return "";', "empty string")])
def test_desktop_fails_when_a_new_method_throws_or_returns_nothing(tmp_path, body, said):
    done = desktop_smoke(tmp_path, DESKTOP_API | {"getBroken": body, "getTimeZone": 'return "Europe/Kyiv";'})
    assert done.returncode == 1
    [failure] = fails(done)
    assert "getBroken()" in failure and said in failure
    assert "getTimeZone() = Europe/Kyiv" in done.stdout


@needs_jdk
def test_desktop_fails_when_a_new_method_returns_null(tmp_path):
    done = desktop_smoke(tmp_path, DESKTOP_API | {"getBroken": "return null;", "getTimeZone": 'return "Europe/Kyiv";'})
    assert done.returncode == 1
    [failure] = fails(done)
    assert "getBroken() returned null" in failure
    assert "getTimeZone() = Europe/Kyiv" in done.stdout


@needs_jdk
@pytest.mark.parametrize("name", ["getInfo", "getDeviceModel", "getOsVersion"])
def test_desktop_fails_when_a_specific_method_returns_null(tmp_path, name):
    done = desktop_smoke(tmp_path, DESKTOP_API | {name: "return null;"})
    assert done.returncode == 1 and any(name in line and "null" in line for line in fails(done))


@needs_jdk
@pytest.mark.parametrize("name", ["getInfo", "getDeviceModel", "getOsVersion"])
def test_desktop_still_requires_the_specific_methods(tmp_path, name):
    done = desktop_smoke(tmp_path, {k: v for k, v in DESKTOP_API.items() if k != name})
    assert done.returncode == 1 and any(name in line for line in fails(done))


@needs_jdk
@pytest.mark.parametrize("name, body", [("getInfo", 'return "Bye";'), ("getDeviceModel", 'return "Phone";')])
def test_desktop_still_checks_the_specific_values(tmp_path, name, body):
    done = desktop_smoke(tmp_path, DESKTOP_API | {name: body})
    assert done.returncode == 1 and any(name in line for line in fails(done))

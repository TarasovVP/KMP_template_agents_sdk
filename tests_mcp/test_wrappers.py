"""The shell side: the packaged scripts need the harness root and stay inside the package.

From the MCP repository's test_wrappers.py, without the tests of its repository-level wrappers (scripts/*.sh), which are not
part of this repository.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PACKAGED = REPO / "src" / "kmp_mcp" / "scripts"
WRAPPERS = ["propagate.sh", "check-propagation.sh", "smoke/desktop-smoke.sh", "smoke/web-smoke.sh"]


def run(argv, env=None, drop=("KMP_AGENTS_ROOT",)):
    base = {k: v for k, v in os.environ.items() if k not in drop}
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, env=base | (env or {}))


@pytest.mark.parametrize("name", WRAPPERS)
def test_packaged_script_needs_the_root(name):
    done = run(["bash", str(PACKAGED / name), "node"])
    assert done.returncode != 0 and "KMP_AGENTS_ROOT" in done.stderr


def test_web_smoke_uses_its_sibling_module(tmp_path):
    node = tmp_path / "node"
    node.write_text('#!/bin/sh\necho "$@"\n')
    node.chmod(0o755)
    done = run(["bash", str(PACKAGED / "smoke" / "web-smoke.sh"), "node"],
               {"PATH": f"{tmp_path}:{os.environ['PATH']}", "KMP_AGENTS_ROOT": "/h"})
    assert done.stdout.split() == ["--preserve-symlinks", str(PACKAGED / "smoke" / "web-smoke.mjs"),
                                   "/h/KMP_template_web", "node"]


def test_no_packaged_script_reaches_back_into_the_repository():
    for path in PACKAGED.rglob("*.sh"):
        code = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
        assert "root.sh" not in code and "$ROOT/scripts" not in code, path


# --- check-propagation.sh: an aborted run must not leave the commit gate satisfied ---

SRC_REL = "shared/src/commonMain/kotlin/com/tarasovvp/kmptemplate/SystemInfo.kt"


@pytest.fixture
def aborted_run(tmp_path):
    """check-propagation.sh next to a propagate.sh that fails, over a fake harness with a recorded propagation."""
    root = tmp_path.resolve() / "harness"
    shared = root / "KMP_template_shared"
    (shared / SRC_REL).parent.mkdir(parents=True)
    (shared / SRC_REL).write_text('val greeting = "Hello from KMP module!"\n')
    for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", "i"]):
        subprocess.run(["git", "-C", str(shared), *cmd], check=True, capture_output=True)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(PACKAGED / "check-propagation.sh", scripts)
    (scripts / "propagate.sh").write_text("echo stub propagate failing >&2\nexit 1\n")
    state = root / "logs" / "mcp-state.json"
    state.parent.mkdir()
    state.write_text(json.dumps({"green": True, "propagated": "abc123", "repos": {}}))
    return root, scripts / "check-propagation.sh", state


@pytest.mark.skipif(sys.platform != "darwin", reason="the script uses BSD sed -i ''")
def test_aborted_propagation_check_clears_the_propagated_record(aborted_run):
    root, script, state = aborted_run
    done = run(["bash", str(script)], {"KMP_AGENTS_ROOT": str(root)})
    assert done.returncode != 0
    saved = json.loads(state.read_text())
    assert saved["propagated"] is None and saved["green"] is True   # only the record the gate checks is touched
    assert "run propagate()" in done.stderr and "marker artifacts" in done.stderr
    assert (root / "KMP_template_shared" / SRC_REL).read_text() == 'val greeting = "Hello from KMP module!"\n'


@pytest.mark.skipif(sys.platform != "darwin", reason="the script uses BSD sed -i ''")
def test_refusing_to_start_leaves_the_record_alone(aborted_run):
    root, script, state = aborted_run
    (root / "KMP_template_shared" / "dirty.txt").write_text("x\n")   # a dirty shared tree: nothing was run
    done = run(["bash", str(script)], {"KMP_AGENTS_ROOT": str(root)})
    assert done.returncode == 1 and "refusing to start" in done.stderr
    assert json.loads(state.read_text())["propagated"] == "abc123"


# --- propagate.sh: a missing header or .d.ts must fail, not write an empty hash ---

SLICES = ("ios-arm64", "ios-arm64_x86_64-simulator")


def commit_all(repo):
    for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", "i"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True, capture_output=True)


@pytest.fixture
def propagation(tmp_path):
    """A harness whose Gradle and Maven are stubs, with the artifacts a real build leaves behind."""
    root = tmp_path.resolve() / "harness"
    shared = root / "KMP_template_shared"
    (shared / "shared" / "src" / "commonMain").mkdir(parents=True)
    (shared / "shared" / "src" / "commonMain" / "A.kt").write_text("val a = 1\n")
    (shared / "gradlew").write_text("#!/bin/sh\nexit 0\n")
    (shared / "gradlew").chmod(0o755)
    commit_all(shared)
    framework = shared / "shared" / "build" / "XCFrameworks" / "release" / "shared.xcframework"
    for slice in SLICES:
        header = framework / slice / "shared.framework" / "Headers" / "shared.h"
        header.parent.mkdir(parents=True)
        header.write_text(f"// {slice}\n")
    dist = shared / "shared" / "build" / "dist" / "js" / "productionLibrary"
    dist.mkdir(parents=True)
    (dist / "package.json").write_text('{"dependencies": {}}')
    (dist / "shared.d.ts").write_text("export declare function getInfo(): string;\n")
    (root / "KMP_template_web").mkdir()
    (root / "KMP_template_web" / "package.json").write_text('{"dependencies": {}}')
    ios = root / "KMP_template_ios"
    (ios / "Packages" / "KMPTemplate").mkdir(parents=True)
    (ios / "Packages" / "KMPTemplate" / "Package.swift").write_text("// package\n")
    commit_all(ios)
    (root / "KMP_template_desktop").mkdir()
    bin = tmp_path / "bin"
    bin.mkdir()
    (bin / "mvn").write_text("#!/bin/sh\nexit 0\n")
    (bin / "mvn").chmod(0o755)
    return root, {"KMP_AGENTS_ROOT": str(root), "PATH": f"{bin}{os.pathsep}{os.environ['PATH']}"}


needs_node_and_shasum = pytest.mark.skipif(not (shutil.which("node") and shutil.which("shasum")),
                                           reason="needs node and shasum")


@needs_node_and_shasum
def test_propagate_writes_the_contract_when_everything_is_there(propagation):
    root, env = propagation
    done = run(["bash", str(PACKAGED / "propagate.sh")], env)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = (root / "logs" / "contract.txt").read_text().splitlines()
    hashes = [line.rsplit(": ", 1)[1] for line in lines if line.startswith(("shared.h", "shared.d.ts"))]
    assert len(hashes) == 3 and all(len(h) == 64 for h in hashes)


@needs_node_and_shasum
@pytest.mark.parametrize("slice", SLICES)
def test_propagate_fails_on_a_missing_header(propagation, slice):
    root, env = propagation
    header = (root / "KMP_template_shared" / "shared" / "build" / "XCFrameworks" / "release" / "shared.xcframework"
              / slice / "shared.framework" / "Headers" / "shared.h")
    header.unlink()
    done = run(["bash", str(PACKAGED / "propagate.sh")], env)
    expected = root / "KMP_template_ios" / "Packages" / "KMPTemplate" / "shared.xcframework" / slice \
        / "shared.framework" / "Headers" / "shared.h"
    assert done.returncode == 1 and f"missing {expected}" in done.stderr.splitlines()
    assert not (root / "logs" / "contract.txt").exists()


@needs_node_and_shasum
def test_propagate_fails_on_a_missing_d_ts(propagation):
    root, env = propagation
    (root / "KMP_template_shared" / "shared" / "build" / "dist" / "js" / "productionLibrary" / "shared.d.ts").unlink()
    done = run(["bash", str(PACKAGED / "propagate.sh")], env)
    assert done.returncode == 1 and "missing /" in done.stderr and ".d.ts" in done.stderr
    assert not (root / "logs" / "contract.txt").exists()

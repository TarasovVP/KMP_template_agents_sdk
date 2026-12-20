"""The harness: root, command runner, project builds, git, the commit gate and the denial log."""
import functools
import hashlib
import json
import os
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .diagnostics import ANSI, parse
from .policy import ALL, REPO_DIRS, is_inside, repos_for

SCRIPTS = Path(__file__).parent / "scripts"
TIMEOUT_S = 45 * 60          # per command: a cold Kotlin/Native or Xcode build takes many minutes
GIT_TIMEOUT_S = 120
TAIL_LINES = 30
MAX_OUTPUT = 40_000          # characters of git output handed to a model
PROJECTS = ("shared", "android", "desktop", "ios", "web")   # build_all order, as in v1
FORBIDDEN_PARTS = ("xcuserdata", ".idea")         # in any path component of any repository
HARNESS_ONLY_FORBIDDEN = ("logs", ".build")        # the harness's own state, only at the root of the harness repository
# What determines the artifacts the consumers get: propagate.sh's REV_PATHS, all source sets included.
SHARED_INPUTS = ("shared/src", "shared/build.gradle.kts", "build.gradle.kts", "settings.gradle.kts",
                 "gradle.properties", "gradle/libs.versions.toml")
NOT_KOTLIN_CACHE = ":(exclude).kotlin"
# A project repository's .git is writable by its agent only through git itself; whatever a hook or a config key
# planted there must not run with the orchestrator's rights.
GIT_SAFE = {"core.hooksPath": "/dev/null", "core.fsmonitor": "false"}
GIT_SAFE_ARGS = [arg for key, value in GIT_SAFE.items() for arg in ("-c", f"{key}={value}")]
GIT_SAFE_ENV = {"GIT_CONFIG_COUNT": str(len(GIT_SAFE))} | {
    name: text for n, (key, value) in enumerate(GIT_SAFE.items())
    for name, text in ((f"GIT_CONFIG_KEY_{n}", key), (f"GIT_CONFIG_VALUE_{n}", value))}

SHARED_TASKS = {"assemble": "assemble", "xcframework": "assembleSharedReleaseXCFramework",
                "js": ":shared:jsBrowserProductionLibraryDistribution"}
ANDROID_TASKS = {"assemble": ":app:assembleDebug", "test": ":app:testDebugUnitTest"}
WEB_MODES = ("browser", "node")


class Denied(Exception):
    """A call the harness refuses. The message says why; deny() adds what to do next."""

    def __init__(self, reason: str, target: str = ""):
        super().__init__(reason)
        self.target = target


def new_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


# --- build commands: the one place where they are written down

def gradlew(*tasks: str) -> list[str]:
    return ["./gradlew", "--console=plain", *tasks]


def xcodebuild(root: Path, quiet: bool = False) -> list[str]:
    return ["xcodebuild", "-project", "KMP_template_ios.xcodeproj", "-scheme", "KMP_template_ios",
            "-destination", "generic/platform=iOS Simulator", "-derivedDataPath", str(root / ".build" / "ios-dd"),
            "CODE_SIGNING_ALLOWED=NO", *(["-quiet"] if quiet else []), "build"]


def smoke(name: str, *args: str) -> list[str]:
    return ["bash", str(SCRIPTS / "smoke" / name), *args]


def _locked(method):
    """MCP clients may send calls in parallel; the gate state is read, used and written as one step."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class Harness:
    def __init__(self, root: str | os.PathLike):
        self.root = Path(os.path.realpath(root))
        if not self.root.is_dir():
            raise ValueError(f"harness root is not a directory: {root}")
        self.state_file = self.root / "logs" / "mcp-state.json"
        self._lock = threading.RLock()

    def repo(self, name: str) -> Path:
        return self.root / REPO_DIRS[name]

    # --- denials

    def deny(self, role: str, tool: str, target: str, reason: str) -> str:
        """Log a refusal in the format of scripts/hooks/lib.sh and return the message for the agent."""
        if role == "orchestrator":
            agent, advice = role, "tell the user what you needed and why."
        elif role == ALL:    # one server for the whole team: the caller is unknown
            agent = "unknown"
            advice = ("put what you need in NOT_DONE of your report and return it to the orchestrator "
                      "(the orchestrator: tell the user).")
        else:
            agent = f"{role}-agent"
            advice = "put what you need in NOT_DONE of your report and return it to the orchestrator."
        message = f"DENIED: {reason}\nDo not work around the restriction: {advice}"
        entry = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "agent_type": agent, "scope": role,
                 "tool_name": tool, "target": target[:300], "reason": message.splitlines()[0][:300], "source": "mcp"}
        try:  # logging never changes the decision
            log = self.root / "logs" / "hook-denials.jsonl"
            log.parent.mkdir(exist_ok=True)
            with log.open("a") as out:
                out.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError:
            pass
        return message

    # --- running builds

    def _new_log(self, name: str, stamp: str) -> Path:
        directory = self.root / "logs" / stamp
        directory.mkdir(parents=True, exist_ok=True)
        for n in range(1, 1000):
            path = directory / (f"{name}.log" if n == 1 else f"{name}-{n}.log")
            try:
                path.touch(exist_ok=False)
                return path
            except FileExistsError:
                continue
        raise OSError(f"too many {name} logs in {directory}")

    def _run(self, argv: list[str], cwd: Path, log) -> bool:
        """One command with its output going to the log. It never touches our stdin/stdout, which carry MCP."""
        env = os.environ | {"KMP_AGENTS_ROOT": str(self.root)} | GIT_SAFE_ENV   # git in the scripts too
        try:
            process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as error:
            log.write(f"cannot run {argv[0]} in {cwd}: {error}\n".encode())
            return False
        try:
            return process.wait(timeout=TIMEOUT_S) == 0
        except subprocess.TimeoutExpired:
            return False
        finally:
            if process.poll() is None:  # timeout or interrupt: take the children (workers, compilers) down too
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                log.write(f"\n{argv[0]} timed out or was interrupted (limit {TIMEOUT_S} s)\n".encode())

    def run_build(self, name: str, repo: str, stages: list, toolchains: list, stamp: str | None = None) -> dict:
        """Run stages of commands in the repo. Every command of a stage runs; a failed stage ends the build."""
        log_path = self._new_log(name, stamp or new_stamp())
        start = time.monotonic()
        ok = True
        with log_path.open("ab", buffering=0) as log:
            for stage in stages:
                ok = all([self._run(argv, self.repo(repo), log) for argv in stage])
                if not ok:
                    break
        text = ANSI.sub("", log_path.read_text(errors="replace"))
        return {"ok": ok, "duration_s": round(time.monotonic() - start, 1), "log_path": str(log_path),
                "errors": [] if ok else parse(text, toolchains),
                "tail": "\n".join(line[:500] for line in text.rstrip().splitlines()[-TAIL_LINES:])}

    def build_plan(self) -> dict:
        """What build_all runs, identical to v1's build-all.sh: name -> (repo, stages, toolchains)."""
        return {
            "shared": ("shared", [[gradlew("assemble")]], ["gradle"]),
            "android": ("android", [[gradlew(*ANDROID_TASKS.values())]], ["gradle"]),
            "desktop": ("desktop", [[["mvn", "-B", "-o", "compile"]], [smoke("desktop-smoke.sh")]], ["maven", "smoke"]),
            "ios": ("ios", [[xcodebuild(self.root)]], ["xcode"]),
            "web": ("web", [[["npm", "run", "build"]], [smoke("web-smoke.sh", mode) for mode in WEB_MODES]],
                    ["npm", "smoke"]),
        }

    # The single builds of the agents follow their v1 skills.

    def build_shared(self, task: str) -> dict:
        return self.run_build(f"shared-{task}", "shared", [[gradlew(SHARED_TASKS[task])]], ["gradle"])

    def build_android(self, target: str) -> dict:
        return self.run_build(f"android-{target}", "android", [[gradlew(ANDROID_TASKS[target])]], ["gradle"])

    def build_ios(self) -> dict:
        return self.run_build("ios", "ios", [[xcodebuild(self.root, quiet=True)]], ["xcode"])

    def build_desktop(self) -> dict:
        return self.run_build("desktop", "desktop", [[["mvn", "-B", "-o", "-q", "compile"]]], ["maven"])

    def build_web(self) -> dict:
        return self.run_build("web", "web", [[["npm", "run", "build"]]], ["npm"])

    def npm_install_web(self) -> dict:
        return self.run_build("web-install", "web", [[["npm", "install", "--ignore-scripts"]]], ["npm"])

    def smoke_desktop(self) -> dict:
        return self.run_build("desktop-smoke", "desktop", [[smoke("desktop-smoke.sh")]], ["smoke"])

    def smoke_web(self, mode: str) -> dict:
        if mode not in WEB_MODES:
            raise ValueError(f"mode must be one of {WEB_MODES}")
        return self.run_build(f"web-smoke-{mode}", "web", [[smoke("web-smoke.sh", mode)]], ["smoke"])

    def propagate_stages(self) -> list:
        return [[["bash", str(SCRIPTS / "propagate.sh")]]]

    @_locked
    def propagate(self, stamp: str | None = None) -> dict:
        state = self._state()
        state.update(green=False, propagated=None)
        self._save(state)
        inputs = self._shared_inputs()   # taken before the run: an edit made while it runs counts as not propagated
        result = self.run_build("propagate", "harness", self.propagate_stages(), ["gradle", "propagate"], stamp)
        if result["ok"]:
            self._save(state | {"propagated": inputs})
        return result

    @_locked
    def build_all(self, announce=lambda name: None, stamp: str | None = None) -> dict:
        """All five builds; one failure does not stop the others. A green run is what commit() requires."""
        state = self._state() | {"green": False}
        self._save(state)
        stamp = stamp or new_stamp()
        repos = {name: self._fingerprint(name) for name in REPO_DIRS}   # before the builds: what they get to see
        projects = []
        for name, (repo, stages, toolchains) in self.build_plan().items():
            announce(name)
            result = self.run_build(name, repo, stages, toolchains, stamp)
            project = {"name": name} | {k: result[k] for k in ("ok", "errors", "log_path", "duration_s")}
            if not result["ok"]:
                project["tail"] = result["tail"]
            projects.append(project)
        ok = all(p["ok"] for p in projects)
        if ok:
            self._save(state | {"green": True, "repos": repos})
        return {"ok": ok, "projects": projects}

    # --- git

    def _git(self, repo: str, *args: str, check: bool = True, literal: bool = False) -> str:
        """literal: paths given by a caller are file names, never patterns."""
        argv = ["git", "-C", str(self.repo(repo)), "--no-optional-locks", *GIT_SAFE_ARGS, "-c", "core.quotepath=false",
                *(["--literal-pathspecs"] if literal else []), *args]
        done = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT_S)
        if check and done.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed in {repo}: {done.stderr.decode(errors='replace').strip()}")
        return done.stdout.decode(errors="surrogateescape")

    def _own(self, role: str, repo: str) -> None:
        if repo not in repos_for(role):
            raise Denied(f"{role} may only look at its own repository ({', '.join(repos_for(role))}), not '{repo}'.", repo)

    def git_status(self, role: str, repo: str) -> str:
        self._own(role, repo)
        return _cut(self._git(repo, "status", "--short", "--branch", "--untracked-files=all"))

    def git_diff(self, role: str, repo: str) -> str:
        """Staged and unstaged changes against HEAD. New files show up in git_status only."""
        self._own(role, repo)
        return _cut(self._git(repo, "diff", "HEAD", "--no-ext-diff", "--no-textconv"))

    def _files(self, repo: str, *args: str, literal: bool = False) -> list[str]:
        """The NUL-separated records of a git command run with -z."""
        return [f for f in self._git(repo, *args, literal=literal).split("\0") if f]

    def _hash_files(self, repo: str, files: list[str]) -> str:
        digest = hashlib.sha256()
        for name in sorted(set(files)):
            path = self.repo(repo) / name
            if path.is_symlink():
                content = os.readlink(path).encode()
            elif path.is_file():
                content = hashlib.sha256(path.read_bytes()).digest()
            else:
                continue
            digest.update(os.fsencode(name) + b"\0" + content + b"\0")
        return digest.hexdigest()

    def _fingerprint(self, repo: str) -> str:
        """Changes whenever HEAD, the index, a tracked file or an untracked file changes."""
        parts = [
            self._git(repo, "rev-parse", "HEAD", check=False),
            self._git(repo, "status", "--porcelain", "-z", "--untracked-files=all", "--", ".", NOT_KOTLIN_CACHE),
            self._git(repo, "diff", "HEAD", "--binary", "--no-ext-diff", "--no-textconv", check=False),
            self._hash_files(repo, self._files(repo, "ls-files", "-z", "-o", "--exclude-standard", "--", ".",
                                               NOT_KOTLIN_CACHE)),
        ]
        return hashlib.sha256("\0\0".join(parts).encode(errors="surrogateescape")).hexdigest()

    def _shared_inputs(self) -> str:
        """Content hash of shared's build inputs: the same before and after committing them."""
        return self._hash_files("shared", self._files("shared", "ls-files", "-z", "-co", "--exclude-standard", "--",
                                                      *SHARED_INPUTS))

    def _state(self) -> dict:
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, state: dict) -> None:
        self.state_file.parent.mkdir(exist_ok=True)
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, indent=2) + "\n")
        temporary.replace(self.state_file)

    # --- commit

    def _check_path(self, repo: str, path: str) -> str:
        """An explicit path inside the repository, returned relative to it."""
        base = self.repo(repo)
        if not path or path.startswith(("-", ":")) or any(c in path for c in "*?[]\0"):
            raise Denied(f"'{path}' is not an explicit path (no options, pathspec magic or globs).", path)
        full = os.path.normpath(os.path.join(base, path))
        if not is_inside(full, base) or os.path.realpath(full) == os.path.realpath(base):
            raise Denied(f"'{path}' is not a path inside the {repo} repository (the repository root is not accepted).",
                         path)
        relative = os.path.relpath(full, base)
        self._check_parts(repo, relative)
        return relative

    @staticmethod
    def _check_parts(repo: str, relative: str) -> None:
        parts = Path(relative).parts
        for index, part in enumerate(parts):
            if part in FORBIDDEN_PARTS or (repo == "harness" and index == 0 and part in HARNESS_ONLY_FORBIDDEN):
                raise Denied(f"'{relative}' is under {part}/, which is never committed.", relative)

    def _check_gate(self) -> dict:
        state = self._state()
        if not state.get("green"):
            raise Denied("commit needs a green build_all() after the last propagate(). Run build_all() and commit "
                         "only if every project is ok.")
        changed = [name for name in REPO_DIRS if state["repos"].get(name) != self._fingerprint(name)]
        if changed:
            raise Denied(f"these repositories changed since the last green build_all(): {', '.join(changed)}. "
                         "Run build_all() again.", ", ".join(changed))
        if state.get("propagated") != self._shared_inputs():
            raise Denied("shared's sources changed since the last successful propagate() (or it never ran), so the "
                         "consumers may have been built against stale artifacts. Run propagate(), then build_all().")
        return state

    @_locked
    def commit(self, repo: str, paths: list[str], message: str) -> dict:
        if not paths:
            raise Denied("give the paths to commit.")
        if not message.strip():
            raise Denied("the commit message is empty.")
        checked = [self._check_path(repo, p) for p in paths]
        entries = self._files(repo, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--",
                              *checked, literal=True)
        files = [entry[3:] for entry in entries]
        if not files:
            return {"ok": False, "repo": repo, "commit": None, "files": [], "error": "nothing to commit in these paths"}
        for name in files:
            self._check_parts(repo, name)
        state = self._check_gate()
        base = self.repo(repo)
        indexed = set(self._files(repo, "ls-files", "-z"))
        present = [f for f in files if f in indexed or os.path.lexists(base / f)]   # staged deletions need no add
        try:
            if present:
                self._git(repo, "add", "-A", "--", *present, literal=True)
            self._git(repo, "commit", "-q", "--no-verify", "-m", message, "--", *files, literal=True)
        except RuntimeError as error:
            return {"ok": False, "repo": repo, "commit": None, "files": files, "error": str(error)}
        state["repos"][repo] = self._fingerprint(repo)   # only this repository moved: the rest must still match
        self._save(state)
        return {"ok": True, "repo": repo, "commit": self._git(repo, "rev-parse", "--short", "HEAD").strip(),
                "files": files}


def _cut(text: str) -> str:
    text = text.encode(errors="surrogateescape").decode(errors="replace")
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT] + f"\n[truncated: {len(text) - MAX_OUTPUT} more characters]"

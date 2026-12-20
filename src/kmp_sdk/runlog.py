"""The run record: runs/<timestamp>/run.json, rewritten after every step, so a crashed run still leaves its trail."""
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


def awake() -> float:
    """Seconds on a clock that does NOT run while the machine sleeps (CLOCK_UPTIME_RAW on macOS; CLOCK_MONOTONIC on
    Linux). Compared with the wall clock of the same instants it measures the time the machine slept."""
    clock = getattr(time, "CLOCK_UPTIME_RAW", None)
    return time.clock_gettime(clock) if clock is not None else time.monotonic()


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def safe(describe, *args) -> str:
    """The progress text of a step. It is for people: a result of an unexpected shape must never raise, least of all
    inside the `finally` of a step, where it would replace the error that is being handled."""
    try:
        return describe(*args)
    except Exception as error:
        return f"(progress text unavailable: {type(error).__name__})"


def describe_end(step: dict) -> str:
    """One short line about a finished step, for the progress output (never read back by anything)."""
    name, result = step["name"], step.get("result") or {}
    seconds = (datetime.fromisoformat(step["ended"]) - datetime.fromisoformat(step["started"])).total_seconds()
    took = f"{seconds:.0f}s"
    if step.get("error"):
        return f"FAILED after {took}: {step['error']}"
    run = result.get("run") or {}
    cost = f", ${run['total_cost_usd']:.3f}" if run.get("total_cost_usd") is not None else ""
    if name == "plan":
        return f"done in {took}{cost}"
    if name.startswith("agent:"):
        report = result.get("report") or {}
        return f"{report.get('status')} in {took}{cost}, {run.get('num_turns')} turns, verification: " \
               f"{str(result.get('verification'))[:100]}"
    if name == "build_all":
        failed = [p["name"] for p in result.get("projects", []) if not p.get("ok")]
        errors = sum(len(p.get("errors") or []) for p in result.get("projects", []))
        return f"ok in {took}" if result.get("ok") else f"FAILED in {took}: {', '.join(failed)} ({errors} errors)"
    if name == "propagate":
        return f"{'ok' if result.get('ok') else 'FAILED'} in {took}"
    if name.startswith("commit:"):
        if result.get("refused"):
            return f"REFUSED: {str(result['refused']).splitlines()[0][:120]}"
        return f"{'committed ' + str(result.get('commit')) if result.get('ok') else 'failed'} ({took})"
    if name == "preflight":
        dirty = result.get("dirty")
        branches = ", ".join(f"{r}={b or 'DETACHED'}" for r, b in (result.get("branches") or {}).items())
        return ("clean" if not dirty else f"DIRTY: {sorted(dirty)}") + (f"; branches: {branches}" if branches else "")
    return f"done in {took}"


def describe_start(name: str, input_data: dict) -> str:
    if name.startswith("agent:") and input_data.get("feedback"):
        return "start (with feedback)"
    if name.startswith("commit:"):
        return f"start ({len(input_data.get('paths', []))} paths)"
    return "start"


class RunRecord:
    def __init__(self, task: str, flags: dict, runs_dir: Path, progress=None):
        self.progress = progress   # optional callable(str); lines for a human, not part of the record
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir = runs_dir / stamp
        n = 1
        while self.dir.exists():
            n += 1
            self.dir = runs_dir / f"{stamp}-{n}"
        self.dir.mkdir(parents=True)
        self.path = self.dir / "run.json"
        self.data = {"task": task, "flags": flags, "started": now(), "ended": None, "plan": None, "steps": [],
                     "awake_start_s": awake(), "awake_end_s": None,
                     "outcome": None}
        self.save()

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False, default=repr) + "\n")
        os.replace(tmp, self.path)

    @contextmanager
    def step(self, name: str, **input_data):
        """A step with start/end time, its input, and whatever the caller puts in step['result']."""
        step = {"name": name, "started": now(), "awake_start_s": awake(), "ended": None, "awake_end_s": None,
                "input": input_data, "result": None}
        self.data["steps"].append(step)
        self.save()
        self.log(f"{name}: {safe(describe_start, name, input_data)}")
        try:
            yield step
        except BaseException as error:
            step["error"] = f"{type(error).__name__}: {error}"
            raise
        finally:
            step["ended"], step["awake_end_s"] = now(), awake()
            self.save()
            self.log(f"{name}: {safe(describe_end, step)}")

    def log(self, message: str) -> None:
        """Progress line with a time stamp; a failing printer never affects the run."""
        if self.progress:
            try:
                self.progress(f"[{datetime.now().strftime('%H:%M:%S')}] {message}")
            except Exception:
                pass

    def set_plan(self, plan: dict) -> None:
        self.data["plan"] = plan
        self.save()

    def finish(self, outcome: dict) -> None:
        self.data["outcome"] = outcome
        self.data["ended"], self.data["awake_end_s"] = now(), awake()
        self.save()
        detail = f" ({outcome['reason']}: {str(outcome.get('detail', ''))[:300]})" if outcome.get("reason") else ""
        committed = outcome.get("commits")
        if committed and outcome.get("status") != "committed":
            detail += f" PARTIAL: already committed {committed}"
        self.log(f"OUTCOME: {outcome.get('status')}{detail}")

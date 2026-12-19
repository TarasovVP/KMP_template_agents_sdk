"""The run record: runs/<timestamp>/run.json, rewritten after every step, so a crashed run still leaves its trail."""
import json
import os
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class RunRecord:
    def __init__(self, task: str, flags: dict, runs_dir: Path):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir = runs_dir / stamp
        n = 1
        while self.dir.exists():
            n += 1
            self.dir = runs_dir / f"{stamp}-{n}"
        self.dir.mkdir(parents=True)
        self.path = self.dir / "run.json"
        self.data = {"task": task, "flags": flags, "started": now(), "ended": None, "plan": None, "steps": [],
                     "outcome": None}
        self.save()

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False, default=repr) + "\n")
        os.replace(tmp, self.path)

    @contextmanager
    def step(self, name: str, **input_data):
        """A step with start/end time, its input, and whatever the caller puts in step['result']."""
        step = {"name": name, "started": now(), "ended": None, "input": input_data, "result": None}
        self.data["steps"].append(step)
        self.save()
        try:
            yield step
        except BaseException as error:
            step["error"] = f"{type(error).__name__}: {error}"
            raise
        finally:
            step["ended"] = now()
            self.save()

    def set_plan(self, plan: dict) -> None:
        self.data["plan"] = plan
        self.save()

    def finish(self, outcome: dict) -> None:
        self.data["outcome"] = outcome
        self.data["ended"] = now()
        self.save()

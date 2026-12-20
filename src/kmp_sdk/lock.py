"""One run at a time: a lock on runs/.lock, held while a pipeline or an agent edits the clones.

An flock is released by the operating system when the process ends, however it ends, so a crash or kill -9 never
leaves a stale lock. It does not cover processes started by the run that outlive it (a Gradle or Xcode build the server
was running when Ctrl+C came): see docs/pipeline.md, "After an interrupted run"."""
import fcntl
import json
import os
from datetime import datetime
from pathlib import Path


class RunLocked(RuntimeError):
    """Another kmp-sdk run (or agent) holds the lock."""


class RunLock:
    def __init__(self, root: Path, what: str = "run"):
        self.path = Path(root) / "runs" / ".lock"
        self.what = what
        self._file = None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.seek(0)
            holder = handle.read().strip() or "unknown holder"
            handle.close()
            raise RunLocked(f"another kmp-sdk process holds the run lock ({holder}); a {self.what} was refused. "
                            f"Lock file: {self.path}") from None
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps({"pid": os.getpid(), "what": self.what, "since": datetime.now().astimezone().isoformat(
            timespec="seconds")}))
        handle.flush()
        self._file = handle
        return self

    def __exit__(self, *exc) -> None:
        if self._file is not None:
            self._file.truncate(0)
            self._file.close()          # closing releases the flock
            self._file = None

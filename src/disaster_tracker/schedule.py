"""Running `dtrack fetch` on a schedule, one run at a time (spec 006, R8; design §11).

    run_lock(data_dir)          only one fetch per data folder; released by the OS however a run ends
    Job(...).plist() / .crontab_line()
    LaunchAgent(home, uid, run).install(job) / .remove() / .status()     macOS launchd

Commands that change the system (`launchctl`) go through `run`, so tests use a fake.
"""

from __future__ import annotations

import fcntl
import os
import plistlib
import shlex
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

LABEL = "local.disaster-tracker.fetch"
MIN_MINUTES = 15            # GDELT updates every 15 minutes; news sites need no more (S006-8.2)
LOCK_FILE = "fetch.lock"
LOG_FILE = "fetch.log"

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


class LockBusy(Exception):
    """Another `dtrack fetch` holds the lock on this data folder."""


class ScheduleError(Exception):
    """The schedule asked for can't be made. The message is written for the user."""


@contextmanager
def run_lock(data_dir: Path) -> Iterator[None]:
    """Hold `fetch.lock` in the data folder for the run (S006-8.1). A crashed run's lock is gone (design D10)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(data_dir / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as err:
            raise LockBusy(f"another `dtrack fetch` is running on {data_dir}") from err
        yield
    finally:
        os.close(fd)                     # closing the file releases the lock


def run_command(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=False)


@dataclass(frozen=True)
class Job:
    """`python -m disaster_tracker fetch` every `minutes`, in `folder`, output appended to `log` (S006-8.2, 8.4)."""

    minutes: int
    folder: Path                         # where .env and sources.toml are found
    python: str                          # the full path of the Python that made the job: the project's venv
    log: Path
    max_articles: int | None = None

    def __post_init__(self) -> None:
        if self.minutes < MIN_MINUTES:
            raise ScheduleError(f"--every must be at least {MIN_MINUTES} minutes, got {self.minutes}")

    @property
    def arguments(self) -> list[str]:
        extra = ["--max-articles", str(self.max_articles)] if self.max_articles is not None else []
        return [self.python, "-m", "disaster_tracker", "fetch", *extra]

    def plist(self) -> bytes:
        """The launchd agent. RunAtLoad false: installing doesn't start a fetch (S006-8.3)."""
        return plistlib.dumps({
            "Label": LABEL,
            "ProgramArguments": self.arguments,
            "WorkingDirectory": str(self.folder),
            "StartInterval": self.minutes * 60,
            "RunAtLoad": False,
            "StandardOutPath": str(self.log),
            "StandardErrorPath": str(self.log),
            "ProcessType": "Background",
        })

    def crontab_line(self) -> str:
        """Every N minutes below an hour; whole hours from 60 (cron can't say "every 90 minutes")."""
        if self.minutes < 60:
            when = f"*/{self.minutes} * * * *"
        elif self.minutes % 60 == 0 and self.minutes <= 24 * 60:
            hours = self.minutes // 60
            when = "0 0 * * *" if hours == 24 else f"0 */{hours} * * *"
        else:
            raise ScheduleError(f"cron can run a job every N minutes below 60, or every whole number of hours; "
                                f"{self.minutes} minutes is neither")
        command = " ".join(shlex.quote(a) for a in self.arguments)
        return f"{when} cd {shlex.quote(str(self.folder))} && {command} >> {shlex.quote(str(self.log))} 2>&1"


@dataclass(frozen=True)
class AgentStatus:
    installed: bool
    loaded: bool = False
    minutes: int | None = None
    folder: str | None = None
    arguments: tuple[str, ...] = ()


class LaunchAgent:
    """The macOS launchd agent in ~/Library/LaunchAgents (S006-8.3)."""

    def __init__(self, home: Path, uid: int, run: Runner = run_command):
        self.home = home
        self.uid = uid
        self._run = run

    @property
    def path(self) -> Path:
        return self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    @property
    def _target(self) -> str:
        return f"gui/{self.uid}/{LABEL}"

    def install(self, job: Job) -> Path:
        """Write the agent and load it, replacing an earlier one. No fetch runs now."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        job.log.parent.mkdir(parents=True, exist_ok=True)          # launchd doesn't create the log's folder
        self.path.write_bytes(job.plist())
        self._run(["launchctl", "bootout", self._target])        # "not loaded" is fine
        done = self._run(["launchctl", "bootstrap", f"gui/{self.uid}", str(self.path)])
        if done.returncode != 0:
            raise ScheduleError(f"launchctl could not load {self.path}: {(done.stderr or done.stdout).strip()}")
        return self.path

    def remove(self) -> bool:
        """Unload and delete the agent. False if there was none."""
        existed = self.path.exists()
        self._run(["launchctl", "bootout", self._target])
        if existed:
            self.path.unlink()
        return existed

    def status(self) -> AgentStatus:
        if not self.path.exists():
            return AgentStatus(installed=False)
        data = plistlib.loads(self.path.read_bytes())
        loaded = self._run(["launchctl", "print", self._target]).returncode == 0
        interval = data.get("StartInterval")
        return AgentStatus(True, loaded, interval // 60 if isinstance(interval, int) else None,
                           data.get("WorkingDirectory"), tuple(data.get("ProgramArguments", ())))

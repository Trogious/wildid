"""Several launches, one run.

Windows starts a separate program for every file selected when a right-click command is
chosen. So that twenty selected photos become one run in one window, each launch leaves its
path in a queue folder, and the launches settle between themselves who collects them:

- every launch writes its path as one small file, then tries to take a lock (a directory:
  creating one is atomic on every system);
- the launch that gets the lock waits until no new path has arrived for a moment, takes all
  of them, releases the lock and goes on to do the work;
- a launch that does not get the lock leaves only once its own file has been taken. If the
  collector released the lock before taking it, that launch gets the lock itself and collects
  what is left. A path is therefore never lost; at worst a late one opens a second window.

Standard library only, and nothing heavy is imported: most launches end in this module.
"""

from __future__ import annotations

import os
import secrets
import time
from collections.abc import Callable
from pathlib import Path

QUEUE_DIR = "explorer-queue"
LOCK_NAME = "collecting.lock"
SUFFIX = ".path"

QUIET_S = 0.6  # no new path for this long: the selection has arrived
CAP_S = 15.0  # never collect for longer than this
STALE_LOCK_S = 30.0  # a lock this old belongs to a launch that died
STALE_PATH_S = 120.0  # a queued path this old belongs to a run that never happened
POLL_S = 0.05


def queue_dir() -> Path:
    from wildid.constants import cache_dir

    return cache_dir() / QUEUE_DIR


def _age(path: Path, now: float) -> float | None:
    try:
        return now - path.stat().st_mtime
    except OSError:
        return None


def post(folder: Path, path: str) -> Path:
    """Queue one path. The file appears complete or not at all (written aside, then renamed)."""
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns():020d}-{os.getpid()}-{secrets.token_hex(4)}"
    final = folder / (name + SUFFIX)
    temporary = folder / (name + ".tmp")
    temporary.write_text(path, encoding="utf-8")
    temporary.replace(final)
    return final


def _pending(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.suffix == SUFFIX)
    except OSError:
        return []


def _take(folder: Path, wall: Callable[[], float]) -> list[str]:
    """Read and remove everything queued; paths left behind by an older run are dropped."""
    now = wall()
    paths: list[str] = []
    for item in _pending(folder):
        age = _age(item, now)
        try:
            text = item.read_text(encoding="utf-8")
            item.unlink()
        except OSError:
            continue  # another collector was quicker
        if age is not None and age > STALE_PATH_S:
            continue
        if text and text not in paths:
            paths.append(text)
    return paths


class Collector:
    """The launch that holds the lock. `collect()` waits for the selection to arrive, takes
    it and releases the lock; until then every other launch waits for this one."""

    def __init__(
        self,
        folder: Path,
        lock: Path,
        *,
        quiet_s: float,
        cap_s: float,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
        wall: Callable[[], float],
    ) -> None:
        self._folder = folder
        self._lock = lock
        self._quiet_s = quiet_s
        self._cap_s = cap_s
        self._clock = clock
        self._sleep = sleep
        self._wall = wall
        self._done = False

    def collect(self) -> list[str]:
        """The paths of this run, sorted by file name. Call once."""
        if self._done:
            raise RuntimeError("collect() was called twice")
        self._done = True
        try:
            started = self._clock()
            seen = {p.name for p in _pending(self._folder)}
            still_since = started
            while True:
                now = self._clock()
                if now - still_since >= self._quiet_s or now - started >= self._cap_s:
                    break
                self._sleep(POLL_S)
                current = {p.name for p in _pending(self._folder)}
                if current != seen:
                    seen = current
                    still_since = self._clock()
            paths = _take(self._folder, self._wall)
        finally:
            self.release()
        return sorted(paths, key=lambda p: (os.path.basename(p).casefold(), p))

    def release(self) -> None:
        try:
            os.rmdir(self._lock)
        except OSError:
            pass


def claim(
    path: str,
    *,
    folder: Path | None = None,
    quiet_s: float = QUIET_S,
    cap_s: float = CAP_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    wall: Callable[[], float] = time.time,
) -> Collector | None:
    """Queue `path` and settle who collects.

    Returns a Collector when this launch is the one, at once for the first launch of a
    selection, so that it can show its window while the rest arrives. Returns None when
    another launch has taken this one's path and there is nothing left to do here."""
    folder = folder or queue_dir()
    mine = post(folder, path)
    lock = folder / LOCK_NAME
    while True:
        try:
            os.mkdir(lock)
        except FileExistsError:
            if not mine.exists():
                return None  # taken by the launch that is collecting
            age = _age(lock, wall())
            if age is not None and age > STALE_LOCK_S:
                try:
                    os.rmdir(lock)
                except OSError:
                    pass
                continue
            sleep(POLL_S)
            continue
        collector = Collector(
            folder, lock, quiet_s=quiet_s, cap_s=cap_s, clock=clock, sleep=sleep, wall=wall
        )
        if not mine.exists():
            collector.release()
            return None  # taken just before the lock came free
        return collector


def gather(path: str, **options) -> list[str] | None:
    """`claim()` and `collect()` in one call: the paths this launch is to work on, or None."""
    collector = claim(path, **options)
    return collector.collect() if collector is not None else None

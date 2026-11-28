"""Several launches, one run: the gathering step behind the Windows right-click command.
Real processes started at the same time, as Explorer starts them."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from wildid.gather import LOCK_NAME, STALE_LOCK_S, STALE_PATH_S, SUFFIX, claim, gather

LAUNCH = """
import json, sys
from pathlib import Path
from wildid.gather import gather
result = gather(sys.argv[1], folder=Path(sys.argv[2]), quiet_s=float(sys.argv[3]))
print(json.dumps(result))
"""


def launch(path: str, folder: Path, quiet_s: float = 0.4) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", LAUNCH, path, str(folder), str(quiet_s)],
        stdout=subprocess.PIPE,
        text=True,
    )


def outcomes(processes: list[subprocess.Popen]) -> list[list[str] | None]:
    results = []
    for process in processes:
        out, _ = process.communicate(timeout=60)
        assert process.returncode == 0
        results.append(json.loads(out))
    return results


def test_one_launch_gets_its_own_path(tmp_path):
    assert gather("C:/photos/a.arw", folder=tmp_path, quiet_s=0.05) == ["C:/photos/a.arw"]
    assert list(tmp_path.iterdir()) == []  # queue emptied, lock released


@pytest.mark.parametrize("count", [2, 12, 40])
def test_launches_started_together_lose_no_path_and_repeat_none(tmp_path, count):
    paths = [f"D:/Photos/Kenya 2026/DSC{i:05d}.ARW" for i in range(count)]
    results = outcomes([launch(p, tmp_path) for p in paths])
    runs = [r for r in results if r is not None]
    collected = [p for run in runs for p in run]
    assert sorted(collected) == sorted(paths)  # none lost, none twice
    # every launch either ran or was taken; in practice one launch takes them all
    assert len(runs) >= 1
    assert list(tmp_path.glob(f"*{SUFFIX}")) == [] and not (tmp_path / LOCK_NAME).exists()


def test_launches_started_together_end_in_one_run(tmp_path):
    # the point of the exercise; a generous quiet period makes it deterministic here
    paths = [f"/photos/{i:02d}.jpg" for i in range(16)]
    results = outcomes([launch(p, tmp_path, quiet_s=1.5) for p in paths])
    runs = [r for r in results if r is not None]
    assert len(runs) == 1 and runs[0] == sorted(paths)


def test_a_path_that_arrives_after_the_collection_opens_its_own_run(tmp_path):
    first = gather("/photos/a.jpg", folder=tmp_path, quiet_s=0.05)
    second = gather("/photos/b.jpg", folder=tmp_path, quiet_s=0.05)
    assert first == ["/photos/a.jpg"] and second == ["/photos/b.jpg"]


def test_the_collector_has_the_lock_at_once_and_releases_it_with_the_paths(tmp_path):
    collector = claim("/photos/b.jpg", folder=tmp_path, quiet_s=0.2)
    assert collector is not None and (tmp_path / LOCK_NAME).is_dir()
    # a later launch is held until the collector has taken its path, then told to leave
    late = launch("/photos/a.JPG", tmp_path)
    time.sleep(0.3)
    assert late.poll() is None or late.returncode == 0
    assert collector.collect() == ["/photos/a.JPG", "/photos/b.jpg"]  # sorted by file name
    assert outcomes([late]) == [None]
    assert not (tmp_path / LOCK_NAME).exists()
    with pytest.raises(RuntimeError):
        collector.collect()


def test_order_is_by_file_name_then_folder_and_duplicates_are_dropped(tmp_path):
    for path in ("/z/b.jpg", "/a/C.jpg", "/a/c.jpg", "/z/b.jpg", "/m/a.jpg"):
        (tmp_path / f"{time.time_ns()}{SUFFIX}").write_text(path, encoding="utf-8")
    got = gather("/z/b.jpg", folder=tmp_path, quiet_s=0.05)
    assert got == ["/m/a.jpg", "/z/b.jpg", "/a/C.jpg", "/a/c.jpg"]


def test_names_outside_ascii_survive(tmp_path):
    path = "C:/Fotos/Zürich Löwe 2026/größe ñandú 象.ARW"
    assert gather(path, folder=tmp_path, quiet_s=0.05) == [path]


def test_a_lock_left_by_a_launch_that_died_is_taken_over(tmp_path):
    lock = tmp_path / LOCK_NAME
    lock.mkdir(parents=True)
    old = time.time() - STALE_LOCK_S - 5
    os.utime(lock, (old, old))
    assert gather("/photos/a.jpg", folder=tmp_path, quiet_s=0.05) == ["/photos/a.jpg"]


def test_a_path_left_by_a_run_that_never_happened_is_dropped(tmp_path):
    leftover = tmp_path / f"0000{SUFFIX}"
    leftover.write_text("/photos/yesterday.jpg", encoding="utf-8")
    old = time.time() - STALE_PATH_S - 5
    os.utime(leftover, (old, old))
    assert gather("/photos/today.jpg", folder=tmp_path, quiet_s=0.05) == ["/photos/today.jpg"]
    assert not leftover.exists()


def test_collecting_stops_at_the_cap_even_if_paths_keep_arriving(tmp_path):
    ticks = iter(range(10_000))
    arrivals = iter(range(10_000))

    def sleep(_seconds: float) -> None:
        # a new path on every poll: the queue is never still
        (tmp_path / f"x{next(arrivals):05d}{SUFFIX}").write_text("/p/late.jpg", encoding="utf-8")

    got = gather(
        "/p/first.jpg",
        folder=tmp_path,
        quiet_s=5,
        cap_s=20,
        clock=lambda: float(next(ticks)),
        sleep=sleep,
    )
    assert got == ["/p/first.jpg", "/p/late.jpg"]


def test_the_module_imports_nothing_heavy():
    # most launches end in this module: it must start fast
    code = (
        "import sys, wildid.gather; "
        "heavy = [m for m in ('torch', 'PIL', 'numpy', 'tkinter', 'typer', 'rich', 'wildid.cli', "
        "'wildid.serve') if m in sys.modules]; print(heavy)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"

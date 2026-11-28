"""Note every window that appears on the screen for a while. Windows only.

    python watch_windows.py SECONDS OUT.txt

The windows that are there when the watch begins are left out; `OUT.txt.started` is written
once that list is taken, so the caller knows when to start what it wants watched. Then the
screen is looked at every 30 ms, and at the end OUT.txt holds one line for every window that
appeared, even one that was gone again a moment later:

    seconds after the start <TAB> window class <TAB> program <TAB> title

Used by smoke.ps1: the right-click command must open one window and no console window, and a
picture of the screen taken afterwards cannot show a console that only flashed.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [ENUM, wintypes.LPARAM]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def program(pid: int) -> str:
    """The file name of the program behind a process id, or its number when it cannot be
    asked (a process of another user, or one that has ended)."""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return f"pid {pid}"
    try:
        size = wintypes.DWORD(1024)
        name = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            return os.path.basename(name.value)
        return f"pid {pid}"
    finally:
        kernel32.CloseHandle(handle)


def visible() -> dict[int, tuple[str, int, str]]:
    """Every visible top-level window: handle -> (class, process id, title)."""
    found: dict[int, tuple[str, int, str]] = {}

    def each(handle, _lparam):
        if user32.IsWindowVisible(handle):
            title = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(handle, title, 512)
            kind = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(handle, kind, 256)
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
            found[int(handle)] = (kind.value, pid.value, title.value)
        return True

    user32.EnumWindows(ENUM(each), 0)
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    seconds, out = float(argv[0]), argv[1]
    known = set(visible())
    with open(out + ".started", "w", encoding="utf-8") as marker:
        marker.write("watching\n")
    seen: dict[int, tuple[float, str, str, str]] = {}
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        for handle, (kind, pid, title) in visible().items():
            if handle in known:
                continue
            first = seen.get(handle)
            # a window gets its title a moment after it appears: keep the first time seen
            # and the latest title that is not empty
            if first is None:
                seen[handle] = (time.monotonic() - start, kind, program(pid), title)
            elif title and title != first[3]:
                seen[handle] = (first[0], first[1], first[2], title)
        time.sleep(0.03)
    with open(out, "w", encoding="utf-8") as report:
        for at, kind, owner, title in sorted(seen.values()):
            clean = title.replace("\t", " ").replace("\r", " ").replace("\n", " ")
            report.write(f"{at:.2f}\t{kind}\t{owner}\t{clean}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

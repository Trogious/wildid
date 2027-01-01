"""Run the plug-in's plain-Lua suites under Lua 5.1, Lightroom's dialect, through lupa, on any
machine with uv and without a Lua of its own:

    uv run --no-project --with lupa python lrplugin/tests/run_suites.py \
        lrplugin/wildid.lrplugin lrplugin/tests

First every file of the plug-in must load (a syntax check, as `lua5.1 -e "assert(loadfile())"`
did in CI), then each `*_test.lua` suite runs as `lua5.1 <suite> <plugin_dir>` would, with the
plug-in folder as its argument. lr_stub_test.lua needs a live daemon and is left out. A suite
prints its FAIL lines and may end with os.exit(failures); os.exit is replaced so that the code
is read instead of the process ending. Exits non-zero if a file does not load or a suite fails.
"""

from __future__ import annotations

import sys
from pathlib import Path

try:
    from lupa.lua51 import LuaRuntime
except ImportError:  # noqa: BLE001 - LuaJIT speaks the same dialect
    from lupa.luajit21 import LuaRuntime

LEFT_OUT = {"lr_stub_test.lua"}


def loads(plugin: Path) -> list[str]:
    """The plug-in files that do not even load."""
    lua = LuaRuntime()
    bad = []
    for path in sorted(plugin.glob("*.lua")):
        try:
            lua.execute(f"assert(loadfile({path.as_posix()!r}))")
        except Exception as exc:  # noqa: BLE001 - a Lua syntax error is the finding
            bad.append(f"{path.name}: {str(exc)[:200]}")
    return bad


def run(test: Path, plugin: Path) -> tuple[int, str]:
    """One suite's exit status and how it ended."""
    lua = LuaRuntime(unpack_returned_tuples=True)
    code: dict[str, int | None] = {"exit": None}

    def exit_(status=0):
        code["exit"] = int(status) if status is not None else 0
        raise SystemExit(code["exit"])

    g = lua.globals()
    g.arg = lua.table(plugin.as_posix())
    g.os.exit = exit_
    g.package.path = f"{test.parent.as_posix()}/?.lua;{plugin.as_posix()}/?.lua;" + g.package.path
    try:
        lua.execute(test.read_text(encoding="utf-8"))
    except SystemExit as exc:
        return int(exc.code or 0), "os.exit"
    except Exception as exc:  # noqa: BLE001 - a Lua error is a failed suite
        if code["exit"] is not None:  # os.exit raised through a pcall in the suite
            return code["exit"], "os.exit"
        return 1, f"error: {str(exc)[:300]}"
    return 0, "ran through"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    plugin, tests = Path(argv[0]), Path(argv[1])
    bad = loads(plugin)
    for line in bad:
        print(f"does not load: {line}")
    print(f"{len(list(plugin.glob('*.lua')))} plug-in files checked, {len(bad)} failed to load")
    failed = len(bad)
    for test in sorted(tests.glob("*_test.lua")):
        if test.name in LEFT_OUT:
            continue
        status, how = run(test, plugin)
        print(f"{'ok  ' if status == 0 else 'FAIL'}  {test.name}  ({how}, status {status})")
        failed += status != 0
    print(f"{failed} failure(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""Write a zip of one folder the way `zip -r -X` does, for a build machine without Info-ZIP
(the owner's Windows PC as a runner): every entry with a Unix mode, so that macOS restores
the executable bits on unzip. Directories and the paths named executable get 755, every
other file 644. Entries are written in sorted order, without extra fields.

    python zipdir.py OUT.zip FOLDER [--executable PATH ...]

Run it from the folder that holds FOLDER; the paths are relative to that folder, FOLDER
included. build.sh calls it only where `zip` is missing.
"""

from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

UNIX = 3  # "version made by": the host system whose external attributes carry the mode


def entries(folder: Path) -> list[Path]:
    """The folder, then everything in it, in the byte order of the paths: the same archive
    from every system (a Path sorts case-blind on Windows)."""
    return [folder] + sorted(folder.rglob("*"), key=lambda p: p.as_posix())


def write(out: Path, folder: Path, executables: set[str]) -> int:
    missing = sorted(e for e in executables if not (Path(e).is_file()))
    if missing:
        print(f"zipdir.py: not a file, so it cannot be executable: {', '.join(missing)}")
        return 1
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in entries(folder):
            name = path.as_posix()
            if path.is_dir():
                info = zipfile.ZipInfo(name + "/")
                info.create_system = UNIX
                info.external_attr = (0o40755 << 16) | 0x10  # a directory, for Windows too
                archive.writestr(info, b"")
            else:
                info = zipfile.ZipInfo.from_file(path, name)
                info.create_system = UNIX
                info.compress_type = zipfile.ZIP_DEFLATED
                mode = 0o100755 if name in executables else 0o100644
                info.external_attr = mode << 16
                archive.writestr(info, path.read_bytes())
            count += 1
    return 0 if count else 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out")
    parser.add_argument("folder")
    parser.add_argument("--executable", nargs="*", default=[], metavar="PATH")
    args = parser.parse_args(argv)
    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"zipdir.py: not a folder: {folder}")
        return 1
    return write(Path(args.out), folder, {Path(e).as_posix() for e in args.executable})


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

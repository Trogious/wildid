"""The self-hosted mode of the release and website workflows (owner, 2027-01-01, when the
hosted minutes ran out): with the repository variable WILDID_RUNNER set to a runner label, every
job runs on that runner, the owner's Windows 11 PC, and the steps are written so that they run
there as well as on GitHub's machines. The variable unset, nothing changes for GitHub's runners.
"""

from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
PAGES = ROOT / ".github" / "workflows" / "pages.yml"


def _workflow(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_every_release_job_moves_to_the_owners_runner_with_the_variable():
    jobs = _workflow(RELEASE)["jobs"]
    hosted = {
        "lua-tests": "ubuntu-latest",
        "python-tests": "ubuntu-latest",
        "build-windows": "windows-latest",
        "build-macos": "ubuntu-latest",
        "release": "ubuntu-latest",
    }
    for job, default in hosted.items():
        assert jobs[job]["runs-on"] == f"${{{{ vars.WILDID_RUNNER || '{default}' }}}}", job
    # the macOS smoke goes to a Mac of the owner's when one is registered, never to the PC
    mac = jobs["python-tests-macos"]
    assert mac["runs-on"] == "${{ vars.WILDID_MACOS_RUNNER || 'macos-15' }}"
    assert mac["if"] == "${{ !vars.WILDID_RUNNER || vars.WILDID_MACOS_RUNNER }}"
    # the release tolerates a missing smoke in that one case only
    release = jobs["release"]["if"]
    assert "needs.python-tests-macos.result == 'success'" in release
    skipped = (
        "(needs.python-tests-macos.result == 'skipped'"
        " && vars.WILDID_RUNNER && !vars.WILDID_MACOS_RUNNER)"
    )
    assert skipped in release
    assert jobs["release"]["needs"] == [
        "build-windows", "build-macos", "lua-tests", "python-tests", "python-tests-macos",
    ]  # fmt: skip


def test_the_release_steps_run_on_a_windows_runner_too():
    text = RELEASE.read_text(encoding="utf-8")
    workflow = _workflow(RELEASE)
    assert workflow["defaults"] == {"run": {"shell": "bash"}}
    # Python through uv, never a `python3` of the machine (on the owner's PC it is the Store's
    # stub); the macOS smoke keeps its python3, it runs on a Mac only
    for job, body in workflow["jobs"].items():
        for step in body["steps"]:
            run = str(step.get("run", ""))
            if job == "python-tests-macos":
                continue
            assert not re.search(r"(?<!--no-project )\bpython3?\s+installer/", run), (job, run)
            assert "apt-get" not in run, (job, run)
    assert "uv run --no-project python installer/set_version.py" in text
    assert "uv run --no-project --with lupa python lrplugin/tests/run_suites.py" in text
    # the Linux clean-up stays on GitHub's Linux runner
    steps = workflow["jobs"]["python-tests"]["steps"]
    free = next(s for s in steps if "Free disk" in s.get("name", ""))
    assert free["if"] == "runner.os == 'Linux' && !vars.WILDID_RUNNER"
    # Inno Setup from the runner image or from the user's profile; chocolatey only where it is
    inno = next(s for s in workflow["jobs"]["build-windows"]["steps"] if s.get("id") == "inno")
    assert r"$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" in inno["run"]
    assert "Get-Command choco" in inno["run"]
    windows = workflow["jobs"]["build-windows"]["steps"]
    build = next(s for s in windows if "build.ps1" in s.get("run", ""))
    assert "-Iscc" in build["run"]
    # uv's cache: the action's default (on for GitHub's runners, off on a self-hosted one)
    assert "enable-cache" not in text


def test_the_website_job_moves_with_the_same_variable():
    job = _workflow(PAGES)["jobs"]["deploy"]
    assert job["runs-on"] == "${{ vars.WILDID_RUNNER || 'ubuntu-latest' }}"
    assert job["defaults"] == {"run": {"shell": "bash"}}


def test_the_lua_suites_run_through_lupa_where_there_is_no_lua():
    runner = ROOT / "lrplugin" / "tests" / "run_suites.py"
    text = runner.read_text(encoding="utf-8")
    assert "lupa.lua51" in text and "lr_stub_test.lua" in text
    # the files it leaves out are exactly the one that needs a daemon
    suites = {p.name for p in (ROOT / "lrplugin" / "tests").glob("*_test.lua")}
    assert "lr_stub_test.lua" in suites and len(suites) == 9


def test_build_sh_writes_the_zip_itself_where_zip_is_missing(tmp_path):
    build = (ROOT / "installer" / "macos" / "build.sh").read_text(encoding="utf-8")
    assert "if command -v zip >/dev/null 2>&1; then" in build
    assert 'uv run --no-project python "$HERE/zipdir.py"' in build
    executables = ("uv", "install.sh", "uninstall.sh", "bin/wildid", "bin/wildid-setup",
                   "bin/wildid-server-start")  # fmt: skip
    for name in executables:
        assert f'"$NAME/{name}"' in build, name  # named executable for the fallback
    # zipdir.py: Unix modes in the entries, 755 for the executables and folders, 644 otherwise
    folder = tmp_path / "WildID-0.0.0-macos-arm64"
    (folder / "bin").mkdir(parents=True)
    (folder / "uv").write_bytes(b"\x7fELF")
    (folder / "bin" / "wildid").write_text("#!/bin/bash\n")
    (folder / "README-macOS.md").write_text("# WildID\n")
    out = tmp_path / "out.zip"
    result = subprocess.run(
        [sys.executable, str(ROOT / "installer" / "macos" / "zipdir.py"), str(out), folder.name,
         "--executable", f"{folder.name}/uv", f"{folder.name}/bin/wildid"],
        cwd=tmp_path, capture_output=True, text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
    with zipfile.ZipFile(out) as archive:
        modes = {i.filename: (i.external_attr >> 16, i.create_system) for i in archive.infolist()}
    prefix = folder.name
    assert modes[f"{prefix}/"] == (0o40755, 3) and modes[f"{prefix}/bin/"] == (0o40755, 3)
    assert modes[f"{prefix}/uv"] == (0o100755, 3) and modes[f"{prefix}/bin/wildid"] == (0o100755, 3)
    assert modes[f"{prefix}/README-macOS.md"] == (0o100644, 3)
    # the paths in byte order, the same from every system
    order = ["/", "/README-macOS.md", "/bin/", "/bin/wildid", "/uv"]
    assert list(modes) == [prefix + tail for tail in order]
    # a path named executable that is not there is an error, not a silent 644
    bad = subprocess.run(
        [sys.executable, str(ROOT / "installer" / "macos" / "zipdir.py"), str(tmp_path / "bad.zip"),
         folder.name, "--executable", f"{folder.name}/missing"],
        cwd=tmp_path, capture_output=True, text=True,
    )  # fmt: skip
    assert bad.returncode == 1 and "missing" in bad.stdout

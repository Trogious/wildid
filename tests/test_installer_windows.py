"""The Windows installer script, read as text: Inno Setup cannot be run here. What is checked
is what would otherwise drift without anyone noticing: the right-click command must exist for
exactly the file types the engine reads, and must start the module that exists."""

from __future__ import annotations

import re
from pathlib import Path

from wildid import explorer
from wildid.constants import DEFAULT_EXTENSIONS

ROOT = Path(__file__).parent.parent
ISS = (ROOT / "installer" / "windows" / "wildid.iss").read_text(encoding="utf-8")
KEY = r"Software\Classes\SystemFileAssociations\.{ext}\shell\WildID.Identify"
# conhost --headless: the environment's pythonw.exe is a console program (uv's launcher) and
# would otherwise bring a console window along. The full path keeps a file named conhost.exe
# in the photo's own folder from being started instead. It is written out and quoted: Windows
# rewrites a value that begins with %SystemRoot%\System32 to SysWOW64 when a 32-bit program
# such as Setup stores it, and there is no conhost.exe there.
COMMAND = (
    r'""{win}\System32\conhost.exe"" --headless'
    r' ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1""'
)


def section(name: str) -> list[str]:
    """The entries of one [Section], continuation lines joined, comments dropped."""
    body = re.split(rf"^\[{name}\]\s*$", ISS, maxsplit=1, flags=re.MULTILINE)[1]
    body = re.split(r"^\[[A-Za-z]+\]\s*$", body, maxsplit=1, flags=re.MULTILINE)[0]
    lines = []
    for line in body.replace("\\\n", " ").splitlines():
        line = line.strip()
        if line and not line.startswith(";"):
            lines.append(line)
    return lines


def parameters(entry: str) -> dict[str, str]:
    """`Name: value; Name: "value"` as a dict; quoted values keep their doubled quotes."""
    found = re.findall(r'(\w+):\s*("(?:[^"]|"")*"|[^;]*)', entry)
    return {name: value.strip().removeprefix('"').removesuffix('"') for name, value in found}


def test_the_menu_is_a_task_that_is_ticked_unless_unticked():
    (task,) = [parameters(line) for line in section("Tasks")]
    assert task["Name"] == "explorermenu"
    assert '""Identify species with WildID""' in task["Description"]
    assert "Flags" not in task  # `unchecked` would make it opt-in


def test_every_file_type_the_engine_reads_gets_the_command_and_no_other():
    entries = [parameters(line) for line in section("Registry")]
    by_key: dict[str, list[dict[str, str]]] = {}
    for entry in entries:
        assert entry["Root"] == "HKCU"  # this user only: the installer never asks for elevation
        assert entry["Tasks"] == "explorermenu"
        by_key.setdefault(entry["Subkey"], []).append(entry)
    expected = set()
    for ext in DEFAULT_EXTENSIONS:
        key = KEY.format(ext=ext)
        expected |= {key, key + r"\command"}
        label, select = by_key[key]
        assert label["ValueName"] == "" and label["ValueData"] == "Identify species with WildID"
        assert label["Flags"] == "uninsdeletekey"  # uninstalling removes the command
        assert select["ValueName"] == "MultiSelectModel" and select["ValueData"] == "Player"
        (command,) = by_key[key + r"\command"]
        assert command["ValueName"] == "" and command["ValueData"] == COMMAND
        assert command["ValueType"] == "string"
        assert "%" not in command["ValueData"].replace('""%1""', "")  # no variable to rewrite
    assert set(by_key) == expected
    assert len(entries) == 3 * len(DEFAULT_EXTENSIONS)


def test_unticking_the_box_later_removes_the_command_for_the_same_file_types():
    (listed,) = re.findall(r"Rest := '([a-z0-9,]+)';", ISS)
    assert listed.split(",") == list(DEFAULT_EXTENSIONS)
    assert "if not WizardIsTaskSelected('explorermenu') then" in ISS
    assert r"'Software\Classes\SystemFileAssociations\.' + Ext + '\shell\WildID.Identify'" in ISS


def test_the_command_starts_a_module_that_exists_with_the_interpreter_the_server_uses():
    assert callable(explorer.main)
    launcher = (ROOT / "installer" / "windows" / "launchers" / "wildid-server-start.cmd").read_text(
        encoding="utf-8"
    )
    assert r"app\.venv\Scripts\pythonw.exe" in launcher


def test_an_environment_folder_without_a_python_is_cleared_before_uv_sync():
    # An uninstall while the server ran leaves Scripts\pythonw.exe behind; uv refuses that
    # folder ("not a valid Python environment") and Setup would still report success.
    code = ISS.split("[Code]", 1)[1]
    clear = code.split("procedure ClearBrokenEnvironment();", 1)[1].split("end;\n\n", 1)[0]
    assert r"ExpandConstant('{app}\app\.venv')" in clear
    assert r"not FileExists(Venv + '\Scripts\python.exe')" in clear  # pythonw.exe is not enough
    assert "DelTree(Venv, True, True, True)" in clear
    steps = code.split("procedure CurStepChanged", 1)[1]
    before_sync, after_sync = steps.split("if CurStep = ssPostInstall then", 1)
    assert "if CurStep = ssInstall then" in before_sync
    assert "ClearBrokenEnvironment();" in before_sync
    # and when the environment is still missing afterwards, the installation says so
    assert r"not FileExists(ExpandConstant('{app}\app\.venv\Scripts\python.exe'))" in after_sync
    assert "if not WizardSilent() then" in after_sync and "mbError" in after_sync
    # the check script asks for the same file
    smoke = (ROOT / "installer" / "windows" / "smoke" / "smoke.ps1").read_text(encoding="ascii")
    assert 'throw "the environment was not created: $py"' in smoke


def test_a_silent_installation_does_not_open_the_setup_wizard():
    (wizard,) = [parameters(line) for line in section("Run") if "wildid-setup.cmd" in line]
    assert set(wizard["Flags"].split()) == {"postinstall", "nowait", "skipifsilent"}


def test_the_windows_check_is_started_by_hand_and_cannot_publish_anything():
    import yaml

    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "windows-smoke.yml").read_text(encoding="utf-8")
    )
    assert list(workflow[True]) == ["workflow_dispatch"]  # PyYAML reads the key `on` as True
    assert workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["smoke"]["steps"]
    assert any("smoke.ps1 -FullCycle" in str(step.get("run", "")) for step in steps)
    # nothing in the release workflow waits for it
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "windows-smoke" not in release and "smoke.ps1" not in release


def test_the_check_script_looks_for_what_the_installer_writes():
    script = (ROOT / "installer" / "windows" / "smoke" / "smoke.ps1").read_bytes()
    assert all(byte < 128 for byte in script)  # Windows PowerShell 5.1 reads it as ANSI
    text = script.decode("ascii")
    assert '$verb = "Identify species with WildID"' in text
    assert r"HKCU:\Software\Classes\SystemFileAssociations\.$ext\shell\WildID.Identify" in text
    assert "-m wildid.explorer" in text and "explorermenu" in text

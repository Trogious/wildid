; WildID per-user installer (Inno Setup 6). Build with installer/windows/build.ps1,
; which stages payload\ (uv.exe + the locked project + the Lightroom plugin) first.
; Unsigned (plan L14); signing is a phase-P concern.

#define MyAppName "WildID"
#ifndef MyAppVersion
  #define MyAppVersion "0.2.0"
#endif

[Setup]
AppId={{8C1D4A77-3C2B-4F6E-9A64-2D5B7E1F0C21}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=wildid
DefaultDirName={localappdata}\Programs\WildID
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
OutputDir=output
OutputBaseFilename=WildID-Setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; Inno Setup 6.7+ enables Windows' RedirectionGuard on Setup and its [Run] children inherit it:
; they then cannot follow NTFS junctions created by a non-elevated user, and uv's managed
; Python alias directory (%APPDATA%\uv\python\cpython-3.14-windows-x86_64-none) is exactly
; that, so `uv sync` failed with "untrusted mount point" (os error 448) on Windows 11 25H2.
; This is a per-user installer writing only into the user's own profile; the hardening buys
; nothing here. Revisit if the installer ever needs elevation.
RedirectionGuard=no

[Files]
Source: "payload\uv.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "payload\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "launchers\wildid.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "launchers\wildid-setup.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "launchers\wildid-server-start.cmd"; DestDir: "{app}"; Flags: ignoreversion
; Lightroom Classic auto-loads plugins from the per-user Modules folder: no Plug-in Manager step.
Source: "payload\wildid.lrplugin\*"; DestDir: "{userappdata}\Adobe\Lightroom\Modules\wildid.lrplugin"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\WildID\WildID Setup"; Filename: "{app}\wildid-setup.cmd"; WorkingDir: "{app}"
Name: "{userprograms}\WildID\WildID Server"; Filename: "{app}\wildid-server-start.cmd"; WorkingDir: "{app}"

[Tasks]
; ADR 0009, decision 6: a checkbox, ticked unless the user unticks it. Setup remembers the
; choice for the next installation over this one.
Name: "explorermenu"; Description: "Add ""Identify species with WildID"" to the right-click menu of photo files"; GroupDescription: "Windows Explorer:"

[Registry]
; The right-click command, for this user only and for every file type the engine reads
; (wildid.constants.DEFAULT_EXTENSIONS; tests/test_installer_windows.py keeps the two lists the
; same). SystemFileAssociations adds a command to a file type whichever program opens it.
; MultiSelectModel=Player lifts Explorer's limit from 15 selected files to 100; Explorer still
; starts the command once per file, and wildid.gather makes one run of them.
; The environment's pythonw.exe is uv's launcher and a console program (installer/README.md,
; "Known Windows behaviour"): started by Explorer as it is, it would open a console window that
; stays for as long as the result window does. "conhost.exe --headless" gives it a console
; without a window. conhost.exe is named by its full path: a bare name would be looked for in
; the photo's folder first. The path is written out and quoted ({win}\System32) on purpose.
; Setup is a 32-bit program: {sys} is SysWOW64 for it, and a value that begins with
; %SystemRoot%\System32 is rewritten to SysWOW64 by Windows when a 32-bit program stores it
; (seen on the first run of the Windows check), and SysWOW64 holds no conhost.exe.
; Removing the keys on uninstall is uninsdeletekey's job; removing them when the box is
; unticked on a later installation is RemoveExplorerMenu's.
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.jpg\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.jpg\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.jpg\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.jpeg\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.jpeg\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.jpeg\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.png\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.png\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.png\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.tif\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.tif\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.tif\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.tiff\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.tiff\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.tiff\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.arw\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.arw\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.arw\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.cr2\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.cr2\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.cr2\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.cr3\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.cr3\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.cr3\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.dng\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.dng\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.dng\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.nef\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.nef\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.nef\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.orf\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.orf\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.orf\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.raf\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.raf\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.raf\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.rw2\shell\WildID.Identify"; ValueType: string; ValueName: ""; ValueData: "Identify species with WildID"; Flags: uninsdeletekey; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.rw2\shell\WildID.Identify"; ValueType: string; ValueName: "MultiSelectModel"; ValueData: "Player"; Tasks: explorermenu
Root: HKCU; Subkey: "Software\Classes\SystemFileAssociations\.rw2\shell\WildID.Identify\command"; ValueType: string; ValueName: ""; ValueData: """{win}\System32\conhost.exe"" --headless ""{app}\app\.venv\Scripts\pythonw.exe"" -m wildid.explorer ""%1"""; Tasks: explorermenu

[Run]
; Resolve the locked Python environment (uv also provisions the pinned Python itself).
; PyTorch is several GB: needs the network; progress shows in the console window.
; An environment folder left without a Python (see ClearBrokenEnvironment) is removed
; before this runs: uv refuses such a folder instead of creating the environment anew.
Filename: "{app}\uv.exe"; Parameters: "sync --frozen --project ""{app}\app"""; \
  StatusMsg: "Installing the Python environment (several GB, needs the network)..."; \
  Flags: waituntilterminated
Filename: "{app}\wildid-setup.cmd"; Description: "Run the WildID setup wizard now (model download and offline check)"; \
  Flags: postinstall nowait skipifsilent

[UninstallDelete]
; The env and compiled caches live under {app}; model + geo caches survive on purpose
; (%LOCALAPPDATA%\wildid and the Hugging Face cache) so a reinstall needs no re-download.
Type: filesandordirs; Name: "{app}"
Type: filesandordirs; Name: "{userappdata}\Adobe\Lightroom\Modules\wildid.lrplugin"

[Code]
function JsonPath(const S: String): String;
var
  T: String;
begin
  T := S;
  StringChangeEx(T, '\', '\\', True);
  Result := T;
end;

{ The right-click command of every file type, for an installation with the box unticked over
  one that had it ticked. The list is wildid.constants.DEFAULT_EXTENSIONS, as in [Registry]. }
procedure RemoveExplorerMenu();
var
  Rest, Ext: String;
  P: Integer;
begin
  Rest := 'jpg,jpeg,png,tif,tiff,arw,cr2,cr3,dng,nef,orf,raf,rw2';
  while Rest <> '' do
  begin
    P := Pos(',', Rest);
    if P = 0 then
    begin
      Ext := Rest;
      Rest := '';
    end
    else
    begin
      Ext := Copy(Rest, 1, P - 1);
      Rest := Copy(Rest, P + 1, Length(Rest));
    end;
    RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,
      'Software\Classes\SystemFileAssociations\.' + Ext + '\shell\WildID.Identify');
  end;
end;

{ The environment folder as an uninstall leaves it when the WildID server was running: the
  files in use stay behind, Scripts\pythonw.exe among them, and the next installation's
  uv sync then refuses the folder ("not a valid Python environment": no python.exe) instead
  of creating the environment anew, while Setup reports success. Seen on 2026-11-28 when
  installing over the remains of an installation removed a month before. A folder that holds
  a python.exe is left to uv. }
procedure ClearBrokenEnvironment();
var
  Venv: String;
begin
  Venv := ExpandConstant('{app}\app\.venv');
  if DirExists(Venv) and not FileExists(Venv + '\Scripts\python.exe') then
  begin
    Log('WildID: removing an environment folder that has no Python: ' + Venv);
    if not DelTree(Venv, True, True, True) then
      Log('WildID: could not remove ' + Venv + ' (a file in use?); uv sync will refuse it');
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  PluginDir, Content: String;
begin
  if CurStep = ssInstall then
    ClearBrokenEnvironment();
  if CurStep = ssPostInstall then
  begin
    { The [Run] entry has created the environment by now. Setup cannot fail on a [Run]
      exit code, so when it is not there (no network, a folder that could not be cleared)
      say so here instead of reporting success. }
    if not FileExists(ExpandConstant('{app}\app\.venv\Scripts\python.exe')) then
    begin
      Log('WildID: the Python environment was not created (uv sync failed)');
      if not WizardSilent() then
        MsgBox('The Python environment could not be installed.' + #13#10#13#10
          + 'Check the network connection, then start "WildID Setup" from the Start menu: '
          + 'it installs the environment again.', mbError, MB_OK);
    end;
    if not WizardIsTaskSelected('explorermenu') then
      RemoveExplorerMenu();
    { engine.json tells the Lightroom plugin where the engine and its cache live. }
    PluginDir := ExpandConstant('{userappdata}\Adobe\Lightroom\Modules\wildid.lrplugin');
    Content := '{' + #13#10
      + '  "start": "' + JsonPath(ExpandConstant('{app}\wildid-server-start.cmd')) + '",' + #13#10
      + '  "cli": "' + JsonPath(ExpandConstant('{app}\wildid.cmd')) + '",' + #13#10
      + '  "cacheDir": "' + JsonPath(ExpandConstant('{localappdata}\wildid\Cache')) + '"' + #13#10
      + '}' + #13#10;
    if not SaveStringToFile(PluginDir + '\engine.json', Content, False) then
      Log('WildID: could not write engine.json into ' + PluginDir);
  end;
end;

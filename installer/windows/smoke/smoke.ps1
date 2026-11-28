# Check the Windows right-click command on a real Windows (ADR 0009).
#
#   powershell -ExecutionPolicy Bypass -File smoke.ps1 -Shots C:\Temp\wildid-smoke
#       Looks at the WildID that is installed on this machine: the registry, what Explorer
#       offers for a photo, the window on three photos started at once, and the window with
#       sample answers. It installs and removes nothing. The window process it starts is
#       closed again; a running WildID server is left alone.
#
#   ... -FullCycle [-Installer path\to\WildID-Setup-x.exe]
#       For a throw-away machine such as a CI runner: installs with the box ticked, runs the
#       same checks, installs again with the box unticked, then ticked, and UNINSTALLS WildID
#       at the end. Never use it on a machine whose WildID you want to keep.
#
# Pictures of the screen and the installer logs go to -Shots. Plain ASCII on purpose, and no
# PowerShell 7 syntax: Windows PowerShell 5.1 must be able to run this.

param(
    [string]$Shots = (Join-Path $PWD "wildid-smoke"),
    [string]$Installer = "",
    [switch]$FullCycle
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = (Resolve-Path (Join-Path $here "..\..\..")).Path
$app = Join-Path $env:LOCALAPPDATA "Programs\WildID"
$py = Join-Path $app "app\.venv\Scripts\python.exe"
$pyw = Join-Path $app "app\.venv\Scripts\pythonw.exe"
$verb = "Identify species with WildID"
$script:Exts = $null
$script:Failures = @()
$script:Photos = $null
New-Item -ItemType Directory -Force $Shots | Out-Null

function Step([string]$text) {
    Write-Host ""
    Write-Host "== $text"
}

function Check([string]$text, [scriptblock]$body) {
    # one check; a failure is noted and the next check still runs
    Step $text
    try {
        & $body
    } catch {
        $script:Failures += ($text + ": " + $_.Exception.Message)
        Write-Host ("FAILED: " + $_.Exception.Message)
    }
}

function Get-Extensions {
    if ($null -eq $script:Exts) {
        $text = & $py -c "from wildid.constants import DEFAULT_EXTENSIONS; print(','.join(DEFAULT_EXTENSIONS))"
        if ($LASTEXITCODE -ne 0) { throw "could not ask the engine for its file types" }
        $script:Exts = ([string]$text).Trim().Split(",")
        if ($script:Exts.Count -lt 13) { throw "unexpected list of file types: $text" }
    }
    return $script:Exts
}

function Get-VerbKey([string]$ext) {
    return "HKCU:\Software\Classes\SystemFileAssociations\.$ext\shell\WildID.Identify"
}

function Assert-Registered {
    $expected = '"' + (Join-Path $env:SystemRoot "System32\conhost.exe") + '" --headless "' + $pyw + '" -m wildid.explorer "%1"'
    if (-not (Test-Path (Join-Path $env:SystemRoot "System32\conhost.exe"))) { throw "there is no conhost.exe in System32" }
    foreach ($ext in (Get-Extensions)) {
        $key = Get-VerbKey $ext
        if (-not (Test-Path -LiteralPath "$key\command")) { throw "${ext}: the command is not registered ($key)" }
        $label = (Get-Item -LiteralPath $key).GetValue("")
        $multi = (Get-Item -LiteralPath $key).GetValue("MultiSelectModel")
        $command = (Get-Item -LiteralPath "$key\command").GetValue("")
        if ($label -ne $verb) { throw "${ext}: the label is '$label'" }
        if ($multi -ne "Player") { throw "${ext}: MultiSelectModel is '$multi'" }
        if ($command -ne $expected) { throw "${ext}: the command is '$command', expected '$expected'" }
    }
    Write-Host ("registered for: " + ((Get-Extensions) -join ", "))
    Write-Host ("the command: " + $expected)
}

function Assert-NotRegistered {
    foreach ($ext in (Get-Extensions)) {
        if (Test-Path -LiteralPath (Get-VerbKey $ext)) { throw "${ext}: the command is still registered" }
    }
    Write-Host "the command is registered for no file type"
}

function New-Photos {
    $dir = Join-Path $Shots "photos"
    New-Item -ItemType Directory -Force $dir | Out-Null
    $bear = Join-Path $dir "bear.jpg"
    Copy-Item (Join-Path $repo "tests\fixtures\bear.jpg") $bear -Force
    $code = "import sys; from PIL import Image; im = Image.open(sys.argv[1]); " +
        "im.save(sys.argv[2]); im.save(sys.argv[3], compression='tiff_lzw')"
    & $py -c $code $bear (Join-Path $dir "bear as png.png") (Join-Path $dir "bear as tiff.tif")
    if ($LASTEXITCODE -ne 0) { throw "could not write the sample photos" }
    Set-Content -Path (Join-Path $dir "notes.txt") -Value "not a photo"
    return $dir
}

function Get-VerbNames($folder, [string]$name) {
    $item = $folder.ParseName($name)
    if ($null -eq $item) { throw "Explorer does not see $name" }
    return @($item.Verbs() | ForEach-Object { ([string]$_.Name) -replace "&", "" })
}

function Assert-Offered([string]$dir) {
    $shell = New-Object -ComObject Shell.Application
    $folder = $shell.NameSpace($dir)
    foreach ($name in @("bear.jpg", "bear as png.png", "bear as tiff.tif")) {
        $names = Get-VerbNames $folder $name
        if ($names -notcontains $verb) {
            throw ("${name}: Explorer does not offer '$verb'. It offers: " + ($names -join " | "))
        }
    }
    $other = Get-VerbNames $folder "notes.txt"
    if ($other -contains $verb) { throw "notes.txt: the command is offered for a file type the engine does not read" }
    Write-Host "Explorer offers '$verb' for the three photos and not for notes.txt"
}

function Save-Screen([string]$name) {
    $path = Join-Path $Shots $name
    & $py -c "import sys; from PIL import ImageGrab; ImageGrab.grab(all_screens=True).save(sys.argv[1])" $path
    if ($LASTEXITCODE -ne 0) { Write-Warning "no picture of the screen: $name" } else { Write-Host "picture: $path" }
}

function Get-WildidProcesses([string]$pattern) {
    return @(Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" |
        Where-Object { $_.CommandLine -like $pattern })
}

function Stop-Wildid([string]$pattern) {
    foreach ($process in (Get-WildidProcesses $pattern)) {
        Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
    }
}

function Get-EngineState {
    $code = "from wildid import client; h = client.health(); " +
        "print('none' if h is None else 'ready' if h['ready'] else 'error' if h['error'] else 'loading')"
    $text = & $py -c $code
    return ([string]$text).Trim()
}

function Get-Subsystem([string]$exe) {
    # 2 = a windowed program, 3 = a console program (it would bring a console window along)
    $code = "import struct, sys; d = open(sys.argv[1], 'rb').read(4096); " +
        "pe = struct.unpack_from('<I', d, 0x3c)[0]; print(struct.unpack_from('<H', d, pe + 0x5c)[0])"
    $text = & $py -c $code $exe
    return ([string]$text).Trim()
}

function Invoke-Command3([string]$dir) {
    # The command is started through the shell, by its menu entry, once per file and all at
    # once: what Explorer does with a selection of three.
    Write-Host ("the environment's pythonw.exe is of subsystem " + (Get-Subsystem $pyw) + " (2 windowed, 3 console)")
    $shell = New-Object -ComObject Shell.Application
    $folder = $shell.NameSpace($dir)
    $files = @(Get-ChildItem $dir -File | Where-Object { $_.Extension -ne ".txt" })
    foreach ($file in $files) {
        $entry = $folder.ParseName($file.Name).Verbs() | Where-Object { (([string]$_.Name) -replace "&", "") -eq $verb }
        if ($null -eq $entry) { throw ("no menu entry to start for " + $file.Name) }
        $entry.DoIt()
    }
    Start-Sleep -Seconds 8
    Save-Screen "1-window-opens.png"
    foreach ($process in (Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*wildid*" -and $_.Name -ne "pwsh.exe" -and $_.Name -ne "powershell.exe" })) {
        Write-Host ("  running: " + $process.Name + " (" + $process.ProcessId + ", parent " + $process.ParentProcessId + ") " + $process.CommandLine)
    }
    foreach ($process in (Get-Process | Where-Object { $_.MainWindowTitle })) {
        Write-Host ("  window: '" + $process.MainWindowTitle + "' of " + $process.ProcessName)
    }
    # one launcher per launch that is still alive; the launcher of the window stays, the others leave
    $windows = @(Get-WildidProcesses "*wildid.explorer*" | Where-Object { $_.ExecutablePath -like "*\.venv\Scripts\pythonw.exe" })
    Write-Host ("launches: " + $files.Count + "; launches that stayed to show a window: " + $windows.Count)
    if ($windows.Count -ne 1) { throw ("expected one window for " + $files.Count + " launches, found " + $windows.Count) }
    $consoles = @(Get-Process | Where-Object { $_.MainWindowTitle -like "*pythonw.exe*" })
    if ($consoles.Count -gt 0) { throw ("a console window came along: " + ($consoles | ForEach-Object { $_.MainWindowTitle }) -join " | ") }
    $shown = @(Get-Process | Where-Object { $_.MainWindowTitle -eq "WildID: identify species" })
    if ($shown.Count -ne 1) { throw ("expected one visible window titled 'WildID: identify species', found " + $shown.Count) }
    $deadline = (Get-Date).AddSeconds(300)
    $state = "none"
    while ((Get-Date) -lt $deadline) {
        $state = Get-EngineState
        if ($state -eq "ready" -or $state -eq "error") { break }
        Start-Sleep -Seconds 3
    }
    Write-Host "engine: $state (ready: the models are downloaded; error: the window says what is missing)"
    if ($state -eq "ready") { Start-Sleep -Seconds 45 } else { Start-Sleep -Seconds 5 }
    Save-Screen "2-window-answer.png"
    if ($state -ne "ready" -and $state -ne "error") { throw "the engine neither loaded its model nor said why not" }
    Stop-Wildid "*wildid.explorer*"
}

function Show-Samples([string]$dir) {
    $files = @(Get-ChildItem $dir -File | Where-Object { $_.Extension -ne ".txt" } | ForEach-Object { $_.FullName })
    $preview = Join-Path $here "preview_window.py"
    & $py $preview (Join-Path $Shots "3-sample-answers.png") @files
    if ($LASTEXITCODE -ne 0) { throw "the preview of the window failed" }
    & $py $preview (Join-Path $Shots "4-sample-refusal.png") @files --state error
    if ($LASTEXITCODE -ne 0) { throw "the preview of the refusal failed" }
}

function Install-Wildid([string[]]$extra) {
    $log = Join-Path $Shots ("install-" + (Get-Date -Format "HHmmss") + ".log")
    $arguments = @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", ('/LOG="' + $log + '"')) + $extra
    $process = Start-Process -FilePath $Installer -ArgumentList $arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        if (Test-Path $log) { Get-Content $log -Tail 60 }
        throw ("the installer ended with exit code " + $process.ExitCode)
    }
    if (-not (Test-Path $pyw)) {
        if (Test-Path $log) { Get-Content $log -Tail 80 }
        throw "the environment was not created: $pyw"
    }
}

function Uninstall-Wildid {
    $uninstaller = Join-Path $app "unins000.exe"
    Start-Process -FilePath $uninstaller -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART") -Wait
    # the uninstaller hands over to a copy of itself and returns at once: wait for the folder
    $deadline = (Get-Date).AddSeconds(240)
    while ((Test-Path $uninstaller) -and ((Get-Date) -lt $deadline)) { Start-Sleep -Seconds 2 }
    if (Test-Path $uninstaller) { throw "the uninstaller did not finish" }
}

if ($FullCycle) {
    if (-not $Installer) {
        $built = Get-ChildItem (Join-Path $here "..\output\WildID-Setup-*.exe") | Sort-Object LastWriteTime | Select-Object -Last 1
        if ($null -eq $built) { throw "no installer in installer\windows\output; build it first (build.ps1)" }
        $Installer = $built.FullName
    }
    Step "install silently; the box for the right-click command is ticked by default"
    Install-Wildid @()
} elseif (-not (Test-Path $pyw)) {
    throw "WildID is not installed at $app. Install it first; -FullCycle is for throw-away machines only."
}

Check "the registry holds the command for every file type the engine reads" { Assert-Registered }

Check "Explorer offers the command for photos" {
    $script:Photos = New-Photos
    Assert-Offered $script:Photos
}

Check "the command on three photos at once gives one window" {
    if ($null -eq $script:Photos) { $script:Photos = New-Photos }
    Invoke-Command3 $script:Photos
}
Stop-Wildid "*wildid.explorer*"

Check "the window with sample answers (made up: no model is asked)" { Show-Samples $script:Photos }

if ($FullCycle) {
    Stop-Wildid "*wildid*"
    Start-Sleep -Seconds 3

    Check "install again with the box unticked: the command goes" {
        Install-Wildid @('/MERGETASKS="!explorermenu"')
        Assert-NotRegistered
    }

    Check "install again with the box ticked: the command is back" {
        Install-Wildid @('/MERGETASKS="explorermenu"')
        Assert-Registered
    }

    Check "uninstall: the command goes with the program" {
        Uninstall-Wildid
        Assert-NotRegistered
        if (Test-Path (Join-Path $app "app")) { throw "the program folder is still there: $app" }
    }
}

Write-Host ""
if ($script:Failures.Count -gt 0) {
    Write-Host "smoke FAILED:"
    foreach ($failure in $script:Failures) { Write-Host ("  " + $failure) }
    exit 1
}
Write-Host "smoke passed"

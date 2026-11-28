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
#   ... -Models
#       Downloads the default model and the detector first (wildid prefetch, about 5 GB), so
#       that the window ends with real answers. Without it, a machine that has no model ends
#       with the window saying what is missing, which is a check of its own.
#
# Pictures of the screen, the list of windows that appeared and the installer logs go to
# -Shots. Plain ASCII on purpose, and no PowerShell 7 syntax: Windows PowerShell 5.1 must be
# able to run this.

param(
    [string]$Shots = (Join-Path $PWD "wildid-smoke"),
    [string]$Installer = "",
    [switch]$FullCycle,
    [switch]$Models
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = (Resolve-Path (Join-Path $here "..\..\..")).Path
$app = Join-Path $env:LOCALAPPDATA "Programs\WildID"
$py = Join-Path $app "app\.venv\Scripts\python.exe"
$pyw = Join-Path $app "app\.venv\Scripts\pythonw.exe"
$verb = "Identify species with WildID"
$title = "WildID: identify species"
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

function Start-Watch([int]$seconds, [string]$name) {
    # every window that appears from now on is noted in a file (watch_windows.py)
    $out = Join-Path $Shots $name
    Remove-Item $out, ($out + ".started") -ErrorAction SilentlyContinue
    $arguments = @(('"' + (Join-Path $here "watch_windows.py") + '"'), $seconds, ('"' + $out + '"'))
    $process = Start-Process -FilePath $py -ArgumentList $arguments -NoNewWindow -PassThru
    $deadline = (Get-Date).AddSeconds(30)
    while ((-not (Test-Path ($out + ".started"))) -and ((Get-Date) -lt $deadline)) { Start-Sleep -Milliseconds 100 }
    if (-not (Test-Path ($out + ".started"))) { throw "the watch on the screen did not start" }
    return @{ Process = $process; Out = $out }
}

function Get-Watched($watch) {
    # what the watch saw: one object per window that appeared
    [void]$watch.Process.WaitForExit(90000)
    Remove-Item ($watch.Out + ".started") -ErrorAction SilentlyContinue
    if (-not (Test-Path $watch.Out)) { throw "the watch on the screen left no report" }
    $seen = @()
    foreach ($line in @(Get-Content -LiteralPath $watch.Out -Encoding UTF8)) {
        $parts = ([string]$line).Split("`t")
        if ($parts.Count -ge 4) {
            $seen += New-Object PSObject -Property @{ At = $parts[0]; Class = $parts[1]; Program = $parts[2]; Title = $parts[3] }
        }
    }
    foreach ($window in $seen) {
        Write-Host ("  appeared after " + $window.At + " s: '" + $window.Title + "' (" + $window.Class + ", " + $window.Program + ")")
    }
    return $seen
}

function Test-Console($window) {
    # a console window, by its class, by the program that owns it or by its title
    $classes = @("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS")
    $programs = @("conhost.exe", "OpenConsole.exe", "WindowsTerminal.exe", "cmd.exe")
    return (($classes -contains $window.Class) -or ($programs -contains $window.Program) -or ($window.Title -like "*python*"))
}

function Get-WindowProblems($seen) {
    # one window of ours, and no console window, not even one that only flashed
    $problems = @()
    $consoles = @($seen | Where-Object { Test-Console $_ })
    if ($consoles.Count -gt 0) {
        $problems += ("a console window appeared: " + (($consoles | ForEach-Object { "'" + $_.Title + "' (" + $_.Program + ")" }) -join " | "))
    }
    $ours = @($seen | Where-Object { $_.Title -eq $title })
    if ($ours.Count -ne 1) { $problems += ("expected one window titled '" + $title + "', saw " + $ours.Count) }
    return $problems
}

function Start-Verb($folder, [string]$name) {
    # the command, started through the shell by its menu entry: what a click on it does
    $entry = $folder.ParseName($name).Verbs() | Where-Object { (([string]$_.Name) -replace "&", "") -eq $verb }
    if ($null -eq $entry) { throw ("no menu entry to start for " + $name) }
    $entry.DoIt()
}

function Close-Window {
    # close the window as a person does, and see that the server outlives it
    $problems = @()
    $shown = @(Get-Process | Where-Object { $_.MainWindowTitle -eq $title })
    if ($shown.Count -ne 1) { $problems += ("expected one open window titled '" + $title + "', found " + $shown.Count) }
    foreach ($process in $shown) { [void]$process.CloseMainWindow() }
    $deadline = (Get-Date).AddSeconds(20)
    while ((@(Get-WildidProcesses "*wildid.explorer*").Count -gt 0) -and ((Get-Date) -lt $deadline)) { Start-Sleep -Milliseconds 500 }
    if (@(Get-WildidProcesses "*wildid.explorer*").Count -gt 0) {
        $problems += "the window did not close when asked to"
        Stop-Wildid "*wildid.explorer*"
    }
    Start-Sleep -Seconds 5
    $state = Get-EngineState
    if ($state -eq "none") {
        $problems += "the server ended with the window; it must stay for the next photos"
    } else {
        Write-Host "the window is closed and the server is still there ($state)"
    }
    return $problems
}

function Invoke-Command3([string]$dir) {
    # The command is started through the shell, by its menu entry, once per file and all at
    # once: what Explorer does with a selection of three.
    Write-Host ("the environment's pythonw.exe is of subsystem " + (Get-Subsystem $pyw) + " (2 windowed, 3 console)")
    $problems = @()
    $shell = New-Object -ComObject Shell.Application
    $folder = $shell.NameSpace($dir)
    $files = @(Get-ChildItem $dir -File | Where-Object { $_.Extension -ne ".txt" })
    $watch = Start-Watch 12 "windows-seen-three-photos.txt"
    foreach ($file in $files) { Start-Verb $folder $file.Name }
    Start-Sleep -Seconds 8
    Save-Screen "1-three-photos-window-opens.png"
    foreach ($process in (Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*wildid*" -and $_.Name -ne "pwsh.exe" -and $_.Name -ne "powershell.exe" })) {
        Write-Host ("  running: " + $process.Name + " (" + $process.ProcessId + ", parent " + $process.ParentProcessId + ") " + $process.CommandLine)
    }
    # one launcher per launch that is still alive; the launcher of the window stays, the others leave
    $launchers = @(Get-WildidProcesses "*wildid.explorer*" | Where-Object { $_.ExecutablePath -like "*\.venv\Scripts\pythonw.exe" })
    Write-Host ("launches: " + $files.Count + "; launches that stayed to show a window: " + $launchers.Count)
    if ($launchers.Count -ne 1) { $problems += ("expected one window for " + $files.Count + " launches, found " + $launchers.Count) }
    $problems += @(Get-WindowProblems @(Get-Watched $watch))
    $wait = 300
    if ($Models) { $wait = 900 }
    $deadline = (Get-Date).AddSeconds($wait)
    $state = "none"
    while ((Get-Date) -lt $deadline) {
        $state = Get-EngineState
        if ($state -eq "ready" -or $state -eq "error") { break }
        Start-Sleep -Seconds 3
    }
    Write-Host "engine: $state (ready: the models are there; error: the window says what is missing)"
    if ($state -eq "ready") { Start-Sleep -Seconds 120 } else { Start-Sleep -Seconds 5 }
    Save-Screen "2-three-photos-window-answer.png"
    if ($state -ne "ready" -and $state -ne "error") { $problems += "the engine neither loaded its model nor said why not" }
    if ($Models -and $state -ne "ready") { $problems += "the models were downloaded and the engine is still not ready" }
    $problems += @(Close-Window)
    if ($problems.Count -gt 0) { throw ($problems -join "; ") }
}

function Invoke-Command1([string]$dir) {
    # One photo, with the server already running: the usual right-click.
    $problems = @()
    $shell = New-Object -ComObject Shell.Application
    $folder = $shell.NameSpace($dir)
    $watch = Start-Watch 10 "windows-seen-one-photo.txt"
    Start-Verb $folder "bear.jpg"
    $problems += @(Get-WindowProblems @(Get-Watched $watch))
    if ((Get-EngineState) -eq "ready") { Start-Sleep -Seconds 50 }
    Save-Screen "3-one-photo-window-answer.png"
    $problems += @(Close-Window)
    if ($problems.Count -gt 0) { throw ($problems -join "; ") }
}

function Show-Samples([string]$dir) {
    # the window with made-up answers, at the sizes it takes for one, three and nine photos
    $preview = Join-Path $here "preview_window.py"
    $files = @(Get-ChildItem $dir -File | Where-Object { $_.Extension -ne ".txt" } | ForEach-Object { $_.FullName })
    $many = Join-Path $Shots "nine"
    New-Item -ItemType Directory -Force $many | Out-Null
    $nine = @()
    foreach ($number in 1..9) {
        $copy = Join-Path $many ("DSC0000" + $number + ".jpg")
        Copy-Item (Join-Path $dir "bear.jpg") $copy -Force
        $nine += $copy
    }
    & $py $preview (Join-Path $Shots "4-sample-one-photo.png") (Join-Path $dir "bear.jpg")
    if ($LASTEXITCODE -ne 0) { throw "the preview of the window failed (one photo)" }
    & $py $preview (Join-Path $Shots "5-sample-three-photos.png") @files
    if ($LASTEXITCODE -ne 0) { throw "the preview of the window failed (three photos)" }
    & $py $preview (Join-Path $Shots "6-sample-nine-photos.png") @nine
    if ($LASTEXITCODE -ne 0) { throw "the preview of the window failed (nine photos)" }
    & $py $preview (Join-Path $Shots "7-sample-refusal.png") @files --state error
    if ($LASTEXITCODE -ne 0) { throw "the preview of the refusal failed" }
    Remove-Item $many -Recurse -Force
}

function Install-Wildid([string[]]$extra) {
    $log = Join-Path $Shots ("install-" + (Get-Date -Format "HHmmss") + ".log")
    $arguments = @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", ('/LOG="' + $log + '"')) + $extra
    $process = Start-Process -FilePath $Installer -ArgumentList $arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        if (Test-Path $log) { Get-Content $log -Tail 60 }
        throw ("the installer ended with exit code " + $process.ExitCode)
    }
    # python.exe, not pythonw.exe: an uninstall while the server ran leaves a pythonw.exe
    # behind in a folder that is no environment (and that the installer now clears first)
    if (-not (Test-Path $py)) {
        if (Test-Path $log) { Get-Content $log -Tail 80 }
        throw "the environment was not created: $py"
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
} elseif (-not (Test-Path $py)) {
    throw "WildID is not installed at $app (no $py). Install it first; -FullCycle is for throw-away machines only."
}

Check "the registry holds the command for every file type the engine reads" { Assert-Registered }

Check "Explorer offers the command for photos" {
    $script:Photos = New-Photos
    Assert-Offered $script:Photos
}

if ($Models) {
    Check "download the default model and the detector (wildid prefetch)" {
        $env:HF_HUB_DISABLE_PROGRESS_BARS = "1"
        & $py -m wildid prefetch --model bioclip-2 --crop --no-verify
        if ($LASTEXITCODE -ne 0) { throw "wildid prefetch ended with exit code $LASTEXITCODE" }
    }
}

Check "the command on three photos at once: one window, no console window, the server stays" {
    if ($null -eq $script:Photos) { $script:Photos = New-Photos }
    Invoke-Command3 $script:Photos
}
Stop-Wildid "*wildid.explorer*"

Check "the command on one photo, the server running: one window, no console window" {
    Invoke-Command1 $script:Photos
}
Stop-Wildid "*wildid.explorer*"

Check "the command line as a client of the same server (wildid PATH --server)" {
    & $py -m wildid $script:Photos --server --crop
    $code = $LASTEXITCODE
    if ($Models) {
        if ($code -ne 0) { throw "exit code $code, expected 0: the server has its models" }
    } elseif ((Get-EngineState) -eq "error") {
        if ($code -ne 2) { throw "exit code $code, expected 2: the server says what is missing" }
    } elseif ($code -ne 0) {
        throw "exit code $code, expected 0"
    }
    Write-Host "exit code $code"
}

Check "the window with sample answers (made up: no model is asked)" { Show-Samples $script:Photos }

if ($FullCycle) {
    # the server too: this machine is about to lose its WildID
    $running = @(Get-CimInstance Win32_Process | Where-Object {
        ($_.Name -eq "python.exe" -or $_.Name -eq "pythonw.exe") -and $_.CommandLine -like "*-m wildid*" })
    foreach ($process in $running) { Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue }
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

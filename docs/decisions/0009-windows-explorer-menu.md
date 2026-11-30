# ADR 0009 — Windows Explorer: "Identify species with WildID" on the right-click menu

**Status:** accepted (2026-11-28)
**Context:** backlog item 15 of `species-id-mvp-plan.md`. The owner asked for a right-click
command in Windows Explorer on every supported file type, "server rules stay the same as if
run through the Lightroom plug-in". The plan was shown on 2026-11-28; the owner parked it,
then said to build it with decisions 3 to 6 as recommended, and asked that the result be
shown "in a nice clear UI".

## What "the server's rules stay the same" means here

The menu is one more client of `wildid serve`, next to the Lightroom plug-in. The server is
not changed by a line. The client (`wildid.client`, the Python twin of `WildidServer.lua`)

- finds the server through `serve.json` and sends the bearer token with every request;
- refuses a server that speaks another protocol number;
- starts the server when none answers, with the plain `wildid serve` the installed launcher
  runs: the default model, the server's own device and precision, and its idle exit after
  15 quiet minutes. On Windows the server is given a console that has no window
  (`client.server_start_options`), for the reason the launcher starts it hidden: started
  with no console at all, uv's launcher hands the real `python.exe` a new console with a
  window. The server outlives the window that started it;
- waits for the model as the plug-in does (up to 300 s), sends its files in chunks of 24, and
  asks for a model to be loaded before the first chunk;
- never asks the server to fetch anything: `/prefetch` is not called.

## The owner's decisions

| # | Question | Decided (the recommendation in each case) |
|---|---|---|
| 3 | Where the results go | A result window only. Nothing is written: no keywords, no sidecars, no file is touched. |
| 4 | Settings of a run | What the plug-in's Identify dialog sends when it is left as it comes: `bioclip-2`, three candidates, the detector crop on, review under a score of 0.5, no place list. |
| 5 | Several files selected | Gathered into one run in one window. |
| 6 | Installer | A checkbox, ticked unless the user unticks it. |

## How it is built

**The command.** For every extension in `constants.DEFAULT_EXTENSIONS` the installer writes,
under `HKCU\Software\Classes\SystemFileAssociations\.<ext>\shell\WildID.Identify`, the label
"Identify species with WildID" and the command

    "C:\Windows\System32\conhost.exe" --headless "<app>\app\.venv\Scripts\pythonw.exe" -m wildid.explorer "%1"

- `SystemFileAssociations` adds a command to a file type whichever program opens it; no file
  association is taken over.
- `HKCU`: this user only, like the rest of the installer, which never asks for elevation.
- `conhost.exe --headless`: the environment's `pythonw.exe` is uv's launcher and a console
  program (`installer/README.md`, "Known Windows behaviour"). Started by Explorer as it is,
  it would open a console window that stays for as long as the result window does. The
  console host with `--headless` gives it a console without a window. The switch is what
  Windows itself uses to host terminals; it is not in Microsoft's reference pages, which is
  why the Windows check looks for a stray console window.
- The console host is named by its full path, written out and quoted. A bare `conhost.exe`
  would be looked for in the photo's own folder first. `%SystemRoot%\System32\conhost.exe`
  was the first attempt, and the first run of the Windows check found `SysWow64` in the
  registry: Setup is a 32-bit program, and Windows rewrites a value that begins with
  `%SystemRoot%\System32` when such a program stores it. There is no `conhost.exe` in
  `SysWOW64`, so the command would not have started.
- A program that is started with a hidden show state has its first request to show a window
  turned into "hide" by Windows. Whether that reaches the window through the console host
  was not known when this was written, so the window asks twice (`window._show_on_windows`).
  On the runner the window was up 0.5 to 1.6 s after the command; whether it would have
  been without the second request was not tried.
- `MultiSelectModel` = `Player`. By Microsoft's documentation a command of this kind is offered
  for up to 15 selected files without it and up to 100 with it; Explorer starts it once per
  file either way. The 100 has not been tried here.
- Unticking the box on a later installation removes the keys (`RemoveExplorerMenu` in the
  installer script); uninstalling removes them (`uninsdeletekey`).
- A test (`tests/test_installer_windows.py`) keeps the installer's list of file types equal to
  the engine's.

**One run for a selection (`wildid.gather`).** Windows starts the command once per selected
file. Each launch writes its path as a small file into a queue folder in the wildid cache and
tries to take a lock (creating a directory, which is atomic). The launch that gets it waits
until no new path has arrived for 0.6 s (15 s at most), takes them all and releases the lock.
A launch that does not get the lock leaves only once its own file has been taken; if the
collector was already done, it becomes the collector of what is left. So a path is never lost
and never run twice; at worst a late launch opens a second window. A lock older than 30 s is
taken over, and a queued path older than two minutes is dropped.

**The window (`wildid.window`).** The collecting launch opens it at once, before the engine
has answered. One card per photo: thumbnail, the common name, the scientific name and class,
the score as a bar and a number, a "Review" mark with its reason where the engine flags the
photo, the next two candidates, and what the detector did. A file that could not be read
says so on its own card. After the common name and after the scientific name sits a small
copy icon (owner, 2026-11-30): a click puts that one name on the clipboard, for a keyword
field or a caption, and the icon shows a check mark with "Copied" for a moment; the pointer
resting on it shows what it copies. The status line counts what was identified, flagged and
failed; the footer says what the run used and that nothing is saved. "Copy results" puts a
tab-separated table on the clipboard. When the engine refuses (a model that was never
downloaded), the window shows the engine's words and points to "WildID Setup" in the Start
menu.

The window is as tall as its cards need. One photo, the usual right-click, gives a small
window a third of the way down the screen; more photos let it grow downwards, and where the
screen ends it moves up instead. At the height of four cards (880 pixels at normal scaling,
less on a low screen) it stops growing and the cards scroll; the scrollbar is shown only
then. Once the user drags an edge or maximises the window, it keeps the size it was given.

It is drawn with tkinter, which the Python that uv installs brings along, on a canvas, in the
website's colours. No dependency was added. Thumbnails come from the loader the engine uses
(the embedded preview for a RAW file). If tkinter cannot open a window the answers are shown
as text, in a message box when there is no console; whatever goes wrong before that is shown
in a message box and noted in `explorer.log` in the wildid cache.

**The same client on the command line: `wildid PATH --server`.** The plan's first item. The
files go to the local server in chunks and the usual text (or the JSON document) is printed,
without a model being loaded in the calling process. Device, precision and loader threads are
the server's own, so `--device`, `--precision` and `--workers` are refused with it, as are
`--refresh-geo` (the server never fetches) and `--write-xmp`. A request the server refuses
as wrong (a place that was never prefetched) is exit 1; a server whose model cannot load is
exit 2.

## Limits, said plainly

- **Windows 11 shows the command one click deeper**, under "Show more options" (or with
  Shift + right-click). The short menu only takes commands from a signed, packaged app, which
  WildID is not.
- **No place list and no settings dialog.** A run uses the full TreeOfLife list. For a place
  list, GPS, keywords or collections there is Lightroom and the command line.
- **Nothing is stored.** Closing the window discards the answers unless they were copied.
- **The detector must have been downloaded** (the setup wizard's default). Without it the run
  is refused with the same message the plug-in would get.
- More than 100 selected files, and folders: Explorer does not offer the command.

## Verified, and not

- In a Linux container, with the real `bioclip-2` on the processor: six launches started at the
  same instant became one window; the server was started by the client, loaded the model and
  answered; a JPEG, a PNG, a TIFF, an ARW and a damaged file each got the right kind of card.
  The gathering step was run with up to 40 real processes started together: no path lost, none
  twice. The window's tests run against a real local server with a stand-in for the model.
- Tkinter in that container draws with coarse bitmap fonts, so what the window looks like on
  Windows cannot be judged there.
- On a Windows runner of GitHub (Windows Server 2025, no graphics card), through
  `installer/windows/smoke/smoke.ps1 -FullCycle`, which `.github/workflows/windows-smoke.yml`
  runs when started by hand: the silent install, the registry entries, what Explorer offers,
  the command for three photos at once and for one, one window each time and no console
  window at any moment, the server still there after the window is closed, the window with
  the engine's refusal and, with the models downloaded, with real answers, `wildid PATH
  --server`, the reinstall with the box unticked and ticked, and the uninstall. Two faults
  were found there and fixed: the registry value Windows rewrote, and a console window
  from the server start. The pictures of the window on Windows were looked at.
- On the owner's Windows 11 PC, the same day, with the installer from CI: the check script
  passed; the command started through the shell by its menu entry for one ARW (the window
  1.0 s after the launch with the engine stopped, 0.7 s with it running, the answer 2.1 s
  after the launch) and for 20 photos of mixed kinds (one window, the 20 cards answered
  4.4 s after the launches, grown to four cards and lifted off the taskbar); the window
  sharp at 125 % scaling on a 3840 by 2160 display; the reinstalls with the box unticked
  and ticked. The run found Setup failing over the remains of an uninstall made while the
  server ran (an environment folder with only `pythonw.exe`, which uv refuses): Setup now
  clears such a folder before the sync (`installer/README.md`).
- Not anywhere yet: a person's own right-click with the menu of Windows 11 in front of
  them, 100 against 101 selected files, "Copy results" and the paste, the copy icons after
  the names by the mouse (their click and what it copies are in the window's tests), a drag
  of the window's edge, a run while Lightroom's server is up with its status dialog, a
  second monitor. Those are the open boxes of section G of `docs/acceptance-lightroom.md`;
  what ran where is in the three entries of 2026-11-28 in `docs/acceptance.md`.

"""The Windows right-click command "Identify species with WildID" (ADR 0009).

The installer registers, for every supported file type:

    "C:\\Windows\\System32\\conhost.exe" --headless "<app>\\app\\.venv\\Scripts\\pythonw.exe"
        -m wildid.explorer "%1"

`conhost --headless` is there because the environment's `pythonw.exe` is a console program
(uv's launcher) and would bring a console window along. Windows runs the command once per
selected file. Each launch hands its path to the gathering step (`wildid.gather`); the one
launch that collects them opens the result window (`wildid.window`), which asks the local
server with the Lightroom plug-in's default settings. Nothing is written anywhere.

Nothing printed here would ever be seen, so whatever goes wrong is shown in a message box
and noted in `explorer.log` in the wildid cache folder.
"""

from __future__ import annotations

import os
import sys
import traceback

LOG_NAME = "explorer.log"
LOG_LIMIT = 200_000  # bytes; the log starts over when it passes this


def _note(text: str) -> None:
    """Append to explorer.log; never raises."""
    try:
        import time

        from wildid.constants import cache_dir

        folder = cache_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / LOG_NAME
        mode = "a"
        try:
            if path.stat().st_size > LOG_LIMIT:
                mode = "w"
        except OSError:
            pass
        with path.open(mode, encoding="utf-8") as handle:
            handle.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')}\n{text.rstrip()}\n")
    except Exception:  # noqa: BLE001 - a log that cannot be written must not hide the cause
        pass


def _alert(text: str) -> None:
    """Say something without a window of our own: a message box on Windows, stderr elsewhere."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, "WildID", 0x40)
            return
        except Exception:  # noqa: BLE001
            pass
    if sys.stderr is not None:
        print(text, file=sys.stderr)


def _plain(collect) -> int:
    """The run without the window, for a Python whose tkinter cannot open one: the same
    work, the answers as text."""
    from wildid import window

    cards: list[window.Card] = []
    index: dict[str, int] = {}
    failure: list[str] = []

    def post(event: str, payload) -> None:
        if event == "paths":
            cards[:] = [window.waiting_card(p) for p in payload]
            index.update({card.path: i for i, card in enumerate(cards)})
        elif event == "results":
            for result in payload.get("results") or []:
                card = window.card_from_result(result)
                if card.path in index:
                    cards[index[card.path]] = card
        elif event == "error":
            failure.append(str(payload))
        elif event == "status" and sys.stderr is not None:
            print(payload, file=sys.stderr)

    window.Run(post=post, collect=collect).work()
    if failure:
        hint = window.error_hint(failure[0])
        text = f"WildID could not identify these photos.\n\n{failure[0]}"
        _alert(text + (f"\n\n{hint}" if hint else ""))
        return 1
    text = f"{window.summary_text(cards)}\n\n{window.results_as_text(cards)}"
    if sys.stdout is not None:
        print(text)
    else:
        _alert(text.replace("\t", "   "))
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    paths = [os.path.abspath(a) for a in arguments if a]
    if not paths:
        _alert("No photo was given. Right-click a photo and choose “Identify species with WildID”.")
        return 2
    collector = None
    try:
        from wildid import gather

        folder = gather.queue_dir()
        for extra in paths[:-1]:
            gather.post(folder, extra)
        collector = gather.claim(paths[-1], folder=folder)
        if collector is None:
            return 0  # another launch of the same selection shows the window
        try:
            from wildid.window import ResultWindow

            window = ResultWindow(collect=collector.collect)
        except Exception:  # noqa: BLE001 - no tkinter, or no screen for it
            _note(traceback.format_exc())
            return _plain(collector.collect)
        window.start()
        window.mainloop()
        return 0
    except Exception as exc:  # noqa: BLE001 - last resort: say it, never die silently
        _note(traceback.format_exc())
        if collector is not None:
            collector.release()
        _alert(f"WildID could not start.\n\n{type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

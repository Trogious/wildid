"""The result window of the Windows right-click command (ADR 0009): one card per photo with
its thumbnail, the name found, the score and what else it could be.

Results are shown and stored nowhere: there is no catalog outside Lightroom, and wildid never
writes into photo files. The window talks to the local server through `wildid.client`, with
the Lightroom plug-in's default settings and no place list.

The top half of this module is plain data and text (what a card says); the bottom half draws
it with tkinter, which Python brings along. Only the standard library and Pillow are used.
"""

from __future__ import annotations

import base64
import io
import os
import queue
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from wildid import client

APP_NAME = "WildID"
WINDOW_TITLE = "WildID: identify species"

# The website's palette, so the window and the site read as one product.
BG = "#f2f5f1"
SURFACE = "#ffffff"
SURFACE_2 = "#e7ece6"
INK = "#17211b"
INK_2 = "#4b5a51"
LINE = "#cfd8d1"
GREEN = "#0c5f4c"
AMBER = "#f0a53a"
AMBER_SOFT = "#fdf1dc"
AMBER_TEXT = "#855000"
RED = "#a3261d"

# Sizes in pixels at 96 dpi; the window multiplies them by the display's scale.
THUMB = 104  # the thumbnail tile
ICON = 22  # the tile of the copy icon after a name; the glyph is 16 inside it, the rest is hit room
CARD_PAD = 14  # between a card's edge and what is in it
MARGIN = 16  # around the cards
GAP = 10  # between two cards
WIDTH = 820
MAX_HEIGHT = 880  # the window grows with its cards up to here (four cards), then they scroll
SCREEN_ROOM = 120  # what a window at its tallest leaves of the screen's height
TASKBAR = 56  # the window ends this far above the screen's lower edge

WAITING, DONE, FAILED = "waiting", "done", "failed"

COPIED_TEXT = "Copied"
TITLE_TIP = "Copy the name"
LATIN_TIP = "Copy the scientific name"

COLLECTING_TEXT = "Collecting the selected photos…"
STARTING_TEXT = "Starting the WildID engine…"
LOADING_TEXT = "Loading the model. The first run of a session takes a little while."
NOTHING_SAVED = "Results are shown here and saved nowhere."
SETUP_HINT = (
    "Open “WildID Setup” from the Start menu while you are online to download "
    "what is missing, then try again."
)


# ----------------------------------------------------------------------------------------------
# what a card says
# ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Card:
    """Everything shown for one photo."""

    path: str
    file_name: str
    state: str = WAITING
    title: str = ""  # the common name, or the scientific name when there is none
    latin: str = ""  # the scientific name, when it is not the title already
    score: float | None = None
    review: bool = False
    review_text: str = ""
    group: str = ""  # the taxonomic class, as the keyword tree names it
    also: tuple[str, ...] = ()  # the next candidates, best first
    detail: str = ""  # what the detector did
    error: str = ""


def waiting_card(path: str) -> Card:
    return Card(path=path, file_name=os.path.basename(path) or path)


def _name(prediction: dict) -> tuple[str, str]:
    species = str(prediction.get("species") or "")
    common = str(prediction.get("common_name") or "")
    return (common, species) if common else (species, "")


def _review_text(reasons: Sequence[str]) -> str:
    """The engine's review reasons in a photographer's words."""
    said: list[str] = []
    for reason in reasons:
        if reason.startswith("top-1 score"):
            text = "low score"
        elif reason.startswith("no predictions"):
            text = "no answer"
        elif "not in the place list" in reason:
            text = "outside the place list"
        else:
            text = reason
        if text not in said:
            said.append(text)
    return ", ".join(said)


def _detail(crop: dict | None) -> str:
    if not crop:
        return ""
    if not crop.get("detected"):
        return "The detector found no animal, so the whole frame was identified."
    confidence = crop.get("confidence")
    if isinstance(confidence, (int, float)):
        return f"The detector found an animal ({confidence:.2f}); its crop was identified."
    return "The detector found an animal; its crop was identified."


def card_from_result(result: dict) -> Card:
    """One entry of the server's run document as a card."""
    path = str(result.get("path") or "")
    base = waiting_card(path)
    if not result.get("ok"):
        return Card(
            path=path,
            file_name=base.file_name,
            state=FAILED,
            error=str(result.get("error") or "unknown error"),
        )
    predictions = result.get("predictions") or []
    if not predictions:
        return Card(
            path=path,
            file_name=base.file_name,
            state=DONE,
            title="No answer",
            review=True,
            review_text="no answer",
            detail=_detail(result.get("crop")),
        )
    title, latin = _name(predictions[0])
    also = []
    for other in predictions[1:]:
        name, _ = _name(other)
        also.append(f"{name} {float(other.get('score') or 0.0):.2f}")
    return Card(
        path=path,
        file_name=base.file_name,
        state=DONE,
        title=title,
        latin=latin,
        group=str(predictions[0].get("class") or ""),
        score=float(predictions[0].get("score") or 0.0),
        review=bool(result.get("review")),
        review_text=_review_text(result.get("review_reasons") or ()),
        also=tuple(also),
        detail=_detail(result.get("crop")),
    )


def summary_text(cards: Sequence[Card]) -> str:
    """The status line once every photo has an answer."""
    total = len(cards)
    failed = sum(1 for c in cards if c.state == FAILED)
    review = sum(1 for c in cards if c.state == DONE and c.review)
    identified = sum(1 for c in cards if c.state == DONE)
    parts = [f"{identified} of {total} identified" if failed else _photos(identified, "identified")]
    if review:
        parts.append(f"{review} to review")
    if failed:
        parts.append(f"{failed} could not be read")
    return " · ".join(parts)


def identifying_text(done: int, total: int, chunk: int = client.CHUNK) -> str:
    """The status line while the engine works on the next chunk."""
    if total == 1:
        return "Identifying the photo…"
    first, last = done + 1, min(done + chunk, total)
    if first == last:
        return f"Identifying photo {first} of {total}…"
    return f"Identifying photos {first} to {last} of {total}…"


def waiting_text(text: str, seconds: float) -> str:
    """A status line that shows it is still alive once the wait gets long."""
    return text if seconds < 5 else f"{text} ({int(seconds)} s)"


def _photos(count: int, verb: str) -> str:
    return f"{count} photo {verb}" if count == 1 else f"{count} photos {verb}"


def run_text(document: dict | None, options: dict) -> str:
    """The footer: what the run used. Taken from the server's answer once there is one."""
    model = (document or {}).get("model") or options.get("model") or ""
    parts = [str(model)] if model else []
    parts.append("detector crop on" if options.get("crop") else "detector crop off")
    candidates = (document or {}).get("candidates") or {}
    if candidates.get("place_label"):
        parts.append(str(candidates["place_label"]))
    elif candidates.get("count"):
        parts.append(f"no place list ({int(candidates['count']):,} taxa)")
    else:
        parts.append("no place list")
    return " · ".join(parts)


def footer_text(document: dict | None, options: dict) -> str:
    """Two lines under the cards: what the run used, and what a score and this window mean."""
    threshold = options.get("min_score")
    rule = f"A score under {threshold:g} is flagged for review. " if threshold else ""
    return f"{run_text(document, options)}\n{rule}{NOTHING_SAVED}"


def results_as_text(cards: Sequence[Card]) -> str:
    """What "Copy results" puts on the clipboard: one line per photo, tab-separated, so that
    it pastes into a spreadsheet as it is."""
    lines = ["File\tCommon name\tScientific name\tScore\tNote"]
    for card in cards:
        if card.state == FAILED:
            lines.append(f"{card.file_name}\t\t\t\tcould not be read: {card.error}")
        elif card.state == DONE:
            common, latin = (card.title, card.latin) if card.latin else ("", card.title)
            score = f"{card.score:.3f}" if card.score is not None else ""
            note = f"review: {card.review_text}" if card.review else ""
            lines.append(f"{card.file_name}\t{common}\t{latin}\t{score}\t{note}")
        else:
            lines.append(f"{card.file_name}\t\t\t\tnot identified")
    return "\n".join(lines) + "\n"


def lift_for(top: int, height: int, screen: int, room: int) -> int:
    """How far up a window must move to grow to `height`: its content starts at `top`, and it
    is to end `room` above the lower edge of a screen `screen` high. 0 when it fits as it
    stands, and 0 when it is not on that screen at all (another monitor)."""
    if not 0 <= top < screen:
        return 0
    return min(top, max(0, top + height - (screen - room)))


def error_hint(message: str) -> str:
    """What to do about a refusal, where the message itself is written for a terminal."""
    if "wildid prefetch" in message:
        return SETUP_HINT
    return ""


# ----------------------------------------------------------------------------------------------
# pictures: thumbnails and the emblem, as PNG bytes that Tk reads without help
# ----------------------------------------------------------------------------------------------


def _png(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _rounded_mask(size: int, radius: int):
    from PIL import Image, ImageDraw

    big = size * 4  # drawn large and reduced: smooth corners
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius * 4, fill=255)
    return mask.resize((size, size), Image.Resampling.LANCZOS)


def thumbnail_png(path: str, size: int, radius: int) -> bytes:
    """The whole frame of a photo inside a square tile with rounded corners. RAW files give
    their embedded preview, as everywhere in wildid."""
    from pathlib import Path

    from PIL import Image

    from wildid.images import load_image

    # not below 512: a RAW preview decoded smaller than the loader's minimum would send it
    # to its slow demosaic fallback
    loaded = load_image(Path(path), max_px=max(512, size * 2))
    if not loaded.ok:
        raise ValueError(loaded.error or "unreadable")
    picture = loaded.image
    picture.thumbnail((size, size), Image.Resampling.LANCZOS)
    tile = Image.new("RGB", (size, size), SURFACE_2)
    tile.paste(picture, ((size - picture.width) // 2, (size - picture.height) // 2))
    tile.putalpha(_rounded_mask(size, radius))
    return _png(tile)


def placeholder_png(size: int, radius: int) -> bytes:
    from PIL import Image

    tile = Image.new("RGB", (size, size), SURFACE_2)
    tile.putalpha(_rounded_mask(size, radius))
    return _png(tile)


def copy_icon_png(size: int, colour: str, done: bool = False, room: int = 3) -> bytes:
    """The copy icon shown after a name: two sheets, one over the other, or with `done` the
    check mark that replaces it for a moment after a click. Drawn in `colour` on a 16-unit
    grid with `room` units of transparent margin around it (a wider target to hit), four
    times too large and reduced. The tile's hidden colour is the glyph's own, so that the
    reduction does not darken the edges with the black of transparent pixels."""
    from PIL import Image, ImageColor, ImageDraw

    big = size * 4
    unit = big / (16 + 2 * room)
    o = room * unit
    image = Image.new("RGBA", (big, big), ImageColor.getrgb(colour) + (0,))
    draw = ImageDraw.Draw(image)
    width = max(1, round(1.6 * unit))
    if done:
        points = [(2.5, 8.5), (6.5, 12.5), (13.5, 4)]
        line = [(o + x * unit, o + y * unit) for x, y in points]
        draw.line(line, fill=colour, width=width, joint="curve")
        for x, y in (line[0], line[-1]):  # round line ends
            r = width / 2
            draw.ellipse((x - r, y - r, x + r, y + r), fill=colour)
    else:
        radius = 2 * unit
        back = (o + 1 * unit, o + 1 * unit, o + 10.5 * unit, o + 10.5 * unit)
        front = (o + 5.5 * unit, o + 5.5 * unit, o + 15 * unit, o + 15 * unit)
        draw.rounded_rectangle(back, radius, outline=colour, width=width)
        # the sheet in front hides the one behind where they overlap: the card's colour
        draw.rounded_rectangle(front, radius, fill=SURFACE, outline=colour, width=width)
    return _png(image.resize((size, size), Image.Resampling.LANCZOS))


def emblem_png(size: int) -> bytes:
    """The site's emblem (a small tree of taxa on a dark tile), drawn here so that no image
    file has to be shipped."""
    from PIL import Image, ImageDraw

    unit = size * 4 / 32  # the emblem is defined on a 32-unit grid; drawn 4x and reduced
    big = size * 4
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, big - 1, big - 1), 7 * unit, fill=INK)
    lines = [
        ((4, 15), (11, 15)),
        ((11, 8), (11, 23)),
        ((11, 8), (24, 8)),
        ((11, 23), (18, 23)),
        ((18, 18.5), (18, 27.5)),
        ((18, 18.5), (24, 18.5)),
        ((18, 27.5), (24, 27.5)),
    ]
    width = max(1, round(2.2 * unit))
    for (x0, y0), (x1, y1) in lines:
        draw.line((x0 * unit, y0 * unit, x1 * unit, y1 * unit), fill=BG, width=width)
        for x, y in ((x0, y0), (x1, y1)):  # round line ends
            r = width / 2
            draw.ellipse((x * unit - r, y * unit - r, x * unit + r, y * unit + r), fill=BG)
    for (x, y), colour in (((25, 8), BG), ((25, 18.5), AMBER), ((25, 27.5), BG)):
        r = 2.6 * unit
        draw.ellipse((x * unit - r, y * unit - r, x * unit + r, y * unit + r), fill=colour)
    return _png(image.resize((size, size), Image.Resampling.LANCZOS))


# ----------------------------------------------------------------------------------------------
# the run: everything that waits, on a thread of its own
# ----------------------------------------------------------------------------------------------


@dataclass
class Run:
    """The work behind the window. It posts what happens as (event, payload) pairs; the
    window draws them. Kept apart from tkinter so that it can be tested without a screen."""

    post: Callable[[str, object], None]
    options: dict | None = None  # None: what the Lightroom plug-in sends by default
    collect: Callable[[], list[str]] | None = None  # the gathering step, when there is one
    paths: list[str] = field(default_factory=list)
    cancelled: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self) -> None:
        if self.options is None:
            self.options = client.plugin_defaults()

    def work(self) -> None:
        try:
            self._work()
        except client.Cancelled:
            pass
        except client.ServerError as exc:
            self.post("error", str(exc))
        except Exception as exc:  # noqa: BLE001 - whatever it is, the window must say it
            self.post("error", f"{type(exc).__name__}: {exc}")

    def _work(self) -> None:
        if self.collect is not None:
            self.post("status", COLLECTING_TEXT)
            self.paths = self.collect()
        if not self.paths:
            self.post("error", "No photo was handed over.")
            return
        self.post("paths", list(self.paths))

        def on_state(state: str) -> None:
            if state == client.STARTING:
                self.post("status", STARTING_TEXT)
            elif state == client.LOADING:
                self.post("status", LOADING_TEXT)

        health = client.ensure_ready(on_state=on_state, cancelled=self.cancelled.is_set)
        model = self.options.get("model")
        loaded = (health.get("models") or {}).get(model, {}).get("loaded")
        if model and not loaded:
            self.post("status", LOADING_TEXT)
            client.warmup(model)
        done = 0
        self.post("progress", (done, len(self.paths)))
        for part, document in client.classify_chunks(
            self.paths, self.options, cancelled=self.cancelled.is_set
        ):
            done += len(part)
            self.post("results", document)
            self.post("progress", (done, len(self.paths)))
        self.post("done", None)


# ----------------------------------------------------------------------------------------------
# the window
# ----------------------------------------------------------------------------------------------


class ResultWindow:
    """One window, drawn on a canvas so that it looks the same wherever Tk runs."""

    def __init__(
        self,
        *,
        collect: Callable[[], list[str]] | None = None,
        paths: Sequence[str] = (),
        options: dict | None = None,
        thumbnails: bool = True,
    ) -> None:
        import tkinter as tk
        from tkinter import font as tkfont
        from tkinter import ttk

        self.tk = tk
        _windows_setup()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(WINDOW_TITLE)
        self.root.configure(bg=BG)
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)

        family = tkfont.nametofont("TkDefaultFont").actual("family")
        self.fonts = {
            "app": tkfont.Font(family=family, size=13, weight="bold"),
            "status": tkfont.Font(family=family, size=10),
            "file": tkfont.Font(family=family, size=9),
            "title": tkfont.Font(family=family, size=15, weight="bold"),
            "latin": tkfont.Font(family=family, size=11, slant="italic"),
            "body": tkfont.Font(family=family, size=10),
            "score": tkfont.Font(family=family, size=10, weight="bold"),
            "chip": tkfont.Font(family=family, size=9, weight="bold"),
            "small": tkfont.Font(family=family, size=9),
        }

        self.events: queue.Queue = queue.Queue()
        self.options = dict(options or client.plugin_defaults())
        self.run = Run(
            post=lambda event, payload: self.events.put((event, payload)),
            options=self.options,
            collect=collect,
            paths=[str(p) for p in paths],
        )
        self.cards: list[Card] = []
        self.index: dict[str, int] = {}
        self.images: dict[str, object] = {}  # path -> PhotoImage (kept alive here)
        self.document: dict | None = None
        self.finished = False
        self.failure: str | None = None
        self.progress: tuple[int, int] | None = None
        self.want_thumbnails = thumbnails
        self._pulse = 0.0
        self._waiting_text: str | None = None
        self._waiting_since = time.monotonic()
        self._redraw_job: str | None = None
        self._jobs: set[str] = set()  # timers still to fire; cancelled when the window closes
        self._closed = False
        # the copy icons after the names: `copy:<card>:title` or `copy:<card>:latin`
        self._hover: str | None = None  # the one under the pointer
        self._copied: str | None = None  # the one clicked a moment ago
        self._copied_serial = 0
        self._tip: str | None = None  # the one whose hint is shown
        self._icon_at: dict[str, tuple[int, int]] = {}  # where each one was drawn

        self._emblem = self._image(emblem_png(self.px(64)))
        try:
            self.root.iconphoto(True, self._emblem)
        except tk.TclError:
            pass
        self._emblem_small = self._image(emblem_png(self.px(30)))
        self._placeholder = self._image(placeholder_png(self.px(THUMB), self.px(8)))
        icon = self.px(ICON)
        self._icons = {
            "plain": self._image(copy_icon_png(icon, INK_2)),
            "hover": self._image(copy_icon_png(icon, GREEN)),
            "done": self._image(copy_icon_png(icon, GREEN, done=True)),
        }
        small = self.px(15)
        self._button_icons = {
            "copy": self._image(copy_icon_png(small, INK, room=0)),
            "dim": self._image(copy_icon_png(small, LINE, room=0)),
            "done": self._image(copy_icon_png(small, GREEN, done=True, room=0)),
        }

        # --- header -------------------------------------------------------------------------
        header = tk.Frame(self.root, bg=SURFACE)
        header.pack(side="top", fill="x")
        inner = tk.Frame(header, bg=SURFACE)
        inner.pack(fill="x", padx=self.px(18), pady=(self.px(14), self.px(12)))
        tk.Label(inner, image=self._emblem_small, bg=SURFACE, bd=0).pack(side="left")
        words = tk.Frame(inner, bg=SURFACE)
        words.pack(side="left", fill="x", expand=True, padx=(self.px(12), 0))
        tk.Label(
            words, text="Identify species", font=self.fonts["app"], fg=INK, bg=SURFACE, anchor="w"
        ).pack(fill="x")
        self.status = tk.Label(
            words,
            text=COLLECTING_TEXT if collect is not None else STARTING_TEXT,
            font=self.fonts["status"],
            fg=INK_2,
            bg=SURFACE,
            anchor="w",
            justify="left",
        )
        self.status.pack(fill="x")
        self.bar = tk.Canvas(self.root, height=self.px(3), bg=LINE, highlightthickness=0, bd=0)
        self.bar.pack(side="top", fill="x")

        # --- footer -------------------------------------------------------------------------
        footer = tk.Frame(self.root, bg=SURFACE)
        footer.pack(side="bottom", fill="x")
        rule = tk.Frame(self.root, bg=LINE, height=1)
        rule.pack(side="bottom", fill="x")
        foot = tk.Frame(footer, bg=SURFACE)
        foot.pack(fill="x", padx=self.px(18), pady=self.px(10))
        style = ttk.Style(self.root)
        if style.theme_use() == "default":  # plain X11: the one theme there that looks cared for
            style.theme_use("clam")
        style.configure("Wildid.TButton", padding=(self.px(14), self.px(5)))
        self.close_button = ttk.Button(
            foot, text="Close", style="Wildid.TButton", command=self.close
        )
        self.close_button.pack(side="right")
        self.copy_button = ttk.Button(
            foot,
            text="Copy results",
            image=self._button_image("copy"),
            compound="left",
            style="Wildid.TButton",
            command=self.copy,
            state="disabled",
        )
        self.copy_button.pack(side="right", padx=(0, self.px(8)))
        self.footer = tk.Label(
            foot,
            text=footer_text(None, self.options),
            font=self.fonts["small"],
            fg=INK_2,
            bg=SURFACE,
            anchor="w",
            justify="left",
        )
        self.footer.pack(side="left", fill="x", expand=True)

        # --- the cards ----------------------------------------------------------------------
        body = tk.Frame(self.root, bg=BG)
        body.pack(side="top", fill="both", expand=True)
        self.scrollbar = ttk.Scrollbar(body, orient="vertical")  # shown when cards scroll
        self._scroll_shown = False
        self.canvas = tk.Canvas(
            body, bg=BG, highlightthickness=0, bd=0, yscrollcommand=self.scrollbar.set
        )
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.configure(command=self.canvas.yview)
        self.canvas.bind("<Configure>", lambda _e: self._schedule_redraw())
        # bound to the tag, so every copy icon drawn from now on answers
        self.canvas.tag_bind("copy", "<Enter>", self._on_icon_enter)
        self.canvas.tag_bind("copy", "<Leave>", self._on_icon_leave)
        self.canvas.tag_bind("copy", "<Button-1>", self._on_icon_click)
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.root.bind_all(sequence, self._on_wheel)
        self.root.bind("<Escape>", lambda _e: self.close())
        self.root.bind("<Control-c>", lambda _e: self.copy())
        self.root.bind("<Next>", lambda _e: self.canvas.yview_scroll(1, "pages"))
        self.root.bind("<Prior>", lambda _e: self.canvas.yview_scroll(-1, "pages"))
        self.root.bind("<Home>", lambda _e: self.canvas.yview_moveto(0))
        self.root.bind("<End>", lambda _e: self.canvas.yview_moveto(1))
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        # The window is as tall as its cards need, from one card up to a cap. It opens as
        # the small window one photo needs, a third of the way down the screen, and grows
        # downwards (`_fit_window`). It follows its cards until the user gives it a height
        # (`_on_configure`).
        self.root.update_idletasks()
        self._chrome = sum(w.winfo_reqheight() for w in (header, self.bar, rule, footer))
        one_card = self.px(THUMB) + 2 * self.px(CARD_PAD) + 2 * self.px(MARGIN)
        self._screen = self.root.winfo_screenheight()
        self._min_height = self._chrome + one_card
        tallest = min(self.px(MAX_HEIGHT), self._screen - self.px(SCREEN_ROOM))
        self._max_height = max(self._min_height, tallest)
        self._fit = True
        self._fit_height = self._min_height
        self._fit_settled = False
        width = self.px(WIDTH)
        x = max(0, (self.root.winfo_screenwidth() - width) // 2)
        y = max(0, (self._screen - self._min_height) // 3)
        self.root.geometry(f"{width}x{self._fit_height}+{x}+{y}")
        self.root.minsize(self.px(560), self._min_height)
        self.root.bind("<Configure>", self._on_configure)

    # --- small helpers ------------------------------------------------------------------------

    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    def _image(self, png: bytes):
        """PNG bytes as an image of this window (not of whichever window came first)."""
        return self.tk.PhotoImage(master=self.root, data=base64.b64encode(png))

    def _button_image(self, which: str):
        """The glyph on "Copy results": the copy icon, dimmed while there is nothing to copy,
        or the check mark just after a click."""
        if which == "done":
            return self._button_icons["done"]
        return [self._button_icons["copy"], "disabled", self._button_icons["dim"]]

    def _on_wheel(self, event) -> None:
        """One notch scrolls three lines. Windows and Tk 9 report a notch as 120 in `delta`;
        older Tk on X11 reports buttons 4 and 5 instead."""
        number = getattr(event, "num", None)
        delta = getattr(event, "delta", 0) or 0
        if number == 4 or delta > 0:
            self.canvas.yview_scroll(-3, "units")
        elif number == 5 or delta < 0:
            self.canvas.yview_scroll(3, "units")

    # --- life cycle -----------------------------------------------------------------------------

    def start(self, work: bool = True) -> None:
        """Show the window and start the work behind it. With `work=False` nothing is asked
        of any server: the caller feeds the events itself (a preview, a test)."""
        if work:
            threading.Thread(target=self.run.work, daemon=True, name="wildid-run").start()
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        _show_on_windows(self.root)
        self._tick()

    def feed(self, event: str, payload: object = None) -> None:
        """Hand the window one event of a run, as `Run` does."""
        self.events.put((event, payload))

    def mainloop(self) -> None:
        self.root.mainloop()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.run.cancelled.set()
        for job in list(self._jobs):
            try:
                self.root.after_cancel(job)
            except Exception:  # noqa: BLE001 - already fired or already gone
                pass
        self._jobs.clear()
        # the images go here, on the window's own thread: left to the garbage collector they
        # may be dropped on another thread, where Tk refuses the call
        self.images.clear()
        self._icons.clear()
        self._button_icons.clear()
        self._emblem = self._emblem_small = self._placeholder = None
        self.root.destroy()

    def _later(self, milliseconds: int, call: Callable[[], None]) -> str:
        """`after`, remembered: a timer left behind would fire into a window that is gone."""
        job = ""

        def fire() -> None:
            self._jobs.discard(job)
            if not self._closed:
                call()

        job = self.root.after(milliseconds, fire)
        self._jobs.add(job)
        return job

    def copy(self) -> None:
        if not self.cards:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(results_as_text(self.cards))
        self.copy_button.configure(text=COPIED_TEXT, image=self._button_image("done"))
        self._later(
            1500,
            lambda: self.copy_button.configure(
                text="Copy results", image=self._button_image("copy")
            ),
        )

    def copy_name(self, key: str) -> str:
        """Put the name behind a copy icon on the clipboard (`copy:<card>:title` is the name
        found, `copy:<card>:latin` the scientific name) and mark the icon as done for a
        moment. Returns what was copied."""
        _, index, which = key.split(":")
        card = self.cards[int(index)]
        text = card.title if which == "title" else card.latin
        if not text:
            return ""
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._hide_tip()
        self._copied = key
        self._copied_serial += 1
        serial = self._copied_serial
        self._later(1500, lambda: self._clear_copied(serial))
        self._schedule_redraw()
        return text

    def _clear_copied(self, serial: int) -> None:
        if serial == self._copied_serial:  # no later click took the mark over
            self._copied = None
            self._schedule_redraw()

    # --- the copy icons under the pointer ------------------------------------------------------

    def _icon_under_pointer(self) -> str | None:
        for item in self.canvas.find_withtag("current"):
            for tag in self.canvas.gettags(item):
                if tag.startswith("copy:"):
                    return tag
        return None

    def _on_icon_enter(self, _event) -> None:
        key = self._icon_under_pointer()
        if key is None:
            return
        self._hover = key
        self.canvas.configure(cursor="hand2")
        self._paint_icon(key)
        self._later(500, lambda: self._show_tip(key))

    def _on_icon_leave(self, _event) -> None:
        key, self._hover = self._hover, None
        self.canvas.configure(cursor="")
        self._hide_tip()
        if key is not None:
            self._paint_icon(key)

    def _on_icon_click(self, _event) -> None:
        key = self._icon_under_pointer()
        if key is not None:
            self.copy_name(key)

    def _icon_image(self, key: str):
        if self._copied == key:
            return self._icons["done"]
        return self._icons["hover" if self._hover == key else "plain"]

    def _paint_icon(self, key: str) -> None:
        self.canvas.itemconfigure(key, image=self._icon_image(key))

    def _show_tip(self, key: str) -> None:
        """The hint under an icon, once the pointer has rested on it."""
        if self._hover != key or self._copied == key or key not in self._icon_at:
            return
        self._tip = key
        self._draw_tip(key)

    def _hide_tip(self) -> None:
        self._tip = None
        self.canvas.delete("tip")

    # --- events from the run -------------------------------------------------------------------

    def _tick(self) -> None:
        if self._closed:
            return
        changed = False
        try:
            while True:
                event, payload = self.events.get_nowait()
                changed = self._handle(event, payload) or changed
        except queue.Empty:
            pass
        if changed:
            self._schedule_redraw()
        if self._waiting_text is not None:
            self.status.configure(
                text=waiting_text(self._waiting_text, time.monotonic() - self._waiting_since)
            )
        self._draw_bar()
        self._later(40, self._tick)

    def _handle(self, event: str, payload) -> bool:
        if event == "status":
            self._waiting_text = str(payload)
            self._waiting_since = time.monotonic()
            self.status.configure(text=self._waiting_text)
            return False
        if event == "paths":
            self.cards = [waiting_card(p) for p in payload]
            self.index = {card.path: i for i, card in enumerate(self.cards)}
            if self.want_thumbnails:
                threading.Thread(
                    target=self._load_thumbnails, args=(list(payload),), daemon=True
                ).start()
            return True
        if event == "progress":
            self._waiting_text = None
            self.progress = payload
            done, total = payload
            if done < total:
                self.status.configure(text=identifying_text(done, total))
            return False
        if event == "results":
            self.document = payload
            for result in payload.get("results") or []:
                card = card_from_result(result)
                position = self.index.get(card.path)
                if position is not None:
                    self.cards[position] = card
            self.footer.configure(text=footer_text(self.document, self.options))
            return True
        if event == "thumbnail":
            path, data = payload
            self.images[path] = self._image(data)
            return True
        if event == "done":
            self._waiting_text = None
            self.finished = True
            self.status.configure(text=summary_text(self.cards))
            self.copy_button.configure(state="normal")
            return True
        if event == "error":
            self._waiting_text = None
            self.finished = True
            self.failure = str(payload)
            self.status.configure(text="Nothing was identified.")
            return True
        return False

    def _load_thumbnails(self, paths: list[str]) -> None:
        size, radius = self.px(THUMB), self.px(8)
        for path in paths:
            if self.run.cancelled.is_set():
                return
            try:
                self.events.put(("thumbnail", (path, thumbnail_png(path, size, radius))))
            except Exception:  # noqa: BLE001 - a missing thumbnail is not worth a word
                continue

    # --- drawing --------------------------------------------------------------------------------

    def _draw_bar(self) -> None:
        bar = self.bar
        bar.delete("all")
        width = bar.winfo_width()
        if self.finished or width <= 1:
            return
        height = self.px(3)
        if self.progress and self.progress[1]:
            done, total = self.progress
            # a sliver from the start, so that the bar is seen to be alive
            share = max(0.03, done / total)
            bar.create_rectangle(0, 0, int(width * share), height, fill=GREEN, width=0)
            return
        self._pulse = (self._pulse + 0.012) % 1.3
        left = int((self._pulse - 0.3) * width)
        bar.create_rectangle(left, 0, left + int(width * 0.3), height, fill=GREEN, width=0)

    def _schedule_redraw(self) -> None:
        if self._redraw_job is None and not self._closed:
            self._redraw_job = self._later(15, self._redraw)

    def _rounded(self, x0, y0, x1, y1, radius, **kwargs) -> int:
        points = [
            x0 + radius, y0, x1 - radius, y0, x1, y0, x1, y0 + radius,
            x1, y1 - radius, x1, y1, x1 - radius, y1, x0 + radius, y1,
            x0, y1, x0, y1 - radius, x0, y0 + radius, x0, y0,
        ]  # fmt: skip
        return self.canvas.create_polygon(points, smooth=True, **kwargs)

    def _redraw(self) -> None:
        self._redraw_job = None
        if self._closed:
            return
        canvas = self.canvas
        top = canvas.yview()[0]
        canvas.delete("all")
        laid_out = canvas.winfo_width() > 1
        width = max(canvas.winfo_width(), self.px(320))
        margin, gap = self.px(MARGIN), self.px(GAP)
        y = margin
        self._icon_at.clear()
        if self.failure is not None:
            y = self._draw_message(margin, y, width - 2 * margin) + gap
        else:
            for index, card in enumerate(self.cards):
                y = self._draw_card(card, index, margin, y, width - 2 * margin) + gap
        if self._tip is not None and self._tip in self._icon_at:
            self._draw_tip(self._tip)
        content = y - gap + margin if y > margin else 0
        canvas.configure(scrollregion=(0, 0, width, max(1, content)))
        if laid_out:
            self._show_scrollbar(content > self._fit_window(content))
        canvas.yview_moveto(top)

    def _fit_window(self, content: int) -> int:
        """Give the window the height its cards need, between one card and the cap, for as
        long as the user has not chosen a height. Returns the room the cards have."""
        if self._fit and self._zoomed():
            self._fit = False
        if not self._fit:
            return self.canvas.winfo_height()
        wanted = min(self._max_height, max(self._min_height, content + self._chrome))
        if wanted != self._fit_height:
            self._fit_height = wanted
            self._fit_settled = False
            self.root.geometry(self._geometry_at(wanted))
        return wanted - self._chrome

    def _geometry_at(self, height: int) -> str:
        """The window at this height. It grows downwards; where that would take it below
        the taskbar it also moves up, by as much as is needed and no further than the top of
        the screen."""
        root = self.root
        size = f"{root.winfo_width()}x{height}"
        lift = lift_for(root.winfo_rooty(), height, self._screen, self.px(TASKBAR))
        place = re.fullmatch(r"\d+x\d+\+(-?\d+)\+(-?\d+)", root.geometry())
        if lift <= 0 or place is None:
            return size
        return f"{size}+{place.group(1)}+{int(place.group(2)) - lift}"

    def _on_configure(self, event) -> None:
        """Once the window has the height it was given, another height is the user's choice
        (an edge dragged, the window maximised): from then on it is left alone."""
        if event.widget is not self.root or not self._fit:
            return
        if event.height == self._fit_height:
            self._fit_settled = True
        elif self._fit_settled:
            self._fit = False

    def _zoomed(self) -> bool:
        try:
            return self.root.state() == "zoomed"
        except Exception:  # noqa: BLE001 - a window system without that state
            return False

    def _show_scrollbar(self, show: bool) -> None:
        if show == self._scroll_shown:
            return
        self._scroll_shown = show
        if show:
            self.scrollbar.pack(side="right", fill="y", before=self.canvas)
        else:
            self.scrollbar.pack_forget()

    def _text(self, x, y, text, font, fill, width=None) -> int:
        """Draw text with its top left corner at (x, y); returns the y below it."""
        options = {"anchor": "nw", "text": text, "font": self.fonts[font], "fill": fill}
        if width is not None:
            options["width"] = max(1, int(width))
        item = self.canvas.create_text(x, y, **options)
        box = self.canvas.bbox(item)
        return box[3] if box else y

    def _draw_message(self, x: int, y: int, width: int) -> int:
        pad = self.px(22)
        inner = width - 2 * pad
        # measured first, then the tile is put underneath
        start = y + pad
        cursor = self._text(x + pad, start, "WildID could not identify these photos", "title", INK)
        cursor = self._text(
            x + pad, cursor + self.px(8), self.failure or "", "body", INK, width=inner
        )
        hint = error_hint(self.failure or "")
        if hint:
            cursor = self._text(x + pad, cursor + self.px(10), hint, "body", INK_2, width=inner)
        bottom = cursor + pad
        tile = self._rounded(x, y, x + width, bottom, self.px(12), fill=SURFACE, outline=LINE)
        self.canvas.tag_lower(tile)
        return bottom

    def _draw_card(self, card: Card, index: int, x: int, y: int, width: int) -> int:
        canvas = self.canvas
        pad = self.px(CARD_PAD)
        thumb = self.px(THUMB)
        text_x = x + pad + thumb + self.px(16)
        text_w = x + width - pad - text_x
        cursor = y + pad

        cursor = self._text(text_x, cursor, card.file_name, "file", INK_2, width=text_w)
        if card.state == WAITING:
            waiting = "Waiting for the engine…" if not self.finished else "Not identified."
            cursor = self._text(text_x, cursor + self.px(6), waiting, "body", INK_2, width=text_w)
        elif card.state == FAILED:
            cursor = self._text(text_x, cursor + self.px(4), "Could not be read", "title", RED)
            cursor = self._text(text_x, cursor + self.px(4), card.error, "body", INK, width=text_w)
        else:
            cursor = self._draw_name(card, index, text_x, cursor + self.px(4), text_w)
            cursor = self._draw_latin(card, index, text_x, cursor + self.px(1), text_w)
            if card.score is not None:
                cursor = self._draw_score(card, text_x, cursor + self.px(10), text_w)
            elif card.review:
                cursor = self._text(text_x, cursor + self.px(6), "Review", "chip", AMBER_TEXT)
            if card.also:
                also = "Also possible: " + " · ".join(card.also)
                cursor = self._text(text_x, cursor + self.px(8), also, "small", INK_2, width=text_w)
            if card.detail:
                cursor = self._text(
                    text_x, cursor + self.px(3), card.detail, "small", INK_2, width=text_w
                )

        bottom = max(cursor + pad, y + pad + thumb + pad)
        tile = self._rounded(x, y, x + width, bottom, self.px(12), fill=SURFACE, outline=LINE)
        canvas.tag_lower(tile)
        image = self.images.get(card.path, self._placeholder)
        canvas.create_image(x + pad, y + pad, anchor="nw", image=image)
        return bottom

    def _draw_name(self, card: Card, index: int, x: int, y: int, width: int) -> int:
        """The name found and, after it, the icon that copies it."""
        if card.score is None:  # "No answer": nothing worth copying
            return self._text(x, y, card.title, "title", INK, width=width)
        room = self.px(ICON) + self.px(8)
        bottom = self._text(x, y, card.title, "title", INK, width=width - room)
        # after the name, or at the line's end when the name wraps
        used = min(self.fonts["title"].measure(card.title), width - room)
        line = self.fonts["title"].metrics("linespace")
        key = f"copy:{index}:title"
        after = self._draw_icon(key, x + used + self.px(8), y + (line - self.px(ICON)) // 2)
        if self._copied == key:
            self._draw_copied(after, y, line)
        return bottom

    def _draw_latin(self, card: Card, index: int, x: int, y: int, width: int) -> int:
        """The scientific name in italics, the icon that copies it and, after that, the
        class it belongs to; "Copied" takes the class's place for a moment."""
        group = card.group
        if not card.latin:
            return self._text(x, y, group, "small", INK_2, width=width) if group else y
        room = self.px(ICON) + self.px(8)
        bottom = self._text(x, y, card.latin, "latin", INK_2, width=width - room)
        used = min(self.fonts["latin"].measure(card.latin), width - room)
        line = self.fonts["latin"].metrics("linespace")
        key = f"copy:{index}:latin"
        after = self._draw_icon(key, x + used + self.px(8), y + (line - self.px(ICON)) // 2)
        tail = f"·  {group}"
        if self._copied == key:
            self._draw_copied(after, y, line)
        elif group and after + self.fonts["small"].measure(tail) <= x + width:
            drop = self.fonts["latin"].metrics("ascent") - self.fonts["small"].metrics("ascent")
            self._text(after, y + drop, tail, "small", INK_2)
        return bottom

    def _draw_icon(self, key: str, x: int, y: int) -> int:
        """One copy icon with its top left corner at (x, y), in the state it is in (plain,
        under the pointer, or just clicked), and its hint when that is up. Returns the x
        after it."""
        self._icon_at[key] = (x, y)
        self.canvas.create_image(x, y, anchor="nw", image=self._icon_image(key), tags=("copy", key))
        return x + self.px(ICON) + self.px(8)

    def _draw_copied(self, x: int, y: int, line: int) -> None:
        """The word after the icon that was just clicked, on the line of the name."""
        drop = (line - self.fonts["chip"].metrics("linespace")) // 2
        self._text(x, y + drop, COPIED_TEXT, "chip", GREEN)

    def _draw_tip(self, key: str) -> None:
        """A dark hint beside the icon or, where the window's width ends, under it (above it
        where its height ends). Drawn last, over everything else."""
        canvas = self.canvas
        canvas.delete("tip")
        x, y = self._icon_at[key]
        icon, gap = self.px(ICON), self.px(6)
        text = LATIN_TIP if key.endswith(":latin") else TITLE_TIP
        font = self.fonts["small"]
        w = font.measure(text) + self.px(16)
        h = font.metrics("linespace") + self.px(8)
        right_edge = canvas.winfo_width() - self.px(MARGIN)
        left, top = x + icon + gap, y + (icon - h) // 2
        if left + w > right_edge:
            left = max(self.px(MARGIN), min(x + icon // 2 - w // 2, right_edge - w))
            top = y + icon + self.px(4)
            if top + h > canvas.canvasy(canvas.winfo_height()):
                top = y - self.px(4) - h
        self._rounded(left, top, left + w, top + h, self.px(6), fill=INK, outline="", tags="tip")
        canvas.create_text(
            left + w // 2, top + h // 2, text=text, font=font, fill=SURFACE, tags="tip"
        )

    def _draw_score(self, card: Card, x: int, y: int, width: int) -> int:
        canvas = self.canvas
        colour = AMBER if card.review else GREEN
        bar_w, bar_h = min(self.px(180), max(self.px(60), width // 3)), self.px(8)
        line_h = self.fonts["score"].metrics("linespace")
        bar_y = y + (line_h - bar_h) // 2
        self._rounded(x, bar_y, x + bar_w, bar_y + bar_h, bar_h // 2, fill=SURFACE_2, outline="")
        score = card.score or 0.0
        filled = max(bar_h, int(bar_w * min(1.0, max(0.0, score))))
        self._rounded(x, bar_y, x + filled, bar_y + bar_h, bar_h // 2, fill=colour, outline="")
        cursor_x = x + bar_w + self.px(10)
        label = f"{score:.2f}"
        canvas.create_text(cursor_x, y, anchor="nw", text=label, font=self.fonts["score"], fill=INK)
        cursor_x += self.fonts["score"].measure(label) + self.px(12)
        if card.review:
            text = "Review" + (f": {card.review_text}" if card.review_text else "")
            chip_w = self.fonts["chip"].measure(text) + self.px(18)
            chip_h = self.fonts["chip"].metrics("linespace") + self.px(6)
            chip_y = y + (line_h - chip_h) // 2
            self._rounded(
                cursor_x, chip_y, cursor_x + chip_w, chip_y + chip_h, chip_h // 2,
                fill=AMBER_SOFT, outline=AMBER,
            )  # fmt: skip
            canvas.create_text(
                cursor_x + chip_w // 2,
                chip_y + chip_h // 2,
                text=text,
                font=self.fonts["chip"],
                fill=AMBER_TEXT,
            )
        return y + line_h


def _windows_setup() -> None:
    """Windows only, and before the first window exists. Ask for real pixels, or the window
    is drawn small and stretched blurry on a scaled display; and give the process an identity
    of its own, or the taskbar shows Python's icon and groups the window with other Python
    programs."""
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WildID.Identify")
    except Exception:  # noqa: BLE001 - not Windows, or an older one: nothing to do
        pass


def _show_on_windows(root) -> None:
    """Windows only. A program started with a hidden show state has its first request to
    show a window turned into "hide", and this one is started through a launcher whose own
    window must stay out of sight. Ask twice, by the frame's handle, and bring the window to
    the front."""
    import sys

    if sys.platform != "win32":
        return
    try:
        import ctypes

        root.update_idletasks()
        frame = int(root.wm_frame(), 0)
        user32 = ctypes.windll.user32
        user32.ShowWindow(frame, 5)  # SW_SHOW; the first call may be swallowed
        user32.ShowWindow(frame, 5)
        user32.SetForegroundWindow(frame)
    except Exception:  # noqa: BLE001 - Tk has shown the window already; this was the extra
        pass


def show(
    *,
    collect: Callable[[], list[str]] | None = None,
    paths: Sequence[str] = (),
    options: dict | None = None,
) -> None:
    """Open the window, do the run, and return when the window is closed."""
    window = ResultWindow(collect=collect, paths=paths, options=options)
    window.start()
    window.mainloop()

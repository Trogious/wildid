"""The result window of the right-click command: what a card says, the run behind the
window against a real local server with the fake classifier, and the window itself where a
screen is available (it is skipped where there is none)."""

from __future__ import annotations

import io

import pytest
from PIL import Image
from test_client import Running

from wildid import client, explorer, window
from wildid.serve import remove_discovery


@pytest.fixture
def running(isolated_cache):
    servers: list[Running] = []

    def start(**kwargs) -> Running:
        servers.append(Running(**kwargs))
        return servers[-1]

    yield start
    for server in servers:
        server.stop()


def prediction(species, common, score, taxon_class="Mammalia"):
    return {"species": species, "common_name": common, "score": score, "class": taxon_class}


JAGUAR = {
    "path": "C:/photos/DSC04512.ARW",
    "ok": True,
    "predictions": [
        prediction("Panthera onca", "Jaguar", 0.962),
        prediction("Puma concolor", "Puma", 0.021),
        prediction("Leopardus pardalis", None, 0.009),
    ],
    "crop": {"detected": True, "confidence": 0.9412, "size": [1308, 1040]},
    "review": False,
    "review_reasons": [],
}


# ----------------------------------------------------------------------------------------------
# what a card says
# ----------------------------------------------------------------------------------------------


def test_a_card_names_the_animal_first_and_lists_what_else_it_could_be():
    card = window.card_from_result(JAGUAR)
    assert card.state == window.DONE and card.file_name == "DSC04512.ARW"
    assert (card.title, card.latin, card.group) == ("Jaguar", "Panthera onca", "Mammalia")
    assert card.score == pytest.approx(0.962) and not card.review
    # a candidate without a common name is listed under its scientific one
    assert card.also == ("Puma 0.02", "Leopardus pardalis 0.01")
    assert card.detail == "The detector found an animal (0.94); its crop was identified."


def test_without_a_common_name_the_scientific_name_is_the_title():
    result = dict(JAGUAR, predictions=[prediction("Dendroaspis viridis", None, 0.31, "Reptilia")])
    card = window.card_from_result(result)
    assert (card.title, card.latin, card.group) == ("Dendroaspis viridis", "", "Reptilia")
    assert card.also == ()


def test_review_reasons_are_said_in_plain_words():
    result = dict(
        JAGUAR,
        review=True,
        review_reasons=[
            "top-1 score 0.312 below 0.5",
            "unconstrained top-1 is not in the place list",
        ],
        crop={"detected": False, "confidence": None, "size": None},
    )
    card = window.card_from_result(result)
    assert card.review and card.review_text == "low score, outside the place list"
    assert card.detail == "The detector found no animal, so the whole frame was identified."
    # a reason this window does not know is passed on as the engine wrote it
    other = window.card_from_result(dict(result, review_reasons=["cell not prefetched"]))
    assert other.review_text == "cell not prefetched"


def test_a_run_without_the_detector_says_nothing_about_it():
    assert window.card_from_result(dict(JAGUAR, crop=None)).detail == ""


def test_a_file_that_failed_and_a_file_without_an_answer():
    failed = window.card_from_result(
        {"path": "/p/broken.jpg", "ok": False, "error": "UnidentifiedImageError: cannot identify"}
    )
    assert failed.state == window.FAILED and failed.file_name == "broken.jpg"
    assert failed.error.startswith("UnidentifiedImageError")
    empty = window.card_from_result({"path": "/p/x.jpg", "ok": True, "predictions": []})
    assert empty.state == window.DONE and empty.title == "No answer" and empty.review
    assert empty.score is None


def test_status_lines():
    done = window.card_from_result(JAGUAR)
    review = window.card_from_result(dict(JAGUAR, review=True, review_reasons=["top-1 score"]))
    failed = window.card_from_result({"path": "/p/b.jpg", "ok": False, "error": "x"})
    assert window.summary_text([done]) == "1 photo identified"
    assert window.summary_text([done, review]) == "2 photos identified · 1 to review"
    assert (
        window.summary_text([done, review, failed])
        == "2 of 3 identified · 1 to review · 1 could not be read"
    )
    assert window.identifying_text(0, 1) == "Identifying the photo…"
    assert window.identifying_text(0, 61) == "Identifying photos 1 to 24 of 61…"
    assert window.identifying_text(48, 61) == "Identifying photos 49 to 61 of 61…"
    assert window.identifying_text(24, 25) == "Identifying photo 25 of 25…"
    assert window.waiting_text("Loading the model.", 2) == "Loading the model."
    assert window.waiting_text("Loading the model.", 34.7) == "Loading the model. (34 s)"


def test_the_footer_says_what_the_run_used_and_that_nothing_is_saved():
    options = client.plugin_defaults()
    assert window.footer_text(None, options) == (
        "bioclip-2 · detector crop on · no place list\n"
        "A score under 0.5 is flagged for review. Results are shown here and saved nowhere."
    )
    document = {"model": "bioclip-2", "candidates": {"count": 867455, "place_label": None}}
    assert window.run_text(document, options) == (
        "bioclip-2 · detector crop on · no place list (867,455 taxa)"
    )
    kenya = {"model": "bioclip-2", "candidates": {"count": 1412, "place_label": "Kenya"}}
    assert window.run_text(kenya, dict(options, crop=False)) == (
        "bioclip-2 · detector crop off · Kenya"
    )


def test_copy_results_is_a_table_that_pastes_into_a_spreadsheet():
    cards = [
        window.card_from_result(JAGUAR),
        window.card_from_result(
            dict(JAGUAR, path="/p/b.jpg", review=True, review_reasons=["top-1 score 0.3 below 0.5"])
        ),
        window.card_from_result({"path": "/p/c.jpg", "ok": False, "error": "truncated"}),
        window.card_from_result(
            dict(JAGUAR, path="/p/d.jpg", predictions=[prediction("Naja nivea", None, 0.7)])
        ),
        window.waiting_card("/p/e.jpg"),
    ]
    assert window.results_as_text(cards).splitlines() == [
        "File\tCommon name\tScientific name\tScore\tNote",
        "DSC04512.ARW\tJaguar\tPanthera onca\t0.962\t",
        "b.jpg\tJaguar\tPanthera onca\t0.962\treview: low score",
        "c.jpg\t\t\t\tcould not be read: truncated",
        "d.jpg\t\tNaja nivea\t0.700\t",
        "e.jpg\t\t\t\tnot identified",
    ]


def test_a_refusal_written_for_a_terminal_gets_a_hint_for_the_start_menu():
    message = "WildID server: bioclip-2 is not in the local cache; run `wildid prefetch` online"
    assert "WildID Setup" in window.error_hint(message)
    assert window.error_hint("the WildID server did not become ready within 300 s") == ""


# ----------------------------------------------------------------------------------------------
# pictures
# ----------------------------------------------------------------------------------------------


def opened(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def test_a_thumbnail_is_the_whole_frame_in_a_rounded_square(bear_jpg, tmp_path):
    tile = opened(window.thumbnail_png(str(bear_jpg), 104, 8))
    assert tile.format == "PNG" and tile.mode == "RGBA" and tile.size == (104, 104)
    assert tile.getpixel((0, 0))[3] == 0 and tile.getpixel((52, 52))[3] == 255  # round corners
    # the frame is 640 x 432: it fills the width, with the tile's own colour above and below
    assert tile.getpixel((52, 3))[:3] == (231, 236, 230)
    assert tile.getpixel((52, 52))[:3] != (231, 236, 230)
    # a transparent PNG and a TIFF go through the same loader as everywhere else
    Image.new("RGBA", (300, 200), (10, 200, 30, 255)).save(tmp_path / "a.png")
    assert opened(window.thumbnail_png(str(tmp_path / "a.png"), 64, 6)).size == (64, 64)
    with pytest.raises(ValueError):
        window.thumbnail_png(str(tmp_path / "missing.jpg"), 64, 6)


def test_the_emblem_and_the_placeholder_are_drawn_not_shipped():
    emblem = opened(window.emblem_png(64))
    assert emblem.size == (64, 64) and emblem.mode == "RGBA"
    assert emblem.getpixel((0, 0))[3] == 0  # rounded tile
    colours = {pixel[:3] for pixel in emblem.get_flattened_data() if pixel[3] == 255}
    assert (23, 33, 27) in colours and (240, 165, 58) in colours  # the dark tile, the amber dot
    assert opened(window.placeholder_png(104, 8)).size == (104, 104)


# ----------------------------------------------------------------------------------------------
# the run behind the window
# ----------------------------------------------------------------------------------------------


def run_events(**kwargs) -> list[tuple[str, object]]:
    events: list[tuple[str, object]] = []
    window.Run(post=lambda event, payload: events.append((event, payload)), **kwargs).work()
    return events


def test_the_run_asks_the_server_and_reports_each_step(running, tmp_path):
    running()
    paths = []
    for i in range(5):
        paths.append(str(tmp_path / f"{i}.jpg"))
        Image.new("RGB", (32, 24), (i, i, i)).save(paths[-1])
    events = run_events(collect=lambda: paths, options={"model": "fake", "k": 2})
    kinds = [kind for kind, _ in events]
    assert kinds == ["status", "paths", "progress", "results", "progress", "done"]
    assert events[0][1] == window.COLLECTING_TEXT and events[1][1] == paths
    assert events[2][1] == (0, 5) and events[4][1] == (5, 5)
    results = events[3][1]["results"]
    assert [r["path"] for r in results] == paths and all(r["ok"] for r in results)


def test_the_run_sends_what_the_plugin_sends_by_default(running, bear_jpg, monkeypatch):
    running()
    sent = []
    real = client.classify

    def spy(paths, options):
        sent.append(dict(options))
        return real(paths, dict(options, model="fake", crop=None))

    monkeypatch.setattr(client, "classify", spy)
    monkeypatch.setattr(client, "warmup", lambda model: {"ok": True})
    events = run_events(paths=[str(bear_jpg)])
    assert sent == [client.plugin_defaults()]
    assert [kind for kind, _ in events][-1] == "done"


def test_a_model_that_is_not_loaded_yet_is_warmed_up_first(running, bear_jpg, monkeypatch):
    running()
    warmed = []
    monkeypatch.setattr(client, "warmup", lambda model: warmed.append(model))
    monkeypatch.setattr(client, "classify", lambda paths, options: {"results": []})
    events = run_events(paths=[str(bear_jpg)], options={"model": "bioclip-2.5"})
    assert warmed == ["bioclip-2.5"]
    assert ("status", window.LOADING_TEXT) in events


def test_what_the_server_refuses_is_shown_not_raised(running, bear_jpg, isolated_cache):
    running(ready=False, error="bioclip-2 is not in the local cache; run `wildid prefetch`")
    events = run_events(paths=[str(bear_jpg)])
    assert events[-1][0] == "error" and "not in the local cache" in events[-1][1]
    remove_discovery()
    assert run_events(paths=[])[-1] == ("error", "No photo was handed over.")


def test_closing_the_window_stops_the_run_between_chunks(running, tmp_path, monkeypatch):
    running()
    paths = [str(tmp_path / f"{i}.jpg") for i in range(60)]
    for p in paths:
        Image.new("RGB", (16, 12)).save(p)
    events: list[tuple[str, object]] = []
    run = window.Run(
        post=lambda event, payload: events.append((event, payload)),
        paths=paths,
        options={"model": "fake"},
    )

    def post(event, payload):
        events.append((event, payload))
        if event == "results":
            run.cancelled.set()  # the window was closed after the first chunk

    run.post = post
    run.work()
    assert [kind for kind, _ in events].count("results") == 1


# ----------------------------------------------------------------------------------------------
# the window itself, where there is a screen
# ----------------------------------------------------------------------------------------------


@pytest.fixture
def screen():
    """A screen the real window may be opened on. Never on macOS: the window is for Windows,
    and Tk there took the whole test run down with a segmentation fault on a CI runner
    (first manual run of the release workflow with these tests, 2026-11-28)."""
    import sys

    if sys.platform == "darwin":
        pytest.skip("the window is not opened on macOS: Tk crashes there without a desktop")
    tkinter = pytest.importorskip("tkinter")
    try:
        probe = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"no screen for tkinter: {exc}")
    probe.destroy()


def pump(view: window.ResultWindow, until, timeout_s: float = 30.0) -> None:
    """Run the window's event loop until `until()` holds, then until it has drawn."""
    import time

    deadline = time.monotonic() + timeout_s
    while not until() and time.monotonic() < deadline:
        view.root.update()
        time.sleep(0.02)
    settle = time.monotonic() + 0.3
    while time.monotonic() < settle:
        view.root.update()
        time.sleep(0.02)


def test_the_window_runs_shows_cards_and_copies(screen, running, tmp_path):
    running()
    paths = []
    for i, name in enumerate(("b.jpg", "a.png", "c.tif")):
        paths.append(str(tmp_path / name))
        Image.new("RGB", (320, 240), (40 * i, 120, 60)).save(paths[-1])
    paths.append(str(tmp_path / "broken.jpg"))
    (tmp_path / "broken.jpg").write_bytes(b"\xff\xd8nope")
    view = window.ResultWindow(collect=lambda: paths, options={"model": "fake", "k": 3})
    try:
        view.start()
        pump(view, lambda: view.finished and len(view.images) == 3)
        assert view.failure is None
        assert [card.state for card in view.cards] == [window.DONE] * 3 + [window.FAILED]
        assert view.cards[0].title == "Brown bear" and view.cards[0].latin == "Ursus arctos"
        assert view.status.cget("text") == "3 of 4 identified · 1 could not be read"
        assert "fake · detector crop off" in view.footer.cget("text")
        assert str(view.copy_button.cget("state")) == "normal"
        assert len(view.images) == 3  # a thumbnail for every readable file
        drawn = [view.canvas.itemcget(i, "text") for i in view.canvas.find_all()
                 if view.canvas.type(i) == "text"]  # fmt: skip
        assert "Brown bear" in drawn and "Could not be read" in drawn and "a.png" in drawn
        view.copy()
        assert view.root.clipboard_get().splitlines()[1].startswith("b.jpg\tBrown bear\t")
    finally:
        view.close()


def test_the_window_shows_a_refusal_with_its_hint(screen, running, bear_jpg):
    running(ready=False, error="bioclip-2 is not in the local cache; run `wildid prefetch`")
    view = window.ResultWindow(paths=[str(bear_jpg)])
    try:
        view.start()
        pump(view, lambda: view.finished)
        assert "not in the local cache" in (view.failure or "")
        assert view.status.cget("text") == "Nothing was identified."
        drawn = " ".join(
            view.canvas.itemcget(i, "text")
            for i in view.canvas.find_all()
            if view.canvas.type(i) == "text"
        )
        assert "WildID could not identify these photos" in drawn and "WildID Setup" in drawn
        assert str(view.copy_button.cget("state")) == "disabled"
    finally:
        view.close()


def test_a_window_that_grows_past_the_screen_moves_up_by_as_much():
    lift = window.lift_for
    assert lift(248, 334, 1080, 56) == 0  # one card on a 1080 screen: it fits where it is
    assert lift(248, 859, 1080, 56) == 83  # four cards: 248 + 859 ends 83 below 1024
    assert lift(175, 648, 768, 56) == 111  # a low screen
    assert lift(40, 900, 768, 56) == 40  # never above the top of the screen
    assert lift(1300, 859, 1080, 56) == 0  # on a monitor below this one: left alone
    assert lift(-900, 859, 1080, 56) == 0  # on a monitor above: left alone


def answers(paths: list[str]) -> dict:
    results = [
        {"path": p, "ok": True, "predictions": [prediction("Ursus arctos", "Brown Bear", 0.9)]}
        for p in paths
    ]
    return {"model": "fake", "results": results}


def test_the_window_is_as_tall_as_its_cards_need(screen):
    # one photo is the usual right-click: a small window, not a large empty one
    one = window.ResultWindow(paths=["/photos/one.jpg"], thumbnails=False)
    many = window.ResultWindow(paths=[], thumbnails=False)
    try:
        one.start(work=False)
        assert one.root.winfo_height() == one._min_height < one._max_height
        one.feed("paths", ["/photos/one.jpg"])
        one.feed("results", answers(["/photos/one.jpg"]))
        one.feed("done")
        pump(one, lambda: one.finished)
        assert one._min_height <= one.root.winfo_height() < one._min_height + one.px(80)
        assert not one.scrollbar.winfo_ismapped()  # nothing to scroll: no scrollbar
        assert one._fit and one._fit_settled

        paths = [f"/photos/{i:02d}.jpg" for i in range(12)]
        many.start(work=False)
        many.feed("paths", paths[:2])
        pump(many, lambda: len(many.cards) == 2)
        two = many.root.winfo_height()
        assert one._min_height < two <= many._max_height
        if two < many._max_height:  # a screen with room for two cards
            assert not many.scrollbar.winfo_ismapped()
        many.feed("paths", paths)
        many.feed("results", answers(paths))
        many.feed("done")
        pump(many, lambda: many.finished)
        assert many.root.winfo_height() == many._max_height  # grown to the cap, no further
        assert many.scrollbar.winfo_ismapped()
        region = [float(v) for v in str(many.canvas.cget("scrollregion")).split()]
        assert region[3] > many.canvas.winfo_height()
        # it grew downwards and, where the screen ended, moved up: all of it is on the screen
        bottom = many.root.winfo_rooty() + many.root.winfo_height()
        assert many.root.winfo_rooty() >= 0
        assert bottom <= many.root.winfo_screenheight() - many.px(window.TASKBAR)
    finally:
        one.close()
        many.close()


def test_a_height_the_user_chose_is_kept(screen):
    view = window.ResultWindow(paths=[], thumbnails=False)
    try:
        view.start(work=False)
        view.feed("paths", ["/photos/a.jpg"])
        pump(view, lambda: len(view.cards) == 1)
        assert view._fit and view._fit_settled
        chosen = view._min_height + view.px(40)
        view.root.geometry(f"{view.root.winfo_width()}x{chosen}")  # an edge dragged
        pump(view, lambda: not view._fit)
        assert not view._fit
        paths = [f"/photos/{i:02d}.jpg" for i in range(8)]
        view.feed("paths", paths)
        view.feed("results", answers(paths))
        view.feed("done")
        pump(view, lambda: view.finished)
        assert view.root.winfo_height() == chosen  # eight cards, and the window stayed
        assert view.scrollbar.winfo_ismapped()
    finally:
        view.close()


# ----------------------------------------------------------------------------------------------
# the entry point the right-click command runs
# ----------------------------------------------------------------------------------------------


def test_the_entry_point_hands_its_path_to_the_window(monkeypatch, isolated_cache, tmp_path):
    shown = []

    class FakeWindow:
        def __init__(self, *, collect):
            self.collect = collect

        def start(self):
            shown.append(self.collect())

        def mainloop(self):
            pass

    monkeypatch.setattr(window, "ResultWindow", FakeWindow)
    first, second = str(tmp_path / "b.arw"), str(tmp_path / "a.jpg")
    assert explorer.main([first, second]) == 0
    assert shown == [[second, first]]  # every path given, sorted by file name


def test_the_entry_point_without_a_window_still_answers(
    monkeypatch, running, bear_jpg, capsys, isolated_cache
):
    running()

    def no_screen(**kwargs):
        raise RuntimeError("no display name and no $DISPLAY environment variable")

    monkeypatch.setattr(window, "ResultWindow", no_screen)
    monkeypatch.setattr(client, "plugin_defaults", lambda: {"model": "fake", "k": 2})
    assert explorer.main([str(bear_jpg)]) == 0
    out = capsys.readouterr().out
    assert "1 photo identified" in out and "bear.jpg\tBrown bear\tUrsus arctos\t0.900" in out
    log = (isolated_cache / explorer.LOG_NAME).read_text(encoding="utf-8")
    assert "no display name" in log  # why there was no window is kept for later


def test_the_entry_point_says_so_when_nothing_was_given(monkeypatch):
    said = []
    monkeypatch.setattr(explorer, "_alert", said.append)
    assert explorer.main([]) == 2
    assert said and "Right-click a photo" in said[0]

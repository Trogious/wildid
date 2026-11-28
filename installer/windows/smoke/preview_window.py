"""Draw the result window of the right-click command with sample answers and save a picture
of the screen. No server and no model are involved: the answers are made up here, for
whatever photos are given, so that the window can be looked at on any machine.

    python preview_window.py OUT.png PHOTO [PHOTO ...] [--state done|running|waiting|error]

Used by installer/windows/smoke/smoke.ps1; also handy when the window's layout is changed.
"""

from __future__ import annotations

import sys

from wildid import client, window

SAMPLES = [
    (("Ursus arctos", "Brown Bear", 0.83), ("Ursus americanus", "American Black Bear", 0.11),
     ("Ursus thibetanus", "Asian Black Bear", 0.02), "Mammalia", 0.94),
    (("Panthera pardus", "Leopard", 0.41), ("Panthera onca", "Jaguar", 0.33),
     ("Acinonyx jubatus", "Cheetah", 0.08), "Mammalia", 0.71),
    (("Chamaeleo dilepis", "Flap-necked Chameleon", 0.92), ("Chamaeleo gracilis", None, 0.03),
     ("Trioceros jacksonii", "Jackson's Chameleon", 0.01), "Reptilia", 0.88),
    (("Dendroaspis viridis", None, 0.18), ("Naja nivea", "Cape Cobra", 0.12),
     ("Dispholidus typus", "Boomslang", 0.09), "Reptilia", None),
]  # fmt: skip


def sample_document(photos: list[str]) -> dict:
    results = []
    for index, path in enumerate(photos):
        if path.lower().endswith(".broken.jpg"):
            results.append({"path": path, "ok": False, "error": "OSError: image file is truncated"})
            continue
        first, second, third, group, found = SAMPLES[index % len(SAMPLES)]
        predictions = [
            {"species": s, "common_name": c, "score": score, "class": group}
            for s, c, score in (first, second, third)
        ]
        low = first[2] < 0.5
        results.append(
            {
                "path": path,
                "ok": True,
                "predictions": predictions,
                "crop": {"detected": found is not None, "confidence": found, "size": [800, 600]},
                "review": low,
                "review_reasons": [f"top-1 score {first[2]:.3f} below 0.5"] if low else [],
            }
        )
    return {
        "model": "bioclip-2",
        "device": "cuda",
        "precision": "tf32",
        "candidates": {"count": 867455, "place_label": None},
        "results": results,
    }


def main(argv: list[str]) -> int:
    state = "done"
    if "--state" in argv:
        at = argv.index("--state")
        state = argv[at + 1]
        del argv[at : at + 2]
    if len(argv) < 2:
        print(__doc__)
        return 2
    out, photos = argv[0], argv[1:]
    view = window.ResultWindow(paths=photos, options=client.plugin_defaults())
    view.start(work=False)
    document = sample_document(photos)
    total = len(photos)
    if state == "error":
        view.feed("paths", photos)
        view.feed(
            "error",
            "WildID server: bioclip-2 is not in the local cache; "
            "run `wildid prefetch --model bioclip-2` while online",
        )
    elif state == "waiting":
        view.feed("paths", photos)
        view.feed("status", window.LOADING_TEXT)
    elif state == "running":
        half = max(1, total // 2)
        view.feed("paths", photos)
        view.feed("results", dict(document, results=document["results"][:half]))
        view.feed("progress", (half, total))
    else:
        view.feed("paths", photos)
        view.feed("results", document)
        view.feed("progress", (total, total))
        view.feed("done")

    def grab() -> None:
        from PIL import ImageGrab

        view.root.update()
        ImageGrab.grab().save(out)
        size = f"{view.root.winfo_width()}x{view.root.winfo_height()}"
        scroll = "the cards scroll" if view.scrollbar.winfo_ismapped() else "no scrollbar"
        print(f"{total} photo(s), {state}: window {size} px, {scroll}")
        view.close()

    view.root.after(5000, grab)  # long enough for the thumbnails of large files
    view.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

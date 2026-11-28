"""Image discovery and loading: JPEG, PNG, TIFF and RAW (embedded preview) to PIL RGB.

Loaders never raise into the batch loop; they return a LoadResult with an error string.
RAW files are never demosaiced in the normal path (plan D10); demosaic is a logged fallback
for files with no usable embedded preview.

Three decode paths, chosen by what the file is, not by its name (ADR 0003 §6):
- JPEG and MPO: reduced-scale decode straight from the DCT (Pillow's draft mode).
- RAW: the embedded preview through rawpy, itself a JPEG in nearly every camera.
- everything else Pillow opens, PNG and TIFF above all: decoded in full, since these formats
  carry no reduced-size copy, then brought to the same size the JPEG path would produce.
"""

from __future__ import annotations

import functools
import io
import logging
import os
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from wildid.constants import (
    DEFAULT_EXTENSIONS,
    MAX_DECODE_PX,
    RAW_EXTENSIONS,
    RAW_PREVIEW_MIN_PX,
    SKIP_DIR_NAMES,
)

log = logging.getLogger(__name__)


PostLoad = Callable[[Image.Image], Image.Image]


@dataclass(slots=True)
class LoadResult:
    path: Path
    image: Image.Image | None
    error: str | None = None
    source: str = ""  # "jpeg" | "png" | "tiff" | "raw-preview" | "raw-demosaic"
    size: tuple[int, int] | None = None  # decoded size, before any `post` transform

    @property
    def ok(self) -> bool:
        return self.image is not None


def normalise_extensions(extensions: str | Iterable[str]) -> set[str]:
    """'jpg, .JPEG,arw' -> {'jpg', 'jpeg', 'arw'}."""
    if isinstance(extensions, str):
        extensions = extensions.split(",")
    out = {e.strip().lower().lstrip(".") for e in extensions}
    out.discard("")
    return out


def _suffix(path: Path) -> str:
    return path.suffix.lower().lstrip(".")


def _skip_dir(name: str) -> bool:
    return name.startswith(".") or name in SKIP_DIR_NAMES


def discover(root: Path, extensions: Iterable[str] = DEFAULT_EXTENSIONS) -> list[Path]:
    """All files under `root` (recursively) whose extension is in the whitelist, in a
    deterministic order. A file path is returned as-is (the caller checks its extension)."""
    exts = normalise_extensions(extensions)
    if root.is_file():
        return [root]
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a file or directory")
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d))
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            p = Path(dirpath) / name
            if _suffix(p) in exts:
                found.append(p)
    return found


_ORIENTATION_TAG = 0x0112
# EXIF orientation -> the transposition that shows the picture upright (as ImageOps.exif_transpose)
_UPRIGHT = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
_ALPHA_MODES = frozenset({"RGBA", "RGBa", "LA", "La", "PA"})
# modes whose `transparency` entry (a PNG tRNS chunk, a GIF index) Pillow can turn into alpha
_KEYED_MODES = frozenset({"1", "L", "P", "RGB"})
# image mode -> the ICC colour space a profile must describe to be applied to it
_ICC_SPACE = {"RGB": "RGB", "L": "GRAY", "CMYK": "CMYK"}


def _draft_scale(size: tuple[int, int], target: int) -> int:
    """The reduction Pillow's JPEG draft mode picks for an image of this size: the largest
    of 8, 4 and 2 that keeps both sides at or above `target`, else 1."""
    scale = min(size[0] // target, size[1] // target)
    return next((s for s in (8, 4, 2) if scale >= s), 1)


def _flatten_on_white(im: Image.Image) -> Image.Image:
    """Transparent areas become white (owner decision, 2026-11-28). A plain convert("RGB")
    would instead show whatever colour the file stores under them, often black."""
    if im.mode == "La":
        im = im.convert("LA")
    rgba = im.convert("RGBA")
    out = Image.new("RGB", rgba.size, (255, 255, 255))
    out.paste(rgba, mask=rgba.getchannel("A"))
    return out


def _grey16_to_8(im: Image.Image) -> Image.Image:
    """16-bit greyscale to 8-bit by its high byte. Pillow's own conversion clips at 255
    instead, which turns such a picture almost entirely white."""
    import numpy as np

    return Image.fromarray((np.asarray(im) >> 8).astype(np.uint8))


def _icc_to_srgb(im: Image.Image, icc: bytes) -> Image.Image:
    """Convert from an embedded profile to sRGB the way an editor's export does: relative
    colorimetric with black point compensation."""
    from PIL import ImageCms

    converted = ImageCms.profileToProfile(
        im,
        ImageCms.ImageCmsProfile(io.BytesIO(icc)),
        ImageCms.createProfile("sRGB"),
        renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
        outputMode="RGB",
        flags=ImageCms.Flags.BLACKPOINTCOMPENSATION,
    )
    if converted is None:
        raise ValueError("the colour conversion returned no image")
    return converted


@functools.lru_cache(maxsize=32)
def _profile_applies(icc: bytes, mode: str) -> bool:
    """Whether an embedded profile is to be converted for an image of this mode: it must
    describe that colour space, and converting must move some value by more than one level.
    A profile that is sRGB under whatever name moves none, and its pictures (most exported
    files) are spared a conversion that costs time and changes nothing. Decided once per
    profile, on every 16th level of each channel."""
    import numpy as np
    from PIL import ImageCms

    space = ImageCms.ImageCmsProfile(io.BytesIO(icc)).profile.xcolor_space.strip()
    if space != _ICC_SPACE[mode]:
        return False
    if mode == "CMYK":
        return True
    if mode == "L":
        probe = Image.fromarray(np.arange(256, dtype=np.uint8)[None, :])
    else:
        levels = np.linspace(0, 255, 17).round().astype(np.uint8)
        grid = np.stack(np.meshgrid(levels, levels, levels, indexing="ij"), axis=-1)
        probe = Image.fromarray(grid.reshape(1, -1, 3))
    before = np.asarray(probe.convert("RGB")).astype(np.int16)
    after = np.asarray(_icc_to_srgb(probe, icc)).astype(np.int16)
    return int(np.abs(after - before).max()) > 1


def _to_srgb(im: Image.Image, icc: bytes | None) -> Image.Image:
    """RGB for the model. An embedded colour profile is applied here: a wide-gamut file
    (ProPhoto or Adobe RGB, the usual result of a round trip through an editor) read as if
    it were sRGB comes out flat and off-colour. Without a usable profile the pixels are
    taken as they are, like the JPEG path does."""
    if im.mode not in _ICC_SPACE:  # YCbCr, LAB, RGBX...: a profile describes the RGB behind them
        im = im.convert("RGB")
    if icc:
        try:
            if _profile_applies(icc, im.mode):
                return _icc_to_srgb(im, icc)
        except Exception as exc:  # noqa: BLE001 - a broken profile must not cost the photo
            log.debug("embedded colour profile ignored: %s: %s", type(exc).__name__, exc)
    return im.convert("RGB")


def _orientation(im: Image.Image) -> int:
    """The EXIF orientation still to be applied to a decoded image, 1 (upright) when none.

    Pillow rotates a TIFF by itself while decoding (the version locked here does) and then
    drops the tag, so for TIFF the answer is whatever is left in its tag table: nothing where
    Pillow did the work, the tag where it did not. Asking only after the decode keeps the two
    from adding up to a double rotation."""
    try:
        tags = getattr(im, "tag_v2", None)
        source = tags if tags is not None else im.getexif()
        return int(source.get(_ORIENTATION_TAG, 1))
    except Exception as exc:  # noqa: BLE001 - unreadable EXIF: the pixels are still good
        log.debug("EXIF block ignored: %s: %s", type(exc).__name__, exc)
        return 1


def _decode_full(im: Image.Image, target: int) -> Image.Image:
    """An opened file of any format without a reduced-scale decoder -> upright 8-bit RGB at
    the size the JPEG path would give a file of the same dimensions.

    Order matters: transparency is resolved at full size (averaging colour under transparent
    pixels would bleed it into the edges), the reduction comes before the colour conversion
    and the rotation because both are far cheaper on the small image (a TIFF is the
    exception: Pillow has already rotated it by the time it is decoded). The caller's
    `max_px` bound stays after the colour conversion although converting the smaller image
    would be quicker: resampling in the file's own colour space moved the result further
    from the sRGB picture (measured, ADR 0003 §6)."""
    # Decode first, then ask for the orientation: a PNG may keep its EXIF chunk behind the
    # pixel data, and a damaged file must fail here, not be forgiven inside _orientation().
    im.load()
    orientation = _orientation(im)
    icc = im.info.get("icc_profile")
    if im.mode in _ALPHA_MODES or ("transparency" in im.info and im.mode in _KEYED_MODES):
        im = _flatten_on_white(im)
    elif im.mode in ("1", "P"):
        im = im.convert("RGB")  # reduce() takes neither
    elif im.mode.startswith("I;16"):
        im = _grey16_to_8(im)
    elif im.mode in ("I", "F"):
        raise ValueError(
            "32-bit and signed 16-bit greyscale are not supported (save as 8-bit or 16-bit)"
        )
    scale = _draft_scale(im.size, target)
    if scale > 1:
        im = im.reduce(scale)
    im = _to_srgb(im, icc)
    upright = _UPRIGHT.get(orientation)
    return im.transpose(upright) if upright is not None else im


def _open_with_pillow(fp, *, max_px: int | None = None) -> tuple[Image.Image, str]:
    """Open with PIL: JPEGs at reduced scale (DCT draft), every other format in full and
    then reduced to match; EXIF orientation fixed, RGB. Returns the image and what it was
    read from ("jpeg", "png", "tiff", ...), for the debug log.

    With `max_px` the result is also bounded to that many pixels on the long side (memory
    bound for the detector-crop stage, which decodes larger than the default)."""
    target = max_px or MAX_DECODE_PX
    with Image.open(fp) as im:
        if im.format in ("JPEG", "MPO"):
            im.draft("RGB", (target, target))
            im = ImageOps.exif_transpose(im)
            im = im.convert("RGB")
            source = "jpeg"
        else:
            source = (im.format or "image").lower()
            im = _decode_full(im, target)
    if max_px and max(im.size) > max_px:
        im.thumbnail((max_px, max_px))
    return im, source


def load_raw(path: Path, *, max_px: int | None = None) -> tuple[Image.Image, str]:
    """Embedded preview of a RAW file (fast). Demosaic only when no preview is usable."""
    import rawpy  # binary dependency; keep it local to the RAW path

    with rawpy.imread(str(path)) as raw:
        try:
            thumb = raw.extract_thumb()
        except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError) as exc:
            log.warning("%s: no usable embedded preview (%s); demosaicing at half size", path, exc)
            return _demosaic(raw, max_px), "raw-demosaic"
        if thumb.format == rawpy.ThumbFormat.JPEG:
            image, _ = _open_with_pillow(io.BytesIO(thumb.data), max_px=max_px)
        else:
            image = Image.fromarray(thumb.data).convert("RGB")
        if min(image.size) < RAW_PREVIEW_MIN_PX:
            log.warning(
                "%s: embedded preview is only %dx%d; demosaicing at half size",
                path,
                *image.size,
            )
            return _demosaic(raw, max_px), "raw-demosaic"
        return image, "raw-preview"


def _demosaic(raw, max_px: int | None) -> Image.Image:
    rgb = raw.postprocess(half_size=True, use_camera_wb=True, output_bps=8)
    image = Image.fromarray(rgb).convert("RGB")
    if max_px and max(image.size) > max_px:
        image.thumbnail((max_px, max_px))
    return image


def load_image(
    path: Path, *, max_px: int | None = None, post: PostLoad | None = None
) -> LoadResult:
    """Load one file. Never raises; failures come back as LoadResult.error.

    `post` runs in the loading thread on the decoded image (the model's pre-shrink), so the
    expensive resize happens in parallel instead of inside the serial predict loop."""
    try:
        if _suffix(path) in RAW_EXTENSIONS:
            image, source = load_raw(path, max_px=max_px)
        else:
            image, source = _open_with_pillow(path, max_px=max_px)
        size = image.size
        if post is not None:
            image = post(image)
        return LoadResult(path=path, image=image, source=source, size=size)
    except Exception as exc:  # noqa: BLE001 - any decode failure is a per-file error
        return LoadResult(path=path, image=None, error=f"{type(exc).__name__}: {exc}")


def default_workers() -> int:
    """Loader threads for decode + pre-shrink. Measured on a 32-core box: 8 beats 16 (more
    threads contend with the main thread's GIL work) and 4; 8 is the cap."""
    return max(2, min(8, os.cpu_count() or 4))


def load_many(
    paths: Sequence[Path],
    workers: int | None = None,
    *,
    max_px: int | None = None,
    post: PostLoad | None = None,
) -> list[LoadResult]:
    """Load several files in a thread pool, preserving order."""
    with ThreadPoolExecutor(max_workers=workers or default_workers()) as pool:
        return list(pool.map(lambda p: load_image(p, max_px=max_px, post=post), paths))


def iter_loaded_chunks(
    paths: Sequence[Path],
    chunk_size: int,
    workers: int | None = None,
    *,
    max_px: int | None = None,
    post: PostLoad | None = None,
) -> Iterator[list[LoadResult]]:
    """Yield chunks of loaded images; the next chunk decodes while the caller uses this one."""
    chunks = [list(paths[i : i + chunk_size]) for i in range(0, len(paths), chunk_size)]
    with ThreadPoolExecutor(max_workers=workers or default_workers()) as pool:
        pending: list[Future[LoadResult]] | None = None
        for chunk in chunks:
            futures = [pool.submit(load_image, p, max_px=max_px, post=post) for p in chunk]
            if pending is not None:
                yield [f.result() for f in pending]
            pending = futures
        if pending is not None:
            yield [f.result() for f in pending]

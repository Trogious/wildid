"""PNG and TIFF input (ADR 0003 §6). Every file is made by the test itself, in tmp_path;
nothing is committed. Small hand-written encoders cover what Pillow cannot write: 16-bit
PNG, 16-bit and unusual TIFFs, and a colour profile that is not sRGB."""

from __future__ import annotations

import io
import logging
import struct
import zlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageCms, ImageOps, PngImagePlugin

from wildid.constants import DEFAULT_EXTENSIONS, MAX_DECODE_PX
from wildid.images import _draft_scale, _open_with_pillow, discover, load_image, load_many

WHITE = (255, 255, 255)

# ----------------------------------------------------------------------------------------------
# writers
# ----------------------------------------------------------------------------------------------


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def write_png16(path: Path, arr: np.ndarray) -> Path:
    """A 16-bit PNG from a uint16 array: (h, w) grey, (h, w, 2) grey + alpha, (h, w, 3) RGB,
    (h, w, 4) RGBA. Pillow reads these and cannot write them."""
    h, w = arr.shape[:2]
    channels = 1 if arr.ndim == 2 else arr.shape[2]
    colour_type = {1: 0, 2: 4, 3: 2, 4: 6}[channels]
    rows = arr.astype(">u2").reshape(h, -1)
    lines = b"".join(b"\x00" + row.tobytes() for row in rows)  # filter type 0 on every line
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 16, colour_type, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(lines))
        + png_chunk(b"IEND", b"")
    )
    return path


def png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    """(type, whole chunk) for every chunk of a PNG."""
    pos, out = 8, []
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        out.append((data[pos + 4 : pos + 8], data[pos : pos + 12 + length]))
        pos += 12 + length
    return out


def move_exif_behind_pixels(path: Path) -> Path:
    """Rewrite a PNG so its eXIf chunk follows the pixel data, which the format allows."""
    data = path.read_bytes()
    chunks = png_chunks(data)
    exif = next(c for k, c in chunks if k == b"eXIf")
    end = next(c for k, c in chunks if k == b"IEND")
    body = b"".join(c for k, c in chunks if k not in (b"eXIf", b"IEND"))
    path.write_bytes(data[:8] + body + exif + end)
    assert [k for k, _ in png_chunks(path.read_bytes())][-2:] == [b"eXIf", b"IEND"]
    return path


def write_tiff(
    path: Path,
    arr: np.ndarray,
    *,
    big: bool = False,
    photometric: int | None = None,
    extra: tuple[int, ...] | None = None,
    sample_format: int | None = None,
    orientation: int | None = None,
) -> Path:
    """A minimal single-strip uncompressed TIFF in either byte order, for sample layouts
    Pillow does not write: 16 bits per channel, float, signed, the three kinds of extra
    sample (0 unspecified, 1 associated alpha, 2 unassociated alpha)."""
    e = ">" if big else "<"
    h, w = arr.shape[:2]
    channels = 1 if arr.ndim == 2 else arr.shape[2]
    pixels = arr.astype(arr.dtype.newbyteorder(e)).tobytes()
    if photometric is None:
        photometric = 1 if channels < 3 else 2
    entries: list[tuple[int, int, int, bytes]] = []  # tag, type, count, packed value

    def short(tag: int, *values: int) -> None:
        entries.append((tag, 3, len(values), struct.pack(e + "H" * len(values), *values)))

    def long(tag: int, *values: int) -> None:
        entries.append((tag, 4, len(values), struct.pack(e + "I" * len(values), *values)))

    long(256, w)
    long(257, h)
    short(258, *([arr.dtype.itemsize * 8] * channels))
    short(259, 1)  # no compression
    short(262, photometric)
    long(273, 0)  # strip offset, filled in below
    if orientation is not None:
        short(274, orientation)
    short(277, channels)
    long(278, h)
    long(279, len(pixels))
    short(284, 1)  # chunky
    if extra is not None:
        short(338, *extra)
    if sample_format is not None:
        short(339, *([sample_format] * channels))
    entries.sort(key=lambda entry: entry[0])
    data_offset = 8 + 2 + 12 * len(entries) + 4
    blobs = b""
    directory = b""
    for tag, kind, count, value in entries:
        if len(value) > 4:
            pointer = struct.pack(e + "I", data_offset + len(blobs))
            blobs += value + b"\x00" * (len(value) % 2)
            value = pointer
        directory += struct.pack(e + "HHI", tag, kind, count) + value.ljust(4, b"\x00")
    strip_offset = struct.pack(e + "I", data_offset + len(blobs))
    marker = struct.pack(e + "HHI", 273, 4, 1)
    directory = directory.replace(marker + b"\x00" * 4, marker + strip_offset)
    path.write_bytes(
        (b"MM" if big else b"II")
        + struct.pack(e + "HI", 42, 8)
        + struct.pack(e + "H", len(entries))
        + directory
        + struct.pack(e + "I", 0)
        + blobs
        + pixels
    )
    return path


def _s15(value: float) -> bytes:
    return struct.pack(">i", round(value * 65536))


def _xyz(x: float, y: float, z: float) -> bytes:
    return b"XYZ \x00\x00\x00\x00" + _s15(x) + _s15(y) + _s15(z)


def icc_profile(space: bytes, tags: dict[bytes, bytes]) -> bytes:
    """A minimal ICC version 2 display profile: header, tag table, tag data."""
    offset = 128 + 4 + 12 * len(tags)
    table, data = b"", b""
    placed: dict[bytes, tuple[int, int]] = {}
    for signature, blob in tags.items():
        if blob not in placed:  # tags may share their data (the three tone curves do)
            placed[blob] = (offset + len(data), len(blob))
            data += blob + b"\x00" * (-len(blob) % 4)
        table += signature + struct.pack(">II", *placed[blob])
    body = struct.pack(">I", len(tags)) + table + data
    header = (
        struct.pack(">I", 128 + len(body))
        + b"\x00" * 4  # preferred colour management module
        + struct.pack(">I", 0x02100000)  # version 2.1
        + b"mntr"
        + space
        + b"XYZ "
        + struct.pack(">6H", 2026, 1, 1, 0, 0, 0)
        + b"acsp"
        + b"\x00" * 24  # platform, flags, manufacturer, model, attributes
        + struct.pack(">I", 0)  # rendering intent
        + _s15(0.9642)  # the D50 illuminant
        + _s15(1.0)
        + _s15(0.8249)
        + b"\x00" * 48  # creator, profile id, reserved
    )
    assert len(header) == 128
    return header + body


def _common_tags(name: str) -> dict[bytes, bytes]:
    text = name.encode("ascii") + b"\x00"
    description = b"desc\x00\x00\x00\x00" + struct.pack(">I", len(text)) + text + b"\x00" * 78
    return {
        b"desc": description,
        b"cprt": b"text\x00\x00\x00\x00none\x00",
        b"wtpt": _xyz(0.9642, 1.0, 0.8249),
    }


WIDE_GAMMA = 461 / 256  # 1.8 as the profile stores it (8.8 fixed point)
WIDE_CURVE = b"curv\x00\x00\x00\x00" + struct.pack(">IH", 1, 461) + b"\x00\x00"
# ProPhoto (ROMM) primaries: the colour space Lightroom hands to an external editor by default
WIDE_COLORANTS = (
    (0.7976749, 0.2880402, 0.0),
    (0.1351917, 0.7118741, 0.0),
    (0.0313534, 0.0000857, 0.82521),
)
WIDE_RGB = icc_profile(
    b"RGB ",
    {
        **_common_tags("wildid test wide gamut"),
        b"rXYZ": _xyz(*WIDE_COLORANTS[0]),
        b"gXYZ": _xyz(*WIDE_COLORANTS[1]),
        b"bXYZ": _xyz(*WIDE_COLORANTS[2]),
        b"rTRC": WIDE_CURVE,
        b"gTRC": WIDE_CURVE,
        b"bTRC": WIDE_CURVE,
    },
)
GREY_18 = icc_profile(b"GRAY", {**_common_tags("wildid test grey 1.8"), b"kTRC": WIDE_CURVE})
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
# sRGB primaries adapted to D50, the matrix of every sRGB profile
SRGB_D50 = np.array(
    [
        [0.4360747, 0.3850649, 0.1430804],
        [0.2225045, 0.7168786, 0.0606169],
        [0.0139322, 0.0971045, 0.7141733],
    ]
)


def srgb_encode(linear: np.ndarray) -> np.ndarray:
    linear = np.clip(linear, 0.0, 1.0)
    return np.where(linear <= 0.0031308, 12.92 * linear, 1.055 * linear ** (1 / 2.4) - 0.055)


def _sampled_srgb_curve() -> bytes:
    encoded = np.linspace(0.0, 1.0, 1024)
    linear = np.where(encoded <= 0.04045, encoded / 12.92, ((encoded + 0.055) / 1.055) ** 2.4)
    samples = np.round(linear * 65535).astype(">u2").tobytes()
    return b"curv\x00\x00\x00\x00" + struct.pack(">I", 1024) + samples


# sRGB under another name: its primaries and a sampled tone curve, the layout of the profile
# that editors embed in an sRGB export
SRGB_LOOKALIKE = icc_profile(
    b"RGB ",
    {
        **_common_tags("wildid test display"),
        b"rXYZ": _xyz(*SRGB_D50[:, 0]),
        b"gXYZ": _xyz(*SRGB_D50[:, 1]),
        b"bXYZ": _xyz(*SRGB_D50[:, 2]),
        b"rTRC": _sampled_srgb_curve(),
        b"gTRC": _sampled_srgb_curve(),
        b"bTRC": _sampled_srgb_curve(),
    },
)


def wide_to_srgb(rgb: tuple[int, int, int]) -> np.ndarray:
    """What a wide-gamut pixel is in sRGB, worked out here without the colour library."""
    linear = (np.array(rgb) / 255.0) ** WIDE_GAMMA
    xyz = np.array(WIDE_COLORANTS).T @ linear
    return np.round(srgb_encode(np.linalg.inv(SRGB_D50) @ xyz) * 255)


def pixels(image: Image.Image) -> list:
    return list(image.get_flattened_data())


def loaded(path: Path, **kwargs) -> Image.Image:
    res = load_image(path, **kwargs)
    assert res.ok, res.error
    assert res.image.mode == "RGB"
    return res.image


def noise(size: tuple[int, int], seed: int = 7) -> Image.Image:
    """Photo-like enough for a codec: smooth gradients plus grain, different in each channel."""
    rng = np.random.default_rng(seed)
    w, h = size
    x = np.linspace(0, 1, w)[None, :, None]
    y = np.linspace(0, 1, h)[:, None, None]
    base = 255 * (0.5 * x + 0.5 * y * np.array([1.0, 0.6, 0.3])[None, None, :])
    grain = rng.normal(0, 12, (h, w, 3))
    return Image.fromarray(np.clip(base + grain, 0, 255).astype(np.uint8))


# ----------------------------------------------------------------------------------------------
# discovery
# ----------------------------------------------------------------------------------------------


def test_png_and_tiff_are_default_extensions_in_any_case(tmp_path):
    for name in ("a.png", "b.PNG", "c.tif", "d.TIF", "e.tiff", "f.Tiff", "g.gif", "h.bmp", "i.psd"):
        (tmp_path / name).write_bytes(b"x")
    found = discover(tmp_path, DEFAULT_EXTENSIONS)
    assert [p.name for p in found] == ["a.png", "b.PNG", "c.tif", "d.TIF", "e.tiff", "f.Tiff"]


# ----------------------------------------------------------------------------------------------
# PNG
# ----------------------------------------------------------------------------------------------


def test_rgb_png_loads_with_its_pixels_untouched(tmp_path):
    src = noise((64, 48))
    src.save(tmp_path / "a.png")
    res = load_image(tmp_path / "a.png")
    assert res.ok and res.source == "png" and res.size == (64, 48)
    assert res.image.mode == "RGB" and res.image.tobytes() == src.tobytes()


def test_transparent_png_is_put_on_white(tmp_path):
    rgba = Image.new("RGBA", (3, 1))
    rgba.putdata([(200, 10, 10, 255), (200, 10, 10, 0), (200, 10, 10, 128)])
    rgba.save(tmp_path / "t.png")
    # opaque: as it is; fully transparent: white, not the colour stored underneath; half: a mix
    assert pixels(loaded(tmp_path / "t.png")) == [(200, 10, 10), WHITE, (227, 132, 132)]


def test_opaque_alpha_changes_nothing(tmp_path):
    src = noise((40, 30))
    src.save(tmp_path / "rgb.png")
    src.convert("RGBA").save(tmp_path / "rgba.png")
    assert loaded(tmp_path / "rgba.png").tobytes() == loaded(tmp_path / "rgb.png").tobytes()


def test_palette_png_with_and_without_transparency(tmp_path):
    p = Image.new("P", (4, 1))
    p.putpalette([255, 0, 0, 0, 255, 0, 0, 0, 255, 10, 20, 30])
    p.putdata([0, 1, 2, 3])
    p.save(tmp_path / "plain.png")
    p.save(tmp_path / "alphas.png", transparency=bytes([255, 255, 0, 255]))
    p.save(tmp_path / "index.png", transparency=2)
    colours = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (10, 20, 30)]
    assert pixels(loaded(tmp_path / "plain.png")) == colours
    assert pixels(loaded(tmp_path / "alphas.png")) == [*colours[:2], WHITE, colours[3]]
    assert pixels(loaded(tmp_path / "index.png")) == [*colours[:2], WHITE, colours[3]]


def test_png_colour_key_transparency(tmp_path):
    rgb = Image.new("RGB", (2, 1))
    rgb.putdata([(1, 2, 3), (9, 9, 9)])
    rgb.save(tmp_path / "rgb.png", transparency=(1, 2, 3))
    assert pixels(loaded(tmp_path / "rgb.png")) == [WHITE, (9, 9, 9)]
    grey = Image.new("L", (2, 1))
    grey.putdata([7, 200])
    grey.save(tmp_path / "grey.png", transparency=7)
    assert pixels(loaded(tmp_path / "grey.png")) == [WHITE, (200, 200, 200)]


def test_greyscale_bilevel_and_grey_alpha_png(tmp_path):
    grey = Image.new("L", (2, 1))
    grey.putdata([0, 130])
    grey.save(tmp_path / "grey.png")
    assert pixels(loaded(tmp_path / "grey.png")) == [(0, 0, 0), (130, 130, 130)]
    bilevel = Image.new("1", (2, 1))
    bilevel.putdata([0, 255])
    bilevel.save(tmp_path / "bilevel.png")
    assert pixels(loaded(tmp_path / "bilevel.png")) == [(0, 0, 0), WHITE]
    la = Image.new("LA", (2, 1))
    la.putdata([(40, 255), (40, 0)])
    la.save(tmp_path / "la.png")
    assert pixels(loaded(tmp_path / "la.png")) == [(40, 40, 40), WHITE]


def test_16_bit_png_keeps_its_tones(tmp_path):
    ramp = np.tile(np.linspace(0, 65535, 64).astype(np.uint16), (4, 1))
    grey = loaded(write_png16(tmp_path / "grey16.png", ramp))
    row = [px[0] for px in pixels(grey)[:64]]
    # the high byte of every sample: a ramp, not the white sheet Pillow's own conversion gives
    assert row == [int(v) >> 8 for v in ramp[0]]
    assert row[0] == 0 and row[-1] == 255 and row == sorted(row)

    rgb = np.stack([ramp, ramp[:, ::-1], np.full_like(ramp, 0x8000)], axis=2)
    assert pixels(loaded(write_png16(tmp_path / "rgb16.png", rgb)))[0] == (0, 255, 128)

    rgba = np.concatenate([rgb, np.zeros((4, 64, 1), np.uint16)], axis=2)
    rgba[:, :32, 3] = 0xFFFF  # left half opaque, right half transparent
    out = pixels(loaded(write_png16(tmp_path / "rgba16.png", rgba)))
    assert out[0] == (0, 255, 128) and out[63] == WHITE

    grey_alpha = np.stack([ramp, np.full_like(ramp, 0xFFFF)], axis=2)
    grey_alpha[:, 0, 1] = 0
    out = pixels(loaded(write_png16(tmp_path / "ga16.png", grey_alpha)))
    assert out[0] == WHITE and out[32] == (ramp[0, 32] >> 8,) * 3


def test_draft_scale_is_pillows_jpeg_rule():
    assert _draft_scale((9504, 6336), 1024) == 4
    assert _draft_scale((4096, 3072), 1024) == 2
    assert _draft_scale((8192, 8192), 1024) == 8
    assert _draft_scale((20000, 20000), 1024) == 8  # never more than 8
    assert _draft_scale((2047, 5000), 1024) == 1
    assert _draft_scale((640, 432), 1024) == 1
    assert _draft_scale((9504, 6336), 2048) == 2


@pytest.mark.parametrize("ext", ["png", "tif"])
@pytest.mark.parametrize("size", [(4096, 3072), (4100, 4100), (2047, 1365), (5000, 1100)])
def test_decoded_size_is_what_a_jpeg_of_that_size_gives(tmp_path, ext, size):
    flat = Image.new("RGB", size, (90, 120, 60))
    flat.save(tmp_path / "a.jpg")
    flat.save(tmp_path / f"a.{ext}")
    for max_px in (None, 2048, 1200):
        expected = load_image(tmp_path / "a.jpg", max_px=max_px)
        got = load_image(tmp_path / f"a.{ext}", max_px=max_px)
        assert got.ok and got.image.size == expected.image.size and got.size == expected.size
        if max_px:
            assert max(got.image.size) <= max_px


def test_large_png_is_averaged_not_sampled(tmp_path):
    stripes = np.zeros((2048, 4096, 3), np.uint8)
    stripes[:, 1::2] = 255  # one black and one white column under every output pixel
    Image.fromarray(stripes).save(tmp_path / "stripes.png")
    image = loaded(tmp_path / "stripes.png")
    assert image.size == (2048, 1024)
    assert set(np.unique(np.asarray(image))) <= {127, 128}


def test_transparency_is_resolved_before_the_reduction(tmp_path):
    # black under fully transparent pixels must not darken the white they become
    rgba = np.zeros((2048, 2048, 4), np.uint8)
    rgba[:, :1024] = (200, 10, 10, 255)
    Image.fromarray(rgba).save(tmp_path / "half.png")
    image = loaded(tmp_path / "half.png")
    assert image.size == (1024, 1024)
    assert image.getpixel((0, 0)) == (200, 10, 10) and image.getpixel((1023, 0)) == WHITE
    assert image.getpixel((511, 500)) == (200, 10, 10) and image.getpixel((512, 500)) == WHITE


ORIENTED = {
    "png": ("o.png", {}),
    "tiff": ("o.tif", {}),
    "tiff-lzw": ("o.tif", {"compression": "tiff_lzw"}),  # decoded by libtiff, another code path
}


def upright(src: Image.Image, orientation: int) -> Image.Image:
    reference = src.copy()
    reference.getexif()[0x0112] = orientation
    return ImageOps.exif_transpose(reference)


@pytest.mark.parametrize("kind", ORIENTED)
@pytest.mark.parametrize("orientation", range(1, 9))
def test_exif_orientation_is_applied_as_pillow_applies_it(tmp_path, kind, orientation):
    name, save_options = ORIENTED[kind]
    src = noise((5, 3), seed=orientation)
    exif = Image.Exif()
    exif[0x0112] = orientation
    src.save(tmp_path / name, exif=exif, **save_options)
    expected = upright(src, orientation)
    image = loaded(tmp_path / name)
    assert image.size == expected.size
    assert image.tobytes() == expected.tobytes()


def test_orientation_is_what_is_left_to_apply_after_the_decode():
    """The Pillow locked here rotates a TIFF while it decodes it and then drops the tag from
    the tag table; one that does not would leave the tag there for the loader. Either way
    the rotation happens once."""
    from types import SimpleNamespace

    from wildid.images import _orientation

    assert _orientation(SimpleNamespace(tag_v2={})) == 1
    assert _orientation(SimpleNamespace(tag_v2={0x0112: 6})) == 6
    plain = Image.new("RGB", (2, 1))
    assert _orientation(plain) == 1
    plain.getexif()[0x0112] = 3
    assert _orientation(plain) == 3

    class Unreadable:
        tag_v2 = None

        def getexif(self):
            raise ValueError("not EXIF")

    assert _orientation(Unreadable()) == 1


def test_png_orientation_behind_the_pixels_and_from_xmp(tmp_path):
    src = Image.new("RGB", (100, 50), (10, 200, 30))
    exif = Image.Exif()
    exif[0x0112] = 6
    src.save(tmp_path / "late.png", exif=exif)
    move_exif_behind_pixels(tmp_path / "late.png")
    assert loaded(tmp_path / "late.png").size == (50, 100)

    xmp = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description xmlns:tiff="http://ns.adobe.com/tiff/1.0/" tiff:Orientation="8"/>'
        "</rdf:RDF></x:xmpmeta>"
    )
    info = PngImagePlugin.PngInfo()
    info.add_itxt("XML:com.adobe.xmp", xmp)
    src.save(tmp_path / "xmp.png", pnginfo=info)
    assert loaded(tmp_path / "xmp.png").size == (50, 100)


def test_orientation_and_reduction_together(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (4096, 3072), (9, 9, 9)).save(tmp_path / "big.tif", exif=exif)
    Image.new("RGB", (4096, 3072), (9, 9, 9)).save(tmp_path / "big.jpg", exif=exif.tobytes())
    Image.new("RGB", (4096, 3072), (9, 9, 9)).save(tmp_path / "big.png", exif=exif)
    tif, jpg = load_image(tmp_path / "big.tif"), load_image(tmp_path / "big.jpg")
    assert tif.ok and tif.image.size == jpg.image.size == (1536, 2048)
    for max_px in (None, 2048, 1200):
        sizes = {
            load_image(tmp_path / f"big.{ext}", max_px=max_px).image.size
            for ext in ("jpg", "png", "tif")
        }
        assert len(sizes) == 1, (max_px, sizes)
        assert sizes.pop()[1] == (max_px or 2048)  # upright: the long side is the height


def test_unreadable_exif_does_not_cost_the_photo(tmp_path):
    src = noise((32, 24))
    src.save(tmp_path / "ok.png")
    chunks = png_chunks((tmp_path / "ok.png").read_bytes())
    broken = b"\x89PNG\r\n\x1a\n" + chunks[0][1] + png_chunk(b"eXIf", b"not exif at all")
    broken += b"".join(c for _, c in chunks[1:])
    (tmp_path / "broken-exif.png").write_bytes(broken)
    assert loaded(tmp_path / "broken-exif.png").tobytes() == src.tobytes()


@pytest.mark.filterwarnings("ignore:Corrupt EXIF data")  # Pillow's own remark on the junk TIFF
def test_damaged_files_are_per_file_errors(tmp_path):
    noise((300, 200)).save(tmp_path / "ok.png")
    data = (tmp_path / "ok.png").read_bytes()
    (tmp_path / "cut.png").write_bytes(data[: len(data) // 2])
    (tmp_path / "junk.png").write_bytes(b"\x89PNG\r\n\x1a\nnot really")
    noise((300, 200)).save(tmp_path / "ok.tif")
    data = (tmp_path / "ok.tif").read_bytes()
    (tmp_path / "cut.tif").write_bytes(data[: len(data) // 2])
    (tmp_path / "junk.tiff").write_bytes(b"II*\x00garbage")
    (tmp_path / "empty.png").write_bytes(b"")
    for name in ("cut.png", "junk.png", "cut.tif", "junk.tiff", "empty.png"):
        res = load_image(tmp_path / name)
        assert not res.ok and res.image is None, name
        assert res.error and ":" in res.error, name


def test_the_file_decides_the_path_not_its_name(tmp_path):
    big = Image.new("RGB", (4096, 3072), (90, 120, 60))
    big.save(tmp_path / "really-a-jpeg.png", "JPEG")
    res = load_image(tmp_path / "really-a-jpeg.png")
    assert res.ok and res.source == "jpeg" and res.image.size == (2048, 1536)
    rgba = Image.new("RGBA", (2, 1), (5, 5, 5, 0))
    rgba.save(tmp_path / "really-a-png.jpg", "PNG")
    res = load_image(tmp_path / "really-a-png.jpg")
    assert res.ok and res.source == "png" and pixels(res.image) == [WHITE, WHITE]


def test_other_pillow_formats_asked_for_with_ext_take_the_same_path(tmp_path):
    p = Image.new("P", (2, 1))
    p.putpalette([255, 0, 0, 0, 0, 255])
    p.putdata([0, 1])
    p.save(tmp_path / "a.gif", transparency=1)
    res = load_image(tmp_path / "a.gif")
    assert res.ok and res.source == "gif" and pixels(res.image) == [(255, 0, 0), WHITE]


# ----------------------------------------------------------------------------------------------
# TIFF
# ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("compression", ["raw", "tiff_lzw", "tiff_adobe_deflate", "packbits"])
def test_8_bit_tiff_in_every_lossless_compression(tmp_path, compression):
    src = noise((64, 48))
    src.save(tmp_path / "a.tif", compression=compression)
    res = load_image(tmp_path / "a.tif")
    assert res.ok and res.source == "tiff" and res.image.tobytes() == src.tobytes()


def test_jpeg_compressed_tiff(tmp_path):
    src = noise((64, 48))
    src.save(tmp_path / "a.tiff", compression="jpeg")
    image = loaded(tmp_path / "a.tiff")
    assert image.size == (64, 48)
    assert np.abs(np.asarray(image).astype(int) - np.asarray(src).astype(int)).mean() < 12


def test_tiff_alpha_and_extra_channels(tmp_path):
    rgba = np.array([[(200, 10, 10, 255), (200, 10, 10, 0), (100, 0, 0, 128)]], np.uint8)
    # unassociated alpha: colour and coverage stored apart
    out = pixels(loaded(write_tiff(tmp_path / "unassociated.tif", rgba, extra=(2,))))
    assert out[:2] == [(200, 10, 10), WHITE]
    # associated alpha (what Photoshop's "save transparency" writes): colour already multiplied
    out = pixels(loaded(write_tiff(tmp_path / "associated.tif", rgba, extra=(1,))))
    assert out[0] == (200, 10, 10) and out[1] == WHITE
    assert all(abs(a - b) <= 1 for a, b in zip(out[2], (227, 127, 127), strict=True))
    # an extra channel that is not declared as alpha (a saved selection, a mask) is not coverage
    out = pixels(loaded(write_tiff(tmp_path / "unspecified.tif", rgba, extra=(0,))))
    assert out == [(200, 10, 10), (200, 10, 10), (100, 0, 0)]
    # and the same through Pillow's own writer
    Image.fromarray(rgba).save(tmp_path / "pillow.tif")
    assert pixels(loaded(tmp_path / "pillow.tif"))[:2] == [(200, 10, 10), WHITE]


@pytest.mark.parametrize("big", [False, True], ids=["little-endian", "big-endian"])
def test_16_bit_tiff_in_both_byte_orders(tmp_path, big):
    ramp = np.tile(np.linspace(0, 65535, 64).astype(np.uint16), (4, 1))
    grey = loaded(write_tiff(tmp_path / "grey16.tif", ramp, big=big))
    assert [px[0] for px in pixels(grey)[:64]] == [int(v) >> 8 for v in ramp[0]]

    rgb = np.stack([ramp, ramp[:, ::-1], np.full_like(ramp, 0x8000)], axis=2)
    out = pixels(loaded(write_tiff(tmp_path / "rgb16.tif", rgb, big=big)))
    assert out[0] == (0, 255, 128) and out[63] == (255, 0, 128)

    rgba = np.concatenate([rgb, np.zeros((4, 64, 1), np.uint16)], axis=2)
    rgba[:, :32, 3] = 0xFFFF
    out = pixels(loaded(write_tiff(tmp_path / "rgba16.tif", rgba, big=big, extra=(2,))))
    assert out[0] == (0, 255, 128) and out[63] == WHITE


def test_16_bit_compressed_tiff_from_another_writer(tmp_path):
    cv2 = pytest.importorskip("cv2")
    ramp = np.tile(np.linspace(0, 65535, 64).astype(np.uint16), (8, 1))
    bgr = np.stack([np.full_like(ramp, 0x8000), ramp[:, ::-1], ramp], axis=2)
    assert cv2.imwrite(str(tmp_path / "cv.tif"), bgr)  # LZW with a horizontal predictor
    out = pixels(loaded(tmp_path / "cv.tif"))
    assert out[0] == (0, 255, 128) and out[63] == (255, 0, 128)


def test_cmyk_lab_and_inverted_grey_tiff(tmp_path):
    cmyk = np.array([[(0, 0, 0, 0), (0, 255, 255, 0), (0, 0, 0, 255)]], np.uint8)
    out = pixels(loaded(write_tiff(tmp_path / "cmyk.tif", cmyk, photometric=5)))
    assert out == [WHITE, (255, 0, 0), (0, 0, 0)]
    lab = np.array([[(255, 0, 0), (0, 0, 0)]], np.uint8)  # L*, a*, b*: white and black
    out = pixels(loaded(write_tiff(tmp_path / "lab.tif", lab, photometric=8)))
    assert all(v >= 250 for v in out[0]) and all(v <= 5 for v in out[1])
    inverted = np.array([[0, 255]], np.uint8)  # "white is zero"
    out = pixels(loaded(write_tiff(tmp_path / "inverted.tif", inverted, photometric=0)))
    assert out == [WHITE, (0, 0, 0)]
    cmyk16 = np.array([[(0, 0, 0, 0), (0, 65535, 65535, 0), (0, 0, 0, 65535)]], np.uint16)
    for big in (False, True):
        path = write_tiff(tmp_path / "cmyk16.tif", cmyk16, photometric=5, big=big)
        assert pixels(loaded(path)) == [WHITE, (255, 0, 0), (0, 0, 0)]


def test_tiff_sample_formats_that_are_refused_say_why(tmp_path):
    ramp = np.tile(np.linspace(0, 1, 16, dtype=np.float32), (2, 1))
    cases = {
        "float.tif": write_tiff(tmp_path / "float.tif", ramp, sample_format=3),
        "int32.tif": write_tiff(tmp_path / "int32.tif", (ramp * 2**31).astype(np.uint32)),
        "signed16.tif": write_tiff(
            tmp_path / "signed16.tif", (ramp * 32767).astype(np.int16), sample_format=2
        ),
    }
    for name, path in cases.items():
        res = load_image(path)
        assert not res.ok, name
        assert "greyscale are not supported" in res.error, name
    # layouts Pillow itself has no reader for: the error is its own
    rgb = np.stack([ramp, ramp, ramp], axis=2)
    lab16 = np.array([[(65535, 0, 0), (0, 0, 0)]], np.uint16)
    grey_alpha16 = np.array([[(65535, 65535), (0, 0)]], np.uint16)
    unreadable = [
        write_tiff(tmp_path / "float-rgb.tif", rgb, sample_format=3),
        write_tiff(tmp_path / "lab16.tif", lab16, photometric=8),
        write_tiff(tmp_path / "grey-alpha16.tif", grey_alpha16, extra=(2,)),
    ]
    for path in unreadable:
        res = load_image(path)
        assert not res.ok and res.error, path.name


def test_multi_page_tiff_uses_the_first_page(tmp_path):
    first = noise((64, 48))
    first.save(
        tmp_path / "pages.tif", save_all=True, append_images=[Image.new("RGB", (10, 10), "red")]
    )
    assert loaded(tmp_path / "pages.tif").tobytes() == first.tobytes()


# ----------------------------------------------------------------------------------------------
# colour profiles
# ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ext", ["png", "tif"])
def test_a_wide_gamut_profile_is_converted_to_srgb(tmp_path, ext):
    colour = (150, 110, 80)
    Image.new("RGB", (8, 8), colour).save(tmp_path / f"wide.{ext}", icc_profile=WIDE_RGB)
    Image.new("RGB", (8, 8), colour).save(tmp_path / f"plain.{ext}")
    got = loaded(tmp_path / f"wide.{ext}").getpixel((3, 3))
    expected = wide_to_srgb(colour)
    assert all(abs(g - e) <= 2 for g, e in zip(got, expected, strict=True)), (got, expected)
    assert got[0] - colour[0] > 40  # read as sRGB it would have been far duller
    assert loaded(tmp_path / f"plain.{ext}").getpixel((3, 3)) == colour


@pytest.mark.parametrize("ext", ["png", "tif"])
@pytest.mark.parametrize("profile", [SRGB, SRGB_LOOKALIKE], ids=["srgb", "srgb-under-another-name"])
def test_an_srgb_profile_changes_nothing(tmp_path, ext, profile):
    src = noise((64, 48))
    src.save(tmp_path / f"tagged.{ext}", icc_profile=profile)
    assert loaded(tmp_path / f"tagged.{ext}").tobytes() == src.tobytes()


def test_a_profile_is_converted_only_where_it_changes_something():
    from wildid.images import _icc_to_srgb, _profile_applies

    assert _profile_applies(WIDE_RGB, "RGB") is True
    assert _profile_applies(SRGB, "RGB") is False
    assert _profile_applies(SRGB_LOOKALIKE, "RGB") is False
    assert _profile_applies(GREY_18, "L") is True
    assert _profile_applies(GREY_18, "RGB") is False  # a grey profile on a colour image
    assert _profile_applies(WIDE_RGB, "L") is False
    # the look-alike is skipped because converting it would move nothing by more than a level
    cube = np.stack(np.meshgrid(*[np.arange(0, 256, 5)] * 3, indexing="ij"), axis=-1)
    probe = Image.fromarray(cube.reshape(1, -1, 3).astype(np.uint8))
    moved = np.abs(np.asarray(_icc_to_srgb(probe, SRGB_LOOKALIKE)).astype(int) - np.asarray(probe))
    assert moved.max() <= 1


def test_large_wide_gamut_tiff_reduced_and_converted(tmp_path):
    # the common case in a catalog: a large wide-gamut TIFF back from an editor
    colour = (150, 110, 80)
    Image.new("RGB", (4096, 3072), colour).save(
        tmp_path / "edit.tif", icc_profile=WIDE_RGB, compression="tiff_lzw"
    )
    for max_px, size in ((None, (2048, 1536)), (2048, (2048, 1536)), (1200, (1200, 900))):
        res = load_image(tmp_path / "edit.tif", max_px=max_px)
        assert res.ok and res.image.size == size
        got = res.image.getpixel((size[0] // 2, size[1] // 2))
        assert all(abs(g - e) <= 2 for g, e in zip(got, wide_to_srgb(colour), strict=True))


def test_a_grey_profile_applies_to_a_grey_image(tmp_path):
    Image.new("L", (8, 8), 128).save(tmp_path / "grey.tif", icc_profile=GREY_18)
    got = loaded(tmp_path / "grey.tif").getpixel((0, 0))
    expected = round(float(srgb_encode(np.array((128 / 255) ** WIDE_GAMMA))) * 255)
    assert got[0] == got[1] == got[2] and abs(got[0] - expected) <= 2
    assert got[0] > 140  # 128 read as sRGB would have stayed 128


def test_a_profile_that_does_not_fit_or_is_broken_is_ignored(tmp_path, caplog):
    src = noise((32, 24))
    src.save(tmp_path / "grey-profile-on-rgb.png", icc_profile=GREY_18)
    src.save(tmp_path / "junk.png", icc_profile=b"this is not a colour profile")
    src.save(tmp_path / "cut.tif", icc_profile=WIDE_RGB[:200])
    with caplog.at_level(logging.DEBUG, logger="wildid.images"):
        for name in ("grey-profile-on-rgb.png", "junk.png", "cut.tif"):
            assert loaded(tmp_path / name).tobytes() == src.tobytes(), name
    assert "embedded colour profile ignored" in caplog.text


def test_transparent_wide_gamut_png_is_white_then_converted(tmp_path):
    rgba = Image.new("RGBA", (2, 1))
    rgba.putdata([(150, 110, 80, 255), (150, 110, 80, 0)])
    rgba.save(tmp_path / "t.png", icc_profile=WIDE_RGB)
    out = pixels(loaded(tmp_path / "t.png"))
    assert all(abs(g - e) <= 2 for g, e in zip(out[0], wide_to_srgb((150, 110, 80)), strict=True))
    assert out[1] == WHITE  # white is white in every RGB space


def test_profiles_convert_safely_on_the_loader_threads(tmp_path):
    paths = []
    for i in range(48):
        ext = "png" if i % 2 else "tif"
        path = tmp_path / f"{i:02d}.{ext}"
        Image.new("RGB", (300, 200), (150, 110, 80)).save(path, icc_profile=WIDE_RGB)
        paths.append(path)
    results = load_many(paths, workers=8)
    assert all(r.ok for r in results)
    assert len({r.image.tobytes() for r in results}) == 1


# ----------------------------------------------------------------------------------------------
# JPEG and RAW previews: untouched
# ----------------------------------------------------------------------------------------------


def reference_jpeg(fp, max_px: int | None = None) -> Image.Image:
    """The loader as it was before PNG and TIFF joined. The accuracy figures were measured
    with it, so the JPEG path (and the RAW preview that goes through it) must not move."""
    target = max_px or MAX_DECODE_PX
    with Image.open(fp) as im:
        if im.format in ("JPEG", "MPO"):
            im.draft("RGB", (target, target))
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")
    if max_px and max(im.size) > max_px:
        im.thumbnail((max_px, max_px))
    return im


@pytest.fixture(scope="module")
def jpeg_cases(tmp_path_factory) -> list[Path]:
    root = tmp_path_factory.mktemp("jpegs")
    big = noise((2600, 2200))
    exif = Image.Exif()
    exif[0x0112] = 6
    big.save(root / "rotated.jpg", quality=92, exif=exif.tobytes())
    big.save(root / "progressive.jpg", quality=85, progressive=True)
    big.convert("L").save(root / "grey.jpg")
    big.convert("CMYK").save(root / "cmyk.jpg")
    big.save(root / "wide-gamut.jpg", icc_profile=WIDE_RGB)
    big.save(root / "small-subsampling.jpg", subsampling=0, quality=97)
    noise((640, 432)).save(root / "small.jpg")
    big.save(root / "pair.mpo", save_all=True, append_images=[noise((2600, 2200), seed=3)])
    return sorted(root.iterdir())


@pytest.mark.parametrize("max_px", [None, 2048, 1200, 300])
def test_jpeg_path_is_bit_identical_to_the_loader_before(jpeg_cases, bear_jpg, max_px):
    for path in [bear_jpg, *jpeg_cases]:
        expected = reference_jpeg(path, max_px)
        res = load_image(path, max_px=max_px)
        assert res.ok and res.source == "jpeg", path.name
        assert res.image.mode == expected.mode == "RGB", path.name
        assert res.image.size == expected.size, path.name
        assert res.image.tobytes() == expected.tobytes(), path.name


def test_raw_preview_bytes_take_the_jpeg_path_unchanged(jpeg_cases):
    # load_raw hands the camera's embedded JPEG preview to this function as bytes
    for path in jpeg_cases:
        if path.suffix != ".jpg":
            continue
        data = path.read_bytes()
        for max_px in (None, 2048):
            image, source = _open_with_pillow(io.BytesIO(data), max_px=max_px)
            assert source == "jpeg"
            assert image.tobytes() == reference_jpeg(io.BytesIO(data), max_px).tobytes()


def test_a_jpeg_with_a_colour_profile_is_still_read_as_it_is(jpeg_cases):
    # the asymmetry is deliberate: converting here would move the measured JPEG path
    plain = next(p for p in jpeg_cases if p.name == "wide-gamut.jpg")
    with Image.open(plain) as im:
        assert im.info.get("icc_profile") == WIDE_RGB
    assert loaded(plain).tobytes() == reference_jpeg(plain).tobytes()

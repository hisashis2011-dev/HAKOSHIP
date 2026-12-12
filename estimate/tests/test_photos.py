import io
import random

import pytest
from PIL import Image, ImageDraw, ImageFilter

from mitsumori import photos


def _jpeg(im, **kw):
    b = io.BytesIO()
    im.save(b, "JPEG", **kw)
    return b.getvalue()


def _textured(seed=1, size=(1600, 1200)):
    rnd = random.Random(seed)
    im = Image.new("RGB", size, (190, 185, 175))
    d = ImageDraw.Draw(im)
    for _ in range(300):
        x, y = rnd.randint(0, size[0] - 80), rnd.randint(0, size[1] - 60)
        d.rectangle([x, y, x + 60, y + 40], outline=(30, 30, 30), width=3)
    return im


def test_sharp_vs_blurred():
    im = _textured()
    sharp = photos.analyze(_jpeg(im))["blur"]
    blurred = photos.analyze(_jpeg(im.filter(ImageFilter.GaussianBlur(8))))["blur"]
    assert sharp > 500 and blurred < 40


def test_brightness_and_resolution():
    dark = photos.analyze(_jpeg(Image.new("RGB", (800, 600), (10, 10, 10))))
    bright = photos.analyze(_jpeg(Image.new("RGB", (800, 600), (250, 250, 250))))
    assert dark["brightness"] < 45 < 225 < bright["brightness"]
    assert dark["width"] == 800 and dark["height"] == 600


def test_exif_date_extracted_and_gps_stripped():
    im = _textured(size=(400, 300))
    ex = Image.Exif()
    ex[306] = "2026:03:04 10:20:30"
    ex.get_ifd(0x8769)[36867] = "2026:03:04 10:20:30"
    ex.get_ifd(0x8825)[2] = (35.0, 40.0, 0.0)  # GPS
    a = photos.analyze(_jpeg(im, exif=ex))
    assert a["taken_at"] == "2026-03-04T10:20:30"
    out = Image.open(io.BytesIO(a["jpeg"]))
    assert not out.getexif().get_ifd(0x8825) and 306 not in out.getexif()


def test_dhash_similarity():
    im = _textured()
    a = int(photos.analyze(_jpeg(im, quality=90))["ahash"], 16)
    b = int(photos.analyze(_jpeg(im.resize((800, 600)), quality=60))["ahash"], 16)
    c = int(photos.analyze(_jpeg(_textured(seed=99)))["ahash"], 16)
    assert bin(a ^ b).count("1") <= 4 < bin(a ^ c).count("1")


def test_orientation_is_applied():
    im = _textured(size=(400, 200))
    ex = Image.Exif()
    ex[274] = 6  # 90度回転
    a = photos.analyze(_jpeg(im, exif=ex))
    assert Image.open(io.BytesIO(a["jpeg"])).size == (200, 400)


def test_bad_file_rejected():
    with pytest.raises(photos.PhotoError):
        photos.analyze(b"not an image")

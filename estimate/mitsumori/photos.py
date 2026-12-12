"""写真のローカル解析(Pillowのみ。AI不要・外部送信なし)

- 正規化: 向き補正・最大2400pxのJPEG化(GPSなどのEXIFは保存しない)・サムネイル
- 品質: ピンボケ(ラプラシアン分散)・明るさ・解像度
- 撮影日: EXIF DateTimeOriginal
- 重複: 差分ハッシュ(dHash)
"""
import hashlib
import io
from datetime import datetime

from PIL import Image, ImageFilter, ImageOps, ImageStat

MAX_SIDE = 2400
THUMB = 480
_LAP = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


class PhotoError(Exception):
    pass


def _taken_at(img: Image.Image) -> str | None:
    try:
        ex = img.getexif()
        raw = ex.get_ifd(0x8769).get(36867) or ex.get(306)  # DateTimeOriginal / DateTime
        if raw:
            return datetime.strptime(str(raw).strip(), "%Y:%m:%d %H:%M:%S").isoformat()
    except Exception:
        pass
    return None


def blur_score(img: Image.Image) -> float:
    g = img.convert("L")
    g.thumbnail((1024, 1024))  # 解像度に依存しないよう、同じ大きさで比較
    return float(ImageStat.Stat(g.filter(_LAP)).var[0])


def dhash(img: Image.Image) -> str:
    g = img.convert("L").resize((9, 8), Image.LANCZOS)
    px = g.tobytes()
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (px[r * 9 + c] > px[r * 9 + c + 1])
    return f"{bits:016x}"


def analyze(data: bytes) -> dict:
    """画像バイト列を解析し、保存用JPEG・サムネイル・品質値を返す"""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as ex:
        raise PhotoError("画像として読めません") from ex
    taken = _taken_at(img)
    img = ImageOps.exif_transpose(img).convert("RGB")
    w0, h0 = img.size
    if w0 * h0 > 120_000_000:
        raise PhotoError("画像が大きすぎます")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    main = io.BytesIO()
    img.save(main, "JPEG", quality=90)  # EXIF(GPS含む)は引き継がない
    th = img.copy()
    th.thumbnail((THUMB, THUMB))
    thumb = io.BytesIO()
    th.save(thumb, "JPEG", quality=80)
    return {
        "jpeg": main.getvalue(), "thumb": thumb.getvalue(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "width": w0, "height": h0, "taken_at": taken,
        "blur": round(blur_score(img), 1),
        "brightness": round(float(ImageStat.Stat(img.convert("L")).mean[0]), 1),
        "ahash": dhash(img),
    }

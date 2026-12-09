"""修圖：自動調色、縮成寬 1200、左下角壓 Logo。"""
import io
from datetime import datetime

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:  # 沒裝也能處理 JPG
    pass

TARGET_WIDTH = 1200
LOGO_WIDTH = 80        # Logo 寬度（px，以寬 1200 的成品計）
LOGO_MARGIN = 20       # 離左邊、下邊的距離（px）
JPG_QUALITY = 90

_logo_cache = {}


def load_logo(path):
    if path not in _logo_cache:
        logo = Image.open(path).convert("RGBA")
        bbox = logo.getchannel("A").getbbox()
        if bbox:
            logo = logo.crop(bbox)
        h = round(logo.height * LOGO_WIDTH / logo.width)
        _logo_cache[path] = logo.resize((LOGO_WIDTH, h), Image.LANCZOS)
    return _logo_cache[path]


def capture_time(data):
    """讀照片 EXIF 拍攝時間，讀不到回傳 None。"""
    try:
        im = Image.open(io.BytesIO(data))
        exif = im.getexif()
        val = exif.get_ifd(0x8769).get(36867) or exif.get(306)
        if val:
            return datetime.strptime(str(val).strip()[:19], "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass
    return None


def auto_color(im):
    """溫和的自動調色：白平衡、色階、亮度、對比、飽和。"""
    arr = np.asarray(im).astype(np.float32)

    # 白平衡（灰色世界法，只修正一半避免過頭）
    means = arr.reshape(-1, 3).mean(axis=0)
    gray = means.mean()
    gains = 1 + (gray / np.maximum(means, 1) - 1) * 0.5
    gains = np.clip(gains, 0.85, 1.15)
    arr = arr * gains

    # 色階：把最暗 0.5%、最亮 0.5% 拉到黑白（只套用 60%）
    lum = arr.mean(axis=2)
    lo, hi = np.percentile(lum, [0.5, 99.5])
    if hi - lo > 30:
        stretched = (arr - lo) * (255.0 / (hi - lo))
        arr = arr * 0.4 + stretched * 0.6
    arr = np.clip(arr, 0, 255)

    # 亮度：整體太暗就用 gamma 提亮（目標平均亮度約 125）
    mean = arr.mean() / 255.0
    if mean < 0.45:
        gamma = np.log(0.49) / np.log(max(mean, 0.05))
        gamma = max(gamma, 0.7)
        arr = 255.0 * (arr / 255.0) ** gamma

    out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    out = ImageEnhance.Contrast(out).enhance(1.05)
    out = ImageEnhance.Color(out).enhance(1.06)
    return out


def process(data, logo_path):
    """輸入原始檔 bytes，回傳成品 JPG bytes。"""
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im).convert("RGB")

    # 先縮小再調色（較快）
    h = round(im.height * TARGET_WIDTH / im.width)
    im = im.resize((TARGET_WIDTH, h), Image.LANCZOS)
    im = auto_color(im)
    im = im.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))

    logo = load_logo(logo_path)
    im = im.convert("RGBA")
    im.alpha_composite(logo, (LOGO_MARGIN, im.height - logo.height - LOGO_MARGIN))

    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=JPG_QUALITY, optimize=True, progressive=True)
    return buf.getvalue()

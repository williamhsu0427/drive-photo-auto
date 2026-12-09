"""修圖：自動調色、縮成指定寬度、左下角壓 Logo。參數可由雲端「設定」文件調整。"""
import io
import re
from datetime import datetime

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:  # 沒裝也能處理 JPG
    pass

# (名稱, 預設值, 最小, 最大, 說明)
SETTINGS = [
    ("寬度", 1200, 300, 4000, "成品寬度（px），高度照原比例"),
    ("白平衡", 50, 0, 100, "自動修正偏色的強度，0＝不修"),
    ("自動色階", 60, 0, 100, "自動把最暗拉黑、最亮拉白的強度，0＝不做"),
    ("自動提亮", 1, 0, 1, "照片偏暗時自動提亮，1＝開、0＝關"),
    ("亮度", 100, 50, 150, "100＝不變，大於 100 變亮"),
    ("對比", 105, 50, 150, "100＝不變，大於 100 對比變強"),
    ("飽和度", 106, 0, 200, "100＝不變，大於 100 顏色更鮮豔，0＝黑白"),
    ("銳利度", 60, 0, 200, "0＝不銳利化，數字越大越銳利"),
    ("Logo寬度", 80, 0, 600, "Logo 寬度（px），0＝不壓 Logo"),
    ("Logo邊距", 20, 0, 300, "Logo 離左邊和下邊的距離（px）"),
    ("Logo透明度", 100, 0, 100, "100＝完全不透明，50＝半透明"),
    ("JPG品質", 90, 50, 100, "越高越清楚、檔案越大"),
]
DEFAULTS = {name: default for name, default, *_ in SETTINGS}


def settings_text(values=None):
    values = values or DEFAULTS
    lines = [
        "照片自動修圖｜設定",
        "改等號右邊的數字就好，存檔後下次執行生效。刪掉某一行＝用預設值。",
        "",
    ]
    for name, default, lo, hi, desc in SETTINGS:
        lines.append(f"{name} = {values.get(name, default)}    # {desc}（{lo}～{hi}，預設 {default}）")
    return "\n".join(lines) + "\n"


def parse_settings(text):
    """讀「名稱 = 數字」格式，壞掉的行忽略，數字超出範圍會夾在範圍內。"""
    values = dict(DEFAULTS)
    ranges = {name: (lo, hi) for name, _, lo, hi, _ in SETTINGS}
    for line in text.splitlines():
        line = line.split("#")[0].replace("＝", "=").replace(" ", "").replace("　", "")
        m = re.fullmatch(r"(.+?)=([-+]?\d+(?:\.\d+)?)", line)
        if m and m.group(1) in ranges:
            lo, hi = ranges[m.group(1)]
            values[m.group(1)] = min(max(float(m.group(2)), lo), hi)
    return values


_logo_cache = {}


def load_logo(path, width, opacity):
    key = (path, width, opacity)
    if key not in _logo_cache:
        logo = Image.open(path).convert("RGBA")
        bbox = logo.getchannel("A").getbbox()
        if bbox:
            logo = logo.crop(bbox)
        h = max(1, round(logo.height * width / logo.width))
        logo = logo.resize((width, h), Image.LANCZOS)
        if opacity < 100:
            a = logo.getchannel("A").point(lambda v: round(v * opacity / 100))
            logo.putalpha(a)
        _logo_cache[key] = logo
    return _logo_cache[key]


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


def auto_color(im, s):
    arr = np.asarray(im).astype(np.float32)

    # 白平衡（灰色世界法）
    wb = s["白平衡"] / 100
    if wb > 0:
        means = arr.reshape(-1, 3).mean(axis=0)
        gains = 1 + (means.mean() / np.maximum(means, 1) - 1) * wb
        arr = arr * np.clip(gains, 0.8, 1.2)

    # 自動色階
    lv = s["自動色階"] / 100
    if lv > 0:
        lo, hi = np.percentile(arr.mean(axis=2), [0.5, 99.5])
        if hi - lo > 30:
            arr = arr * (1 - lv) + (arr - lo) * (255.0 / (hi - lo)) * lv
    arr = np.clip(arr, 0, 255)

    # 偏暗自動提亮
    if s["自動提亮"] >= 1:
        mean = arr.mean() / 255.0
        if mean < 0.45:
            gamma = max(np.log(0.49) / np.log(max(mean, 0.05)), 0.7)
            arr = 255.0 * (arr / 255.0) ** gamma

    out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    for key, enh in (("亮度", ImageEnhance.Brightness), ("對比", ImageEnhance.Contrast),
                     ("飽和度", ImageEnhance.Color)):
        if s[key] != 100:
            out = enh(out).enhance(s[key] / 100)
    return out


def process(data, logo_path, s=None):
    """輸入原始檔 bytes，回傳成品 JPG bytes。"""
    s = s or DEFAULTS
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im).convert("RGB")

    width = int(s["寬度"])
    h = round(im.height * width / im.width)
    im = im.resize((width, h), Image.LANCZOS)
    im = auto_color(im, s)
    if s["銳利度"] > 0:
        im = im.filter(ImageFilter.UnsharpMask(radius=1.2, percent=int(s["銳利度"]), threshold=2))

    if s["Logo寬度"] > 0 and s["Logo透明度"] > 0:
        logo = load_logo(logo_path, int(s["Logo寬度"]), int(s["Logo透明度"]))
        margin = int(s["Logo邊距"])
        im = im.convert("RGBA")
        im.alpha_composite(logo, (margin, max(0, im.height - logo.height - margin)))

    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=int(s["JPG品質"]), optimize=True, progressive=True)
    return buf.getvalue()

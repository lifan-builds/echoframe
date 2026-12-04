# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Synthetic camera-roll scene painters and library specs for `echoframe demo`."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

DEMO_VISION_MODEL = "echoframe-demo-curator-v1"
DEMO_EMBED_MODEL = "echoframe-demo-embed-v1"
DEMO_EMBED_DIM = 16


def _add_organic_texture(arr: np.ndarray, seed: int, strength: float = 16.0) -> np.ndarray:
    """Add crisp fine-scale organic grain so synthetic scenes match real camera-sensor sharpness."""
    rng = np.random.default_rng(seed)
    h, w, _ = arr.shape
    fine = rng.normal(0.0, strength, size=(h // 2, w // 2, 1)).astype(np.float32)
    fine_up = np.repeat(np.repeat(fine, 2, axis=0), 2, axis=1)[:h, :w, :]
    micro = rng.normal(0.0, strength * 0.45, size=(h, w, 3)).astype(np.float32)
    return np.clip(arr + fine_up + micro, 0, 255)


def _vertical_gradient(w: int, h: int, top_rgb: Tuple[int, int, int], bot_rgb: Tuple[int, int, int]) -> np.ndarray:
    t = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None, None]
    top = np.array(top_rgb, dtype=np.float32)[None, None, :]
    bot = np.array(bot_rgb, dtype=np.float32)[None, None, :]
    return np.broadcast_to(top * (1.0 - t) + bot * t, (h, w, 3)).copy()


def _paint_alpine_sunrise(w: int, h: int, brightness_shift: float = 0.0) -> Image.Image:
    arr = _vertical_gradient(w, h, (20, 34, 68), (222, 146, 118))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    sun_x, sun_y = w * 0.64, h * 0.46
    dist = np.hypot((xx - sun_x) / (w * 0.22), (yy - sun_y) / (h * 0.28))
    glow = np.clip(1.0 - dist, 0.0, 1.0) ** 2.2
    arr += glow[:, :, None] * np.array([65.0, 48.0, 18.0], dtype=np.float32)

    xs = np.linspace(0.0, 1.0, w, dtype=np.float32)
    ridge_far = h * (0.48 - 0.14 * np.sin(xs * 5.2 + 0.5) - 0.06 * np.sin(xs * 14.0) - 0.025 * np.cos(xs * 31.0))
    ridge_mid = h * (0.60 - 0.11 * np.sin(xs * 4.4 + 2.1) - 0.05 * np.cos(xs * 17.5) - 0.02 * np.sin(xs * 39.0))
    ridge_near = h * (0.76 - 0.06 * np.sin(xs * 6.8 + 0.3) - 0.03 * np.abs(np.sin(xs * 48.0)))

    mask_far = yy >= ridge_far[None, :]
    snow_far = mask_far & (yy < ridge_far[None, :] + h * 0.045)
    arr[mask_far] = np.array([76.0, 92.0, 128.0], dtype=np.float32)
    arr[snow_far] = np.array([232.0, 226.0, 236.0], dtype=np.float32)

    mask_mid = yy >= ridge_mid[None, :]
    snow_mid = mask_mid & (yy < ridge_mid[None, :] + h * 0.032)
    arr[mask_mid] = np.array([46.0, 62.0, 92.0], dtype=np.float32)
    arr[snow_mid] = np.array([204.0, 214.0, 232.0], dtype=np.float32)

    mask_near = yy >= ridge_near[None, :]
    arr[mask_near] = np.array([22.0, 34.0, 44.0], dtype=np.float32)

    arr = _add_organic_texture(arr + brightness_shift, seed=101, strength=17.0)
    im = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(im)
    rng = np.random.default_rng(102)
    for tx in range(18, w - 18, 28):
        th = int(rng.integers(h // 10, h // 5))
        base_y = int(ridge_near[min(tx, w - 1)]) + 14
        draw.polygon([(tx, base_y - th), (tx - th // 4, base_y + 24), (tx + th // 4, base_y + 24)], fill=(14, 24, 30))
    return im


def _paint_coastal_sunset(w: int, h: int) -> Image.Image:
    horizon = int(h * 0.54)
    sky = _vertical_gradient(w, horizon, (48, 52, 92), (242, 152, 86))
    sea = _vertical_gradient(w, h - horizon, (38, 66, 98), (16, 28, 48))
    arr = np.vstack([sky, sea])

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    sx, sy = w * 0.56, horizon * 0.88
    sun_r = np.hypot(xx - sx, yy - sy)
    arr[sun_r < w * 0.055] = np.array([255.0, 232.0, 176.0], dtype=np.float32)

    sea_mask = yy >= horizon
    wave = np.sin(yy * 0.55 + np.sin(xx * 0.03) * 2.4) * 0.5 + 0.5
    shimmer = np.exp(-((xx - sx) / (w * 0.14)) ** 2) * (wave > 0.55)
    arr[sea_mask] += shimmer[sea_mask, None] * np.array([150.0, 96.0, 38.0], dtype=np.float32)

    xs = np.linspace(0.0, 1.0, w, dtype=np.float32)
    cliff_y = np.where(xs < 0.36, horizon - h * 0.14 * np.maximum(0.0, 1.0 - xs / 0.36) ** 0.7, h + 10.0)
    arr[yy >= cliff_y[None, :]] = np.array([26.0, 24.0, 34.0], dtype=np.float32)

    arr = _add_organic_texture(arr, seed=201, strength=16.0)
    return Image.fromarray(arr.astype(np.uint8), mode="RGB")


def _paint_hotpot_table(w: int, h: int) -> Image.Image:
    arr = _vertical_gradient(w, h, (88, 56, 38), (54, 34, 22))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    grain = np.sin(yy * 0.12 + np.sin(xx * 0.015) * 3.0) * 10.0
    arr = np.clip(arr + grain[:, :, None], 0, 255)
    arr = _add_organic_texture(arr, seed=301, strength=16.0)
    im = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(im)

    cx, cy, r = w // 2, h // 2, int(min(w, h) * 0.30)
    draw.ellipse([cx - r - 18, cy - r - 18, cx + r + 18, cy + r + 18], fill=(176, 134, 86), outline=(228, 190, 132), width=6)
    draw.pieslice([cx - r, cy - r, cx + r, cy + r], 90, 270, fill=(186, 46, 28))
    draw.pieslice([cx - r, cy - r, cx + r, cy + r], 270, 90, fill=(216, 178, 114))
    draw.line([(cx, cy - r), (cx, cy + r)], fill=(210, 186, 148), width=10)

    rng = np.random.default_rng(302)
    for _ in range(28):
        ang = float(rng.uniform(0, 2 * np.pi))
        rad = float(rng.uniform(r * 0.18, r * 0.84))
        gx, gy = int(cx + np.cos(ang) * rad), int(cy + np.sin(ang) * rad)
        gr = int(rng.integers(10, 24))
        color = (76, 142, 66) if gx > cx else (238, 174, 82)
        draw.ellipse([gx - gr, gy - gr, gx + gr, gy + gr], fill=color, outline=(245, 232, 200), width=2)

    for bx, by, br, fill in [
        (int(w * 0.17), int(h * 0.30), 86, (230, 222, 210)),
        (int(w * 0.83), int(h * 0.28), 82, (226, 216, 204)),
        (int(w * 0.18), int(h * 0.74), 78, (220, 212, 198)),
        (int(w * 0.82), int(h * 0.73), 88, (234, 224, 210)),
    ]:
        draw.ellipse([bx - br, by - br, bx + br, by + br], fill=fill, outline=(120, 96, 76), width=5)
        draw.ellipse([bx - br + 18, by - br + 18, bx + br - 18, by + br - 18], fill=(166, 94, 52))

    draw.line([(int(w * 0.68), int(h * 0.86)), (int(w * 0.92), int(h * 0.56))], fill=(214, 178, 122), width=7)
    draw.line([(int(w * 0.71), int(h * 0.88)), (int(w * 0.94), int(h * 0.60))], fill=(214, 178, 122), width=7)
    return im


def _paint_autumn_grove(w: int, h: int) -> Image.Image:
    arr = _vertical_gradient(w, h, (236, 174, 88), (112, 62, 34))
    arr = _add_organic_texture(arr, seed=401, strength=17.0)
    im = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(im)

    draw.polygon(
        [(int(w * 0.44), int(h * 0.52)), (int(w * 0.56), int(h * 0.52)), (int(w * 0.76), h), (int(w * 0.24), h)],
        fill=(182, 134, 84),
    )
    rng = np.random.default_rng(402)
    for tx in [int(w * f) for f in (0.08, 0.22, 0.34, 0.68, 0.80, 0.92)]:
        tw = int(rng.integers(24, 46))
        draw.rectangle([tx - tw // 2, 0, tx + tw // 2, int(h * 0.88)], fill=(62, 38, 28))

    palette = [(214, 72, 36), (236, 138, 42), (186, 48, 30), (242, 186, 62)]
    for _ in range(220):
        lx = int(rng.integers(0, w))
        ly = int(rng.integers(0, int(h * 0.62)))
        lr = int(rng.integers(14, 48))
        c = palette[int(rng.integers(0, len(palette)))]
        draw.ellipse([lx - lr, ly - lr, lx + lr, ly + lr], fill=c)
    for _ in range(140):
        lx = int(rng.integers(0, w))
        ly = int(rng.integers(int(h * 0.64), h))
        lr = int(rng.integers(6, 14))
        c = palette[int(rng.integers(0, len(palette)))]
        draw.ellipse([lx - lr, ly - lr // 2, lx + lr, ly + lr // 2], fill=c)
    return im


def _paint_portrait_ridge(w: int, h: int) -> Image.Image:
    arr = _vertical_gradient(w, h, (28, 56, 108), (182, 206, 232))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xs = np.linspace(0.0, 1.0, w, dtype=np.float32)
    peak = h * (0.44 - 0.16 * np.exp(-((xs - 0.52) / 0.22) ** 2) - 0.04 * np.sin(xs * 19.0))
    slope = h * (0.64 + 0.10 * np.sin(xs * 4.5 + 1.0) - 0.03 * np.cos(xs * 23.0))

    arr[yy >= peak[None, :]] = np.array([104.0, 126.0, 162.0], dtype=np.float32)
    arr[(yy >= peak[None, :]) & (yy < peak[None, :] + h * 0.09)] = np.array([238.0, 244.0, 250.0], dtype=np.float32)
    arr[yy >= slope[None, :]] = np.array([34.0, 56.0, 74.0], dtype=np.float32)

    arr = _add_organic_texture(arr, seed=501, strength=17.0)
    im = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(im)
    rng = np.random.default_rng(502)
    for tx in range(20, w - 20, 32):
        th = int(rng.integers(h // 10, h // 6))
        by = int(slope[min(tx, w - 1)]) + 24
        draw.polygon([(tx, by - th), (tx - 24, by + 40), (tx + 24, by + 40)], fill=(18, 34, 46))
    return im


def _paint_portrait_chalet(w: int, h: int) -> Image.Image:
    arr = _vertical_gradient(w, h, (20, 40, 78), (94, 128, 168))
    yy, _ = np.mgrid[0:h, 0:w].astype(np.float32)
    arr[yy >= h * 0.64] = np.array([218.0, 228.0, 240.0], dtype=np.float32)
    arr = _add_organic_texture(arr, seed=601, strength=17.0)
    im = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(im)

    cx, base_y = w // 2, int(h * 0.68)
    draw.rectangle([cx - 170, base_y - 190, cx + 170, base_y], fill=(92, 62, 46), outline=(54, 34, 24), width=6)
    draw.polygon([(cx - 210, base_y - 180), (cx, base_y - 340), (cx + 210, base_y - 180)], fill=(236, 242, 248), outline=(140, 158, 178))
    for wx in (cx - 95, cx + 25):
        draw.rectangle([wx, base_y - 140, wx + 70, base_y - 70], fill=(252, 206, 114), outline=(66, 44, 30), width=5)
        draw.line([(wx + 35, base_y - 140), (wx + 35, base_y - 70)], fill=(66, 44, 30), width=4)
        draw.line([(wx, base_y - 105), (wx + 70, base_y - 105)], fill=(66, 44, 30), width=4)

    for tx, th in [(110, 290), (220, 240), (w - 130, 300), (w - 240, 230)]:
        draw.polygon([(tx, base_y - th), (tx - 65, base_y + 10), (tx + 65, base_y + 10)], fill=(22, 46, 54))
    rng = np.random.default_rng(602)
    for _ in range(180):
        sx, sy = int(rng.integers(0, w)), int(rng.integers(0, h))
        sr = int(rng.integers(2, 6))
        draw.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(246, 250, 255))
    return im


def _paint_portrait_golden_pup(w: int, h: int) -> Image.Image:
    arr = _vertical_gradient(w, h, (236, 192, 118), (112, 134, 72))
    arr = _add_organic_texture(arr, seed=701, strength=17.0)
    im = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(im)

    rng = np.random.default_rng(702)
    for _ in range(36):
        bx, by = int(rng.integers(0, w)), int(rng.integers(0, int(h * 0.6)))
        br = int(rng.integers(24, 68))
        draw.ellipse([bx - br, by - br, bx + br, by + br], outline=(250, 224, 156), width=3)

    cx, cy = w // 2, int(h * 0.42)
    draw.ellipse([cx - 210, cy + 120, cx + 210, cy + 560], fill=(208, 152, 74), outline=(168, 114, 48), width=6)
    draw.ellipse([cx - 125, cy + 180, cx + 125, cy + 480], fill=(236, 198, 128))
    draw.rectangle([cx - 140, cy + 135, cx + 140, cy + 180], fill=(186, 46, 42))
    draw.ellipse([cx - 26, cy + 170, cx + 26, cy + 222], fill=(246, 206, 86), outline=(182, 138, 40), width=4)
    draw.ellipse([cx - 235, cy - 85, cx - 105, cy + 140], fill=(176, 118, 48))
    draw.ellipse([cx + 105, cy - 85, cx + 235, cy + 140], fill=(176, 118, 48))
    draw.ellipse([cx - 170, cy - 175, cx + 170, cy + 150], fill=(224, 170, 86), outline=(180, 128, 56), width=6)
    draw.ellipse([cx - 96, cy - 18, cx + 96, cy + 122], fill=(242, 204, 138))
    for ex in (cx - 64, cx + 64):
        draw.ellipse([ex - 22, cy - 72, ex + 22, cy - 28], fill=(38, 28, 22))
        draw.ellipse([ex - 10, cy - 64, ex - 2, cy - 56], fill=(252, 248, 240))
    draw.ellipse([cx - 34, cy - 8, cx + 34, cy + 36], fill=(42, 32, 28))
    draw.arc([cx - 56, cy + 28, cx + 56, cy + 92], 15, 165, fill=(64, 42, 34), width=6)
    return im


def _paint_portrait_cafe(w: int, h: int) -> Image.Image:
    arr = _vertical_gradient(w, h, (226, 184, 132), (118, 82, 54))
    yy, _ = np.mgrid[0:h, 0:w].astype(np.float32)
    arr[yy >= h * 0.62] = np.array([128.0, 86.0, 52.0], dtype=np.float32)
    arr = _add_organic_texture(arr, seed=801, strength=17.0)
    im = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(im)

    for offset in (0, 210):
        draw.polygon(
            [(offset, 0), (offset + 120, 0), (offset + 440, h), (offset + 300, h)],
            outline=(248, 226, 182),
            width=4,
        )

    cx, table_y = w // 2, int(h * 0.68)
    draw.polygon([(cx - 120, table_y), (cx - 72, table_y - 230), (cx + 72, table_y - 230), (cx + 120, table_y)], fill=(78, 46, 30), outline=(238, 224, 206), width=8)
    draw.polygon([(cx - 115, table_y - 340), (cx + 115, table_y - 340), (cx + 42, table_y - 230), (cx - 42, table_y - 230)], fill=(238, 232, 222), outline=(142, 118, 96), width=6)
    mx = cx + 215
    draw.rectangle([mx - 74, table_y - 130, mx + 74, table_y], fill=(236, 226, 210), outline=(136, 108, 84), width=6)
    draw.arc([mx + 44, table_y - 110, mx + 116, table_y - 26], 270, 90, fill=(236, 226, 210), width=12)
    for sx in (cx - 32, cx + 8, cx + 44):
        draw.arc([sx - 18, table_y - 470, sx + 18, table_y - 355], 90, 270, fill=(252, 244, 228), width=5)
    return im


def _paint_parking_receipt(w: int, h: int) -> Image.Image:
    arr = _vertical_gradient(w, h, (58, 60, 66), (42, 44, 48))
    arr = _add_organic_texture(arr, seed=901, strength=15.0)
    im = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(im)

    pad_x, pad_y = int(w * 0.16), int(h * 0.10)
    draw.rectangle([pad_x, pad_y, w - pad_x, h - pad_y], fill=(242, 242, 238), outline=(196, 196, 192), width=4)
    y = pad_y + 70
    for i in range(18):
        line_w = int((w - 2 * pad_x - 90) * (0.45 if i % 4 == 0 else 0.88))
        draw.rectangle([pad_x + 45, y, pad_x + 45 + line_w, y + 14], fill=(42, 44, 48))
        y += 46
    bx = pad_x + 60
    rng = np.random.default_rng(902)
    while bx < w - pad_x - 60:
        bw = int(rng.integers(4, 14))
        draw.rectangle([bx, h - pad_y - 210, bx + bw, h - pad_y - 70], fill=(20, 20, 22))
        bx += bw + int(rng.integers(4, 12))
    return im


def _paint_blurry_shot(w: int, h: int) -> Image.Image:
    rng = np.random.default_rng(1001)
    coarse = rng.integers(85, 165, (h // 24, w // 24, 3), dtype=np.uint8)
    return (
        Image.fromarray(coarse, mode="RGB")
        .resize((w, h), Image.Resampling.BICUBIC)
        .filter(ImageFilter.GaussianBlur(radius=18))
    )


def _save_with_exif_date(im: Image.Image, dst: Path, iso_date: str, *, fmt: str = "JPEG") -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    dt = datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
    if fmt == "PNG":
        im.save(dst, format="PNG", compress_level=0)
    else:
        exif = Image.Exif()
        exif_dt = dt.strftime("%Y:%m:%d %H:%M:%S")
        exif[0x9003] = exif_dt
        exif[0x0132] = exif_dt
        im.save(dst, format="JPEG", quality=94, subsampling=0, exif=exif)
    ts = dt.timestamp()
    os.utime(dst, (ts, ts))


def _theme_embedding(seed_group: int, offset: int) -> List[float]:
    rng = np.random.default_rng(5000 + seed_group * 97)
    base = rng.normal(size=DEMO_EMBED_DIM).astype(np.float32)
    jitter = np.random.default_rng(9000 + offset * 31).normal(scale=0.18, size=DEMO_EMBED_DIM).astype(np.float32)
    vec = base + jitter
    vec = vec / max(float(np.linalg.norm(vec)), 1e-6)
    return [round(float(x), 6) for x in vec]


def _demo_library_specs() -> List[Dict[str, Any]]:
    return [
        {
            "filename": "01_alpine_sunrise.jpg",
            "date": "2024-02-14T07:18:00Z",
            "size": (1600, 1000),
            "format": "JPEG",
            "painter": lambda w, h: _paint_alpine_sunrise(w, h, 0.0),
            "group": 1,
            "vision": {
                "ambient_safe": True,
                "frame_score": 9.4,
                "channels": ["featured", "travel_outdoors"],
                "focal_xy": [0.58, 0.44],
                "color_palette": "alpine_cool",
                "visual_theme": "snow_mountain",
                "display_caption": "Dawn light over pine ridges",
            },
        },
        {
            "filename": "02_coastal_sunset.jpg",
            "date": "2024-07-22T19:42:00Z",
            "size": (1600, 1000),
            "format": "JPEG",
            "painter": _paint_coastal_sunset,
            "group": 2,
            "vision": {
                "ambient_safe": True,
                "frame_score": 9.2,
                "channels": ["featured", "scenic_art", "travel_outdoors"],
                "focal_xy": [0.56, 0.48],
                "color_palette": "warm_gold",
                "visual_theme": "sunset_coast",
                "display_caption": "Golden tide along the headland",
            },
        },
        {
            "filename": "03_hotpot_table.jpg",
            "date": "2025-01-18T18:55:00Z",
            "size": (1600, 1000),
            "format": "JPEG",
            "painter": _paint_hotpot_table,
            "group": 3,
            "vision": {
                "ambient_safe": True,
                "frame_score": 9.0,
                "channels": ["featured", "food_gatherings"],
                "focal_xy": [0.50, 0.50],
                "color_palette": "warm_gold",
                "visual_theme": "shared_dinner",
                "display_caption": "Winter hotpot around the table",
            },
        },
        {
            "filename": "04_autumn_grove.jpg",
            "date": "2023-10-29T15:20:00Z",
            "size": (1600, 1000),
            "format": "JPEG",
            "painter": _paint_autumn_grove,
            "group": 4,
            "vision": {
                "ambient_safe": True,
                "frame_score": 8.8,
                "channels": ["featured", "scenic_art", "travel_outdoors"],
                "focal_xy": [0.50, 0.52],
                "color_palette": "vibrant",
                "visual_theme": "autumn_trees",
                "display_caption": "Sunlit maples above the trail",
            },
        },
        {
            "filename": "05_ridge_lookout.jpg",
            "date": "2025-02-08T10:15:00Z",
            "size": (960, 1440),
            "format": "JPEG",
            "painter": _paint_portrait_ridge,
            "group": 1,
            "vision": {
                "ambient_safe": True,
                "frame_score": 9.1,
                "channels": ["featured", "travel_outdoors"],
                "focal_xy": [0.50, 0.34],
                "color_palette": "alpine_cool",
                "visual_theme": "snow_mountain",
                "display_caption": "Crisp morning on the timber ridge",
            },
        },
        {
            "filename": "06_alpine_chalet.jpg",
            "date": "2025-02-08T16:40:00Z",
            "size": (960, 1440),
            "format": "JPEG",
            "painter": _paint_portrait_chalet,
            "group": 1,
            "vision": {
                "ambient_safe": True,
                "frame_score": 8.9,
                "channels": ["featured", "travel_outdoors"],
                "focal_xy": [0.50, 0.44],
                "color_palette": "alpine_cool",
                "visual_theme": "snow_mountain",
                "display_caption": "Warm cabin lights in evening snow",
            },
        },
        {
            "filename": "07_golden_pup.jpg",
            "date": "2025-05-11T16:10:00Z",
            "size": (960, 1440),
            "format": "JPEG",
            "painter": _paint_portrait_golden_pup,
            "group": 5,
            "vision": {
                "ambient_safe": True,
                "frame_score": 9.3,
                "channels": ["featured", "pets", "family"],
                "focal_xy": [0.50, 0.36],
                "color_palette": "warm_gold",
                "visual_theme": "dog_portrait",
                "display_caption": "Golden retriever in afternoon meadow",
            },
        },
        {
            "filename": "08_cafe_pourover.jpg",
            "date": "2025-05-11T17:45:00Z",
            "size": (960, 1440),
            "format": "JPEG",
            "painter": _paint_portrait_cafe,
            "group": 3,
            "vision": {
                "ambient_safe": True,
                "frame_score": 8.7,
                "channels": ["featured", "food_gatherings"],
                "focal_xy": [0.50, 0.42],
                "color_palette": "warm_gold",
                "visual_theme": "cafe_pastry",
                "display_caption": "Slow pour-over in sunlit oak",
            },
        },
        {
            "filename": "09_parking_receipt.jpg",
            "date": "2025-03-04T12:12:00Z",
            "size": (960, 1440),
            "format": "JPEG",
            "painter": _paint_parking_receipt,
            "group": 6,
            "vision": {
                "ambient_safe": False,
                "frame_score": 2.4,
                "channels": ["scenic_art"],
                "focal_xy": [0.50, 0.50],
                "color_palette": "soft_neutral",
                "visual_theme": "paper_receipt",
                "display_caption": "Garage parking receipt on desk",
            },
        },
        {
            "filename": "10_blurry_motion.png",
            "date": "2025-04-12T20:05:00Z",
            "size": (1600, 1000),
            "format": "PNG",
            "painter": _paint_blurry_shot,
            "group": 2,
            "vision": {
                "ambient_safe": True,
                "frame_score": 8.6,
                "channels": ["scenic_art"],
                "focal_xy": [0.50, 0.50],
                "color_palette": "soft_neutral",
                "visual_theme": "evening_walk",
                "display_caption": "Soft motion blur at dusk",
            },
        },
        {
            "filename": "11_low_res_thumb.jpg",
            "date": "2024-09-02T11:30:00Z",
            "size": (640, 480),
            "format": "JPEG",
            "painter": _paint_coastal_sunset,
            "group": 2,
            "vision": {
                "ambient_safe": True,
                "frame_score": 8.5,
                "channels": ["travel_outdoors"],
                "focal_xy": [0.50, 0.50],
                "color_palette": "warm_gold",
                "visual_theme": "sunset_coast",
                "display_caption": "Compressed messaging thumbnail",
            },
        },
        {
            "filename": "12_burst_duplicate.jpg",
            "date": "2024-02-14T07:18:04Z",
            "size": (1600, 1000),
            "format": "JPEG",
            "painter": lambda w, h: _paint_alpine_sunrise(w, h, 3.0),
            "group": 1,
            "vision": {
                "ambient_safe": True,
                "frame_score": 8.2,
                "channels": ["travel_outdoors"],
                "focal_xy": [0.58, 0.44],
                "color_palette": "alpine_cool",
                "visual_theme": "snow_mountain",
                "display_caption": "Burst frame four seconds later",
            },
        },
    ]


def synthesize_demo_library(source_dir: Path) -> List[Dict[str, Any]]:
    """Create a realistic mini photo library on disk (winners + safety/quality/burst rejections)."""
    source_dir.mkdir(parents=True, exist_ok=True)
    specs = _demo_library_specs()
    for spec in specs:
        w, h = spec["size"]
        im = spec["painter"](w, h)
        _save_with_exif_date(im, source_dir / spec["filename"], spec["date"], fmt=spec["format"])
    return specs

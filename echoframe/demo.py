#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Zero-hardware, zero-API-key EchoFrame demo pipeline and interactive contact sheet."""

from __future__ import annotations

import argparse
from argparse import Namespace
from contextlib import redirect_stdout
from datetime import datetime
import html
import io
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import webbrowser

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from echoframe.extract_iphone_album import (
    RESULTS_FORMAT_V1,
    hamming_hex,
    passes_technical_quality,
    run_pipeline,
    scan_photo_folder,
)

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

    # Shimmering sun path across textured ocean waves
    sea_mask = yy >= horizon
    wave = np.sin(yy * 0.55 + np.sin(xx * 0.03) * 2.4) * 0.5 + 0.5
    shimmer = np.exp(-((xx - sx) / (w * 0.14)) ** 2) * (wave > 0.55)
    arr[sea_mask] += shimmer[sea_mask, None] * np.array([150.0, 96.0, 38.0], dtype=np.float32)

    # Dark coastal headland on left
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

    # Garnish rings & side bowls for crisp culinary detail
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

    # Chopsticks
    draw.line([(int(w * 0.68), int(h * 0.86)), (int(w * 0.92), int(h * 0.56))], fill=(214, 178, 122), width=7)
    draw.line([(int(w * 0.71), int(h * 0.88)), (int(w * 0.94), int(h * 0.60))], fill=(214, 178, 122), width=7)
    return im


def _paint_autumn_grove(w: int, h: int) -> Image.Image:
    arr = _vertical_gradient(w, h, (236, 174, 88), (112, 62, 34))
    arr = _add_organic_texture(arr, seed=401, strength=17.0)
    im = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(im)

    # Sunlit forest trail
    draw.polygon(
        [(int(w * 0.44), int(h * 0.52)), (int(w * 0.56), int(h * 0.52)), (int(w * 0.76), h), (int(w * 0.24), h)],
        fill=(182, 134, 84),
    )
    # Tree trunks & autumn maple clusters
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

    # Timber chalet with warm windows
    cx, base_y = w // 2, int(h * 0.68)
    draw.rectangle([cx - 170, base_y - 190, cx + 170, base_y], fill=(92, 62, 46), outline=(54, 34, 24), width=6)
    draw.polygon([(cx - 210, base_y - 180), (cx, base_y - 340), (cx + 210, base_y - 180)], fill=(236, 242, 248), outline=(140, 158, 178))
    for wx in (cx - 95, cx + 25):
        draw.rectangle([wx, base_y - 140, wx + 70, base_y - 70], fill=(252, 206, 114), outline=(66, 44, 30), width=5)
        draw.line([(wx + 35, base_y - 140), (wx + 35, base_y - 70)], fill=(66, 44, 30), width=4)
        draw.line([(wx, base_y - 105), (wx + 70, base_y - 105)], fill=(66, 44, 30), width=4)

    # Pines & snowfall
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

    # Golden bokeh circles
    rng = np.random.default_rng(702)
    for _ in range(36):
        bx, by = int(rng.integers(0, w)), int(rng.integers(0, int(h * 0.6)))
        br = int(rng.integers(24, 68))
        draw.ellipse([bx - br, by - br, bx + br, by + br], outline=(250, 224, 156), width=3)

    # Stylized golden retriever bust centered in upper-middle third (focal_xy ~ [0.5, 0.36])
    cx, cy = w // 2, int(h * 0.42)
    # Torso & fluffy chest
    draw.ellipse([cx - 210, cy + 120, cx + 210, cy + 560], fill=(208, 152, 74), outline=(168, 114, 48), width=6)
    draw.ellipse([cx - 125, cy + 180, cx + 125, cy + 480], fill=(236, 198, 128))
    # Red collar + gold tag
    draw.rectangle([cx - 140, cy + 135, cx + 140, cy + 180], fill=(186, 46, 42))
    draw.ellipse([cx - 26, cy + 170, cx + 26, cy + 222], fill=(246, 206, 86), outline=(182, 138, 40), width=4)
    # Floppy ears
    draw.ellipse([cx - 235, cy - 85, cx - 105, cy + 140], fill=(176, 118, 48))
    draw.ellipse([cx + 105, cy - 85, cx + 235, cy + 140], fill=(176, 118, 48))
    # Head & muzzle
    draw.ellipse([cx - 170, cy - 175, cx + 170, cy + 150], fill=(224, 170, 86), outline=(180, 128, 56), width=6)
    draw.ellipse([cx - 96, cy - 18, cx + 96, cy + 122], fill=(242, 204, 138))
    # Eyes & nose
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

    # Sunlit diagonal window beams
    for offset in (0, 210):
        draw.polygon(
            [(offset, 0), (offset + 120, 0), (offset + 440, h), (offset + 300, h)],
            outline=(248, 226, 182),
            width=4,
        )

    # Pour-over glass carafe & ceramic dripper
    cx, table_y = w // 2, int(h * 0.68)
    draw.polygon([(cx - 120, table_y), (cx - 72, table_y - 230), (cx + 72, table_y - 230), (cx + 120, table_y)], fill=(78, 46, 30), outline=(238, 224, 206), width=8)
    draw.polygon([(cx - 115, table_y - 340), (cx + 115, table_y - 340), (cx + 42, table_y - 230), (cx - 42, table_y - 230)], fill=(238, 232, 222), outline=(142, 118, 96), width=6)
    # Ceramic mug beside carafe
    mx = cx + 215
    draw.rectangle([mx - 74, table_y - 130, mx + 74, table_y], fill=(236, 226, 210), outline=(136, 108, 84), width=6)
    draw.arc([mx + 44, table_y - 110, mx + 116, table_y - 26], 270, 90, fill=(236, 226, 210), width=12)
    # Steam curls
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
    # Printed receipt rows
    y = pad_y + 70
    for i in range(18):
        line_w = int((w - 2 * pad_x - 90) * (0.45 if i % 4 == 0 else 0.88))
        draw.rectangle([pad_x + 45, y, pad_x + 45 + line_w, y + 14], fill=(42, 44, 48))
        y += 46
    # Barcode block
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


def _classify_dropped_items(
    scanned_items: List[Dict[str, Any]],
    specs_by_id: Dict[str, Dict[str, Any]],
    kept_ids: set[str],
    kept_dhashes: List[str],
) -> List[Dict[str, Any]]:
    dropped: List[Dict[str, Any]] = []
    for item in scanned_items:
        lid = item["local_id"]
        if lid in kept_ids:
            continue
        spec = specs_by_id.get(lid) or {}
        vis = spec.get("vision") or {}
        ok_tech, tech_reason = passes_technical_quality(
            item["orig_width"],
            item["orig_height"],
            item.get("orig_bytes", 0),
            item["sharpness_p99"],
        )
        dh = item.get("dhash_hex") or ""
        if not vis.get("ambient_safe", True):
            gate = "safety_gate"
            label = "Ambient Safety Gate"
            detail = "Receipt / document rejected before display"
        elif not ok_tech:
            gate = f"quality_{tech_reason}"
            reason_labels = {
                "blurry": ("Technical Quality: Blurry", f"sharpness_p99={item['sharpness_p99']} (< 95.0)"),
                "low_res": ("Technical Quality: Low Res", f"{item['orig_width']}×{item['orig_height']} (< 1280×720)"),
                "heavy_compression": ("Technical Quality: Heavy Compression", f"{item['orig_bytes'] // 1024} KB (< 75 KB)"),
                "extreme_aspect": ("Technical Quality: Extreme Aspect", f"aspect={item['aspect_ratio']}"),
            }
            label, detail = reason_labels.get(tech_reason, (f"Technical Quality: {tech_reason}", tech_reason))
        elif dh and any(hamming_hex(dh, prev) <= 7 for prev in kept_dhashes):
            gate = "burst_duplicate"
            label = "Burst Duplicate (64-bit dHash)"
            detail = "Hamming distance ≤ 7 from a higher-ranked winner"
        else:
            gate = "score_or_cap"
            label = "Curation Score / Pacing Gate"
            detail = "Below frame-score floor or temporal density cap"
        dropped.append(
            {
                "local_id": lid,
                "rel_src": f"source/{lid}",
                "gate": gate,
                "label": label,
                "detail": detail,
                "width": item["orig_width"],
                "height": item["orig_height"],
                "size_kb": round(item.get("orig_bytes", 0) / 1024.0, 1),
                "sharpness_p99": item["sharpness_p99"],
                "dhash_hex": dh,
                "caption": vis.get("display_caption") or lid,
            }
        )
    return dropped


def render_contact_sheet_html(
    manifest: Dict[str, Any],
    dropped_items: List[Dict[str, Any]],
    out_path: Path,
) -> Path:
    """Write a self-contained, interactive dark-gallery HTML contact sheet preview."""
    stats = manifest.get("stats") or {}
    slides = manifest.get("slides") or []
    photos = manifest.get("photos") or []
    channels = manifest.get("channels") or []

    client_slides = []
    for s in slides:
        rel_path = f"album/{s['rel_path']}"
        client_slides.append(
            {
                "id": s["id"],
                "kind": s["kind"],
                "in_default_frame": bool(s.get("in_default_frame")),
                "src": rel_path,
                "width": s.get("width", 0),
                "height": s.get("height", 0),
                "date_label": s.get("date_label") or "",
                "frame_score": s.get("frame_score", 0.0),
                "pair_affinity": s.get("pair_affinity"),
                "channels": s.get("channels") or [],
                "color_palette": s.get("color_palette") or "",
                "visual_theme": s.get("visual_theme") or "",
                "display_caption": s.get("display_caption") or "",
                "accent_rgb": s.get("accent_rgb") or [80, 96, 120],
            }
        )

    channel_options = [
        {"id": ch["id"], "name": ch["name"], "count": (stats.get("channel_counts") or {}).get(ch["id"], 0)}
        for ch in channels
        if (stats.get("channel_counts") or {}).get(ch["id"], 0) > 0
    ]

    slides_json = json.dumps(client_slides).replace("</", "<\\/")
    channels_json = json.dumps(channel_options).replace("</", "<\\/")

    dropped_cards = []
    for d in dropped_items:
        dropped_cards.append(
            f"""<article class="drop-card">
  <div class="drop-thumb-wrap">
    <img src="{html.escape(d['rel_src'])}" alt="{html.escape(d['caption'])}" loading="lazy">
    <span class="badge badge-drop">{html.escape(d['label'])}</span>
  </div>
  <div class="card-body">
    <div class="card-title">{html.escape(d['local_id'])}</div>
    <div class="card-meta">{html.escape(d['detail'])}</div>
    <div class="card-sub">{d['width']}×{d['height']} · {d['size_kb']} KB · sharpness {d['sharpness_p99']}</div>
  </div>
</article>"""
        )

    slide_cards = []
    for idx, s in enumerate(client_slides):
        kind_badge = (
            f'<span class="badge badge-dip">1920×1200 Diptych · affinity {s["pair_affinity"]}</span>'
            if s["kind"] == "diptych"
            else (
                '<span class="badge badge-land">Landscape Frame</span>'
                if s["in_default_frame"]
                else '<span class="badge badge-port">Paired Portrait Source</span>'
            )
        )
        chs = " · ".join(html.escape(c) for c in s["channels"][:3])
        filter_group = "default" if s["in_default_frame"] else "source"
        slide_cards.append(
            f"""<article class="slide-card" data-group="{filter_group}" data-kind="{html.escape(s['kind'])}" data-index="{idx}">
  <div class="thumb-wrap">
    <img src="{html.escape(s['src'])}" alt="{html.escape(s['display_caption'])}" loading="lazy">
    {kind_badge}
  </div>
  <div class="card-body">
    <div class="card-title">{html.escape(s['display_caption'])}</div>
    <div class="card-meta">{html.escape(s['date_label'])} · score {s['frame_score']} · {s['width']}×{s['height']}</div>
    <div class="card-sub">{html.escape(s['color_palette'])} · {chs}</div>
  </div>
</article>"""
        )

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EchoFrame Demo — Curated 16:10 Ambient Album &amp; Contact Sheet</title>
<style>
  :root {{
    --bg: #0b0e13;
    --panel: #121722;
    --panel-border: rgba(255, 255, 255, 0.09);
    --text: #eef1f7;
    --muted: #98a3b8;
    --gold: #e6bd72;
    --cool: #7ab8f5;
    --drop: #ef7c7c;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: radial-gradient(circle at 20% 0%, #172033 0%, var(--bg) 52%);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 1180px; margin: 0 auto; padding: 36px 24px 72px; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 18px; margin-bottom: 28px; }}
  .eyebrow {{ font-size: 12px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--gold); font-weight: 600; }}
  h1 {{ margin: 6px 0 8px; font-family: Georgia, "Times New Roman", serif; font-weight: 500; font-size: clamp(28px, 4vw, 40px); letter-spacing: -0.01em; }}
  .subtitle {{ margin: 0; color: var(--muted); max-width: 680px; font-size: 15px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 14px; margin-bottom: 30px; }}
  .kpi {{ background: var(--panel); border: 1px solid var(--panel-border); border-radius: 14px; padding: 16px 18px; }}
  .kpi-num {{ font-size: 28px; font-weight: 600; letter-spacing: -0.02em; }}
  .kpi-label {{ font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.08em; margin-top: 2px; }}
  .stage-panel {{ background: var(--panel); border: 1px solid var(--panel-border); border-radius: 18px; padding: 20px; margin-bottom: 36px; }}
  .stage-bar {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 14px; }}
  .pills {{ display: flex; flex-wrap: wrap; gap: 8px; }}
  button.pill, button.ctrl {{
    background: rgba(255, 255, 255, 0.05);
    color: var(--text);
    border: 1px solid var(--panel-border);
    border-radius: 999px;
    padding: 7px 14px;
    font-size: 13px;
    cursor: pointer;
    transition: background 140ms ease, border-color 140ms ease;
  }}
  button.pill:hover, button.ctrl:hover {{ background: rgba(255, 255, 255, 0.11); }}
  button.pill.active {{ background: rgba(230, 189, 114, 0.18); border-color: var(--gold); color: #fff6e2; }}
  .frame-shell {{
    position: relative;
    width: 100%;
    aspect-ratio: 16 / 10;
    border-radius: 14px;
    overflow: hidden;
    background: #0b0e13;
    border: 1px solid rgba(255, 255, 255, 0.12);
    display: grid;
    place-items: center;
  }}
  .frame-shell img {{
    width: 100%;
    height: 100%;
    object-fit: contain;
    display: block;
    transition: opacity 220ms ease;
  }}
  .frame-overlay {{
    position: absolute;
    left: 18px;
    right: 18px;
    bottom: 16px;
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    gap: 12px;
    pointer-events: none;
  }}
  .caption-chip {{
    background: rgba(11, 14, 19, 0.72);
    backdrop-filter: blur(8px);
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 12px;
    padding: 10px 14px;
  }}
  .caption-chip strong {{ display: block; font-size: 16px; font-weight: 500; }}
  .caption-chip span {{ font-size: 12px; color: var(--muted); }}
  h2 {{ font-family: Georgia, "Times New Roman", serif; font-weight: 500; font-size: 24px; margin: 32px 0 14px; }}
  .section-head {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 14px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 16px; }}
  .slide-card, .drop-card {{
    background: var(--panel);
    border: 1px solid var(--panel-border);
    border-radius: 14px;
    overflow: hidden;
    transition: transform 150ms ease, border-color 150ms ease;
  }}
  .slide-card {{ cursor: pointer; }}
  .slide-card:hover {{ transform: translateY(-2px); border-color: rgba(230, 189, 114, 0.45); }}
  .thumb-wrap, .drop-thumb-wrap {{ position: relative; aspect-ratio: 16 / 10; background: #090c10; overflow: hidden; }}
  .thumb-wrap img, .drop-thumb-wrap img {{ width: 100%; height: 100%; object-fit: cover; display: block; }}
  .drop-thumb-wrap img {{ opacity: 0.72; filter: saturate(0.75); }}
  .badge {{
    position: absolute;
    top: 10px;
    left: 10px;
    font-size: 11px;
    font-weight: 600;
    padding: 4px 9px;
    border-radius: 999px;
    backdrop-filter: blur(6px);
  }}
  .badge-dip {{ background: rgba(230, 189, 114, 0.9); color: #17130a; }}
  .badge-land {{ background: rgba(122, 184, 245, 0.88); color: #08131f; }}
  .badge-port {{ background: rgba(18, 23, 34, 0.82); color: #d5dce8; border: 1px solid rgba(255, 255, 255, 0.18); }}
  .badge-drop {{ background: rgba(239, 124, 124, 0.92); color: #240808; }}
  .card-body {{ padding: 13px 14px 15px; }}
  .card-title {{ font-weight: 600; font-size: 14px; margin-bottom: 4px; }}
  .card-meta {{ font-size: 12px; color: #c7d0e0; }}
  .card-sub {{ font-size: 12px; color: var(--muted); margin-top: 4px; }}
  .hidden {{ display: none !important; }}
  .lightbox {{
    position: fixed;
    inset: 0;
    background: rgba(5, 7, 11, 0.92);
    display: none;
    place-items: center;
    padding: 24px;
    z-index: 40;
  }}
  .lightbox.open {{ display: grid; }}
  .lightbox img {{ max-width: 94vw; max-height: 82vh; border-radius: 10px; border: 1px solid rgba(255, 255, 255, 0.16); }}
  .lightbox-cap {{ margin-top: 12px; text-align: center; color: #dbe2ef; font-size: 14px; }}
  footer {{ margin-top: 48px; padding-top: 20px; border-top: 1px solid var(--panel-border); color: var(--muted); font-size: 13px; }}
  code {{ background: rgba(255, 255, 255, 0.07); padding: 2px 6px; border-radius: 6px; color: #f1dfba; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <div class="eyebrow">EchoFrame Zero-Hardware Local Demo</div>
      <h1>Ambient 16:10 Contact Sheet</h1>
      <p class="subtitle">Synthesized {manifest.get('source_catalog_count', 0)} raw camera-roll frames locally and ran the real EchoFrame technical quality gates, safety filter, 64-bit dHash burst deduplication, and 1920×1200 museum-matte portrait diptych pairing—with zero Apple Photos or API keys.</p>
    </div>
  </header>

  <section class="kpis">
    <div class="kpi"><div class="kpi-num">{manifest.get('source_catalog_count', 0)}</div><div class="kpi-label">Raw Library Photos</div></div>
    <div class="kpi"><div class="kpi-num">{stats.get('curated_photos', len(photos))}</div><div class="kpi-label">Curated Winners</div></div>
    <div class="kpi"><div class="kpi-num">{stats.get('default_frame_slides', 0)}</div><div class="kpi-label">16:10 Frame Slides ({stats.get('diptych_slides', 0)} Diptychs)</div></div>
    <div class="kpi"><div class="kpi-num">{len(dropped_items)}</div><div class="kpi-label">Filtered by Gates</div></div>
  </section>

  <section class="stage-panel">
    <div class="stage-bar">
      <div class="pills" id="channelPills"></div>
      <div class="pills">
        <button class="ctrl" id="prevBtn" type="button">Prev</button>
        <button class="ctrl" id="playBtn" type="button">Pause</button>
        <button class="ctrl" id="nextBtn" type="button">Next</button>
      </div>
    </div>
    <div class="frame-shell" id="frameShell">
      <img id="stageImg" alt="EchoFrame live preview">
      <div class="frame-overlay">
        <div class="caption-chip">
          <strong id="stageCaption"></strong>
          <span id="stageMeta"></span>
        </div>
        <div class="caption-chip"><span id="stageCounter"></span></div>
      </div>
    </div>
  </section>

  <section>
    <div class="section-head">
      <h2 style="margin:0">Curated Slides</h2>
      <div class="pills" id="gridFilters">
        <button class="pill active" data-filter="default" type="button">16:10 Frame ({stats.get('default_frame_slides', 0)})</button>
        <button class="pill" data-filter="diptych" type="button">Portrait Diptychs ({stats.get('diptych_slides', 0)})</button>
        <button class="pill" data-filter="all" type="button">All Slides ({len(client_slides)})</button>
      </div>
    </div>
    <div class="grid" id="slideGrid">
      {"".join(slide_cards)}
    </div>
  </section>

  <section>
    <h2>Filtered Out by Quality &amp; Safety Gates</h2>
    <div class="grid">
      {"".join(dropped_cards)}
    </div>
  </section>

  <footer>
    Next step on your real photos: <code>echoframe curate --source-dir ~/Pictures/iPhone-Export</code> · Verify Echo Show DNS sinkholing: <code>echoframe ad-check</code><br>
    Based on EchoFrame by lifan-builds (https://github.com/lifan-builds/echoframe)
  </footer>
</div>

<div class="lightbox" id="lightbox">
  <div>
    <img id="lightboxImg" alt="">
    <div class="lightbox-cap" id="lightboxCap"></div>
  </div>
</div>

<script>
const SLIDES = {slides_json};
const CHANNELS = {channels_json};
let activeChannel = "smart_frame";
let playlist = [];
let cursor = 0;
let playing = true;
let timer = null;

function filterPlaylist(channelId) {{
  if (channelId === "smart_frame") return SLIDES.filter(s => s.in_default_frame);
  return SLIDES.filter(s => (s.channels || []).includes(channelId));
}}

function renderStage() {{
  if (!playlist.length) return;
  const s = playlist[cursor % playlist.length];
  const img = document.getElementById("stageImg");
  const shell = document.getElementById("frameShell");
  const rgb = s.accent_rgb || [80, 96, 120];
  shell.style.background = `radial-gradient(circle at 50% 50%, rgba(${{rgb[0]}}, ${{rgb[1]}}, ${{rgb[2]}}, 0.28), #0b0e13 76%)`;
  img.src = s.src;
  img.alt = s.display_caption;
  document.getElementById("stageCaption").textContent = s.display_caption;
  const kindText = s.kind === "diptych" ? `1920×1200 Portrait Diptych (affinity ${{s.pair_affinity}})` : `${{s.width}}×${{s.height}} Landscape`;
  document.getElementById("stageMeta").textContent = `${{s.date_label}} · ${{kindText}} · score ${{s.frame_score}}`;
  document.getElementById("stageCounter").textContent = `${{(cursor % playlist.length) + 1}} / ${{playlist.length}}`;
}}

function setChannel(channelId) {{
  activeChannel = channelId;
  playlist = filterPlaylist(channelId);
  cursor = 0;
  document.querySelectorAll("#channelPills .pill").forEach(btn => {{
    btn.classList.toggle("active", btn.dataset.ch === channelId);
  }});
  renderStage();
}}

function step(delta) {{
  if (!playlist.length) return;
  cursor = (cursor + delta + playlist.length) % playlist.length;
  renderStage();
}}

function resetTimer() {{
  if (timer) clearInterval(timer);
  if (playing) timer = setInterval(() => step(1), 5000);
}}

const pillRoot = document.getElementById("channelPills");
CHANNELS.forEach(ch => {{
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "pill";
  btn.dataset.ch = ch.id;
  btn.textContent = `${{ch.name}} (${{ch.count}})`;
  btn.addEventListener("click", () => {{ setChannel(ch.id); resetTimer(); }});
  pillRoot.appendChild(btn);
}});

document.getElementById("prevBtn").addEventListener("click", () => {{ step(-1); resetTimer(); }});
document.getElementById("nextBtn").addEventListener("click", () => {{ step(1); resetTimer(); }});
document.getElementById("playBtn").addEventListener("click", e => {{
  playing = !playing;
  e.target.textContent = playing ? "Pause" : "Play";
  resetTimer();
}});
document.addEventListener("keydown", e => {{
  if (e.key === "Escape") document.getElementById("lightbox").classList.remove("open");
  else if (e.key === "ArrowRight") {{ step(1); resetTimer(); }}
  else if (e.key === "ArrowLeft") {{ step(-1); resetTimer(); }}
}});

function applyGridFilter(mode) {{
  document.querySelectorAll("#gridFilters .pill").forEach(b => b.classList.toggle("active", b.dataset.filter === mode));
  document.querySelectorAll("#slideGrid .slide-card").forEach(card => {{
    const show = mode === "all" || (mode === "default" && card.dataset.group === "default") || (mode === "diptych" && card.dataset.kind === "diptych");
    card.classList.toggle("hidden", !show);
  }});
}}
document.querySelectorAll("#gridFilters .pill").forEach(btn => {{
  btn.addEventListener("click", () => applyGridFilter(btn.dataset.filter));
}});

document.querySelectorAll("#slideGrid .slide-card").forEach(card => {{
  card.addEventListener("click", () => {{
    const s = SLIDES[Number(card.dataset.index)];
    document.getElementById("lightboxImg").src = s.src;
    document.getElementById("lightboxCap").textContent = `${{s.display_caption}} — ${{s.date_label}} (${{s.width}}×${{s.height}})`;
    document.getElementById("lightbox").classList.add("open");
  }});
}});
document.getElementById("lightbox").addEventListener("click", e => {{
  e.currentTarget.classList.remove("open");
}});

setChannel(CHANNELS.length ? CHANNELS[0].id : "smart_frame");
applyGridFilter("default");
resetTimer();
</script>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(page, encoding="utf-8")
    return out_path


def run_demo(
    out_dir: Optional[Path] = None,
    *,
    open_browser: bool = False,
    quiet: bool = False,
) -> Dict[str, Any]:
    """Synthesize a mini photo library, run the real curation/pairing pipeline, and build contact_sheet.html."""
    target_root = Path(out_dir).expanduser().resolve() if out_dir is not None else Path(tempfile.mkdtemp(prefix="echoframe-demo-")).resolve()
    target_root.mkdir(parents=True, exist_ok=True)

    source_dir = target_root / "source"
    album_dir = target_root / "album"
    cache_path = target_root / "ambient_vision_cache.json"
    results_path = target_root / "demo_vision_results.json"
    thumbs_dir = target_root / "folder_thumbs"

    specs = synthesize_demo_library(source_dir)
    specs_by_id = {s["filename"]: s for s in specs}

    # Pre-scan to get exact dHash values for the real RESULTS_FORMAT_V1 import bundle
    scanned_items = scan_photo_folder(source_dir, thumbs_dir)
    gpu_results: Dict[str, Any] = {}
    for idx, item in enumerate(scanned_items):
        lid = item["local_id"]
        spec = specs_by_id[lid]
        gpu_results[lid] = {
            "dhash_hex": item["dhash_hex"],
            "vision": spec["vision"],
            "embedding": _theme_embedding(spec["group"], idx),
        }

    results_path.write_text(
        json.dumps(
            {
                "format": RESULTS_FORMAT_V1,
                "schema_version": 1,
                "vision_model": DEMO_VISION_MODEL,
                "embedding_model": DEMO_EMBED_MODEL,
                "embedding_dimensions": DEMO_EMBED_DIM,
                "results": gpu_results,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    pipeline_args = Namespace(
        source_dir=source_dir,
        catalog=target_root / "catalog.json",
        usb_originals=target_root / "usb_originals",
        usb_daemon_dir=target_root / "usb_daemon",
        out_dir=album_dir,
        cache=cache_path,
        backend="colab",
        gateway=None,
        vision_base_url=None,
        embed_base_url=None,
        model=DEMO_VISION_MODEL,
        embed_model=DEMO_EMBED_MODEL,
        api_key="",
        export_batch=None,
        import_results=results_path,
        workers=1,
        target_count=None,
        limit=None,
        upgrade_originals=False,
    )

    if quiet:
        with redirect_stdout(io.StringIO()):
            stats = run_pipeline(pipeline_args)
    else:
        stats = run_pipeline(pipeline_args)

    manifest_path = album_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    kept_ids = {p["local_id"] for p in manifest.get("photos") or []}
    kept_dhashes = [it["dhash_hex"] for it in scanned_items if it["local_id"] in kept_ids]
    dropped_items = _classify_dropped_items(scanned_items, specs_by_id, kept_ids, kept_dhashes)

    contact_sheet_path = render_contact_sheet_html(manifest, dropped_items, target_root / "contact_sheet.html")
    if open_browser:
        webbrowser.open(contact_sheet_path.as_uri())

    return {
        "ok": True,
        "out_dir": str(target_root),
        "source_dir": str(source_dir),
        "album_dir": str(album_dir),
        "manifest_path": str(manifest_path),
        "contact_sheet": str(contact_sheet_path),
        "contact_sheet_url": contact_sheet_path.as_uri(),
        "raw_photos": len(scanned_items),
        "curated_photos": stats["curated_photos"],
        "diptych_slides": stats["diptych_slides"],
        "default_frame_slides": stats["default_frame_slides"],
        "total_searchable_slides": stats["total_searchable_slides"],
        "indexed_slides": stats["indexed_slides"],
        "dropped_photos": len(dropped_items),
        "dropped": dropped_items,
    }


def main(argv: Optional[List[str]] = None, prog: Optional[str] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=prog or "echoframe demo",
        description="Synthesize a mini photo library locally, run the real curation + 1920x1200 diptych pipeline, and write an interactive HTML contact sheet (zero hardware, zero API keys).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Output folder for demo assets & contact_sheet.html (default: creates a new temporary directory)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open contact_sheet.html in your default web browser when done",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the structured JSON demo summary",
    )
    args = parser.parse_args(argv)

    summary = run_demo(args.out_dir, open_browser=args.open, quiet=args.json)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print()
        print("EchoFrame Demo Ready (zero hardware, zero API keys)")
        print(f"  Output folder  : {summary['out_dir']}")
        print(f"  Contact sheet  : {summary['contact_sheet']}")
        print(f"  Preview URL    : {summary['contact_sheet_url']}")
        print(
            f"  Pipeline       : {summary['raw_photos']} raw photos -> "
            f"{summary['curated_photos']} curated winners -> "
            f"{summary['default_frame_slides']} 16:10 frame slides "
            f"({summary['diptych_slides']} 1920x1200 diptychs)"
        )
        print(f"  Filtered out   : {summary['dropped_photos']} shots")
        for d in summary["dropped"]:
            print(f"    - {d['local_id']}: {d['label']} ({d['detail']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

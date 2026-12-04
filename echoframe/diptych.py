# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Portrait diptych pairing, focal-point framing, and 16:10 gallery-matte rendering."""

from __future__ import annotations

from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

DEFAULT_DIPTYCH_SIZE = (1920, 1200)
PORTRAIT_MAX_ASPECT = 0.96


def parse_iso_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    txt = value.strip()
    if not txt:
        return None
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def hamming_hex(a: str, b: str) -> int:
    try:
        return (int(a, 16) ^ int(b, 16)).bit_count()
    except ValueError:
        return 64


def subject_crop_resize(im: Image.Image, target_w: int, target_h: int, focal_xy: List[float]) -> Image.Image:
    """Scale and crop `im` to `(target_w, target_h)` centered around `focal_xy` without clipping faces."""
    src_w, src_h = im.size
    target_ar = target_w / float(target_h)
    src_ar = src_w / float(src_h)

    fx = min(max(float(focal_xy[0]), 0.05), 0.95)
    fy = min(max(float(focal_xy[1]), 0.05), 0.95)

    if src_ar > target_ar:
        crop_h = src_h
        crop_w = max(1, int(round(src_h * target_ar)))
        center_x = fx * src_w
        left = int(round(center_x - crop_w / 2.0))
        left = min(max(0, left), src_w - crop_w)
        box = (left, 0, left + crop_w, crop_h)
    else:
        crop_w = src_w
        crop_h = max(1, int(round(src_w / target_ar)))
        head_safe_fy = max(0.08, fy - 0.04)
        center_y = head_safe_fy * src_h
        top = int(round(center_y - crop_h / 2.0))
        top = min(max(0, top), src_h - crop_h)
        box = (0, top, crop_w, top + crop_h)

    cropped = im.crop(box)
    return cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)


def compose_gallery_matte(
    canvas_size: Tuple[int, int],
    accent_rgb: Any,
    tiles_with_pos: List[Tuple[Image.Image, int, int]],
    *,
    blend: float = 0.14,
    rx_scale: float = 0.58,
    ry_scale: float = 0.62,
) -> Image.Image:
    """Composite one or more RGB photo tiles onto a #0b0e13 radial gallery matte with shadow and 1px hairline."""
    cw, ch = canvas_size
    base_matte = np.array([11.0, 14.0, 19.0], dtype=np.float32)  # #0b0e13
    rgb_vec = np.asarray(accent_rgb, dtype=np.float32)[:3]

    yy, xx = np.mgrid[0:ch, 0:cw].astype(np.float32)
    nx = (xx - cw * 0.5) / (cw * rx_scale)
    ny = (yy - ch * 0.5) / (ch * ry_scale)
    falloff = np.clip(1.0 - (nx * nx + ny * ny), 0.0, 1.0) ** 1.6
    bg_arr = base_matte[None, None, :] + falloff[:, :, None] * (rgb_vec[None, None, :] - base_matte[None, None, :]) * blend
    canvas = Image.fromarray(np.clip(bg_arr, 0, 255).astype(np.uint8), mode="RGB")

    shadow = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    for tile, x_left, y_top in tiles_with_pos:
        block = Image.new("RGBA", tile.size, (0, 0, 0, 118))
        shadow.paste(block, (x_left, y_top + 8))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=16))

    canvas_rgba = Image.alpha_composite(canvas.convert("RGBA"), shadow)
    overlay = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    hairline = (255, 255, 255, 32)
    for tile, x_left, y_top in tiles_with_pos:
        canvas_rgba.paste(tile.convert("RGBA"), (x_left, y_top))
        tw, th = tile.size
        draw.rectangle([x_left, y_top, x_left + tw - 1, y_top + th - 1], outline=hairline, width=1)

    return Image.alpha_composite(canvas_rgba, overlay).convert("RGB")


def render_diptych_jpeg(
    left_path: Path,
    right_path: Path,
    left_focal: List[float],
    right_focal: List[float],
    left_rgb: List[int],
    right_rgb: List[int],
    out_path: Path,
    canvas_size: Tuple[int, int] = DEFAULT_DIPTYCH_SIZE,
) -> Tuple[int, int]:
    """Render a crisp 1920x1200 (16:10) side-by-side portrait diptych on a #0b0e13 gallery matte."""
    cw, ch = canvas_size
    avg_accent = (np.array(left_rgb, dtype=np.float32) + np.array(right_rgb, dtype=np.float32)) * 0.5

    with Image.open(left_path) as im_l_raw, Image.open(right_path) as im_r_raw:
        im_l = ImageOps.exif_transpose(im_l_raw).convert("RGB")
        im_r = ImageOps.exif_transpose(im_r_raw).convert("RGB")

        ar_l = im_l.width / float(im_l.height)
        ar_r = im_r.width / float(im_r.height)
        mean_ar = (ar_l + ar_r) * 0.5

        margin_y = int(round(ch * (96.0 / 960.0)))
        gutter = int(round(cw * (28.0 / 1600.0)))
        side_margin = int(round(cw * (152.0 / 1600.0)))
        card_h = ch - margin_y
        max_card_w = (cw - side_margin - gutter) // 2

        ideal_w = int(round(card_h * min(max(mean_ar, 0.64), 0.822)))
        card_w = min(max_card_w, ideal_w)

        tile_l = subject_crop_resize(im_l, card_w, card_h, left_focal)
        tile_r = subject_crop_resize(im_r, card_w, card_h, right_focal)

    total_w = card_w * 2 + gutter
    x_left = (cw - total_w) // 2
    x_right = x_left + card_w + gutter
    y_top = (ch - card_h) // 2

    final_rgb = compose_gallery_matte(
        canvas_size,
        avg_accent,
        [(tile_l, x_left, y_top), (tile_r, x_right, y_top)],
        blend=0.14,
        rx_scale=0.58,
        ry_scale=0.62,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    final_rgb.save(out_path, format="JPEG", quality=92, subsampling=0, optimize=True)
    return final_rgb.size


def pair_portrait_diptychs(single_records: List[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], Dict[str, Any], float]]:
    """Pair harmonious portrait winners into museum-grade side-by-side diptychs."""
    portraits = [r for r in single_records if r["aspect_ratio"] < PORTRAIT_MAX_ASPECT]
    if len(portraits) < 2:
        return []

    compatible_palettes = {
        ("warm_gold", "soft_neutral"),
        ("soft_neutral", "warm_gold"),
        ("alpine_cool", "soft_neutral"),
        ("soft_neutral", "alpine_cool"),
        ("lush_green", "alpine_cool"),
        ("alpine_cool", "lush_green"),
        ("lush_green", "soft_neutral"),
        ("soft_neutral", "lush_green"),
        ("warm_gold", "vibrant"),
        ("vibrant", "warm_gold"),
    }

    dates = [parse_iso_dt(r.get("creation_date")) for r in portraits]
    years = []
    for r, dt in zip(portraits, dates):
        year = str(r.get("year") or (dt.year if dt else ""))
        years.append(int(year) if len(year) == 4 and year.isdigit() else None)
    subjects = [bool(r.get("is_subject")) for r in portraits]
    channels = [set(r["channels"]) - {"featured"} for r in portraits]
    colors = np.array([r["accent_rgb"] for r in portraits], dtype=np.float32)

    temporal, thematic, completion = {}, {}, {}
    for i, a in enumerate(portraits):
        for j in range(i + 1, len(portraits)):
            b = portraits[j]
            ar_diff = abs(a["aspect_ratio"] - b["aspect_ratio"])
            if ar_diff > 0.28:
                continue
            dh_a, dh_b = a.get("dhash_hex"), b.get("dhash_hex")
            dh_dist = hamming_hex(dh_a, dh_b) if dh_a and dh_b else 64
            if dh_dist < 11:
                continue

            same_subject = subjects[i] == subjects[j]
            same_theme = a["visual_theme"] == b["visual_theme"]
            shared_ch = channels[i] & channels[j]
            palettes = a["color_palette"], b["color_palette"]
            pal_score = 2.0 if palettes[0] == palettes[1] else (1.1 if palettes in compatible_palettes else -1.2)
            rgb_bonus = max(0.0, 1.5 - float(np.linalg.norm(colors[i] - colors[j])) / 85.0)
            qual_bonus = (a["frame_score"] + b["frame_score"]) * 0.18
            if a["resolution_tier"] == b["resolution_tier"]:
                qual_bonus += 0.5
            visual = 3.2 * same_theme + 1.8 * bool(shared_ch) + pal_score + rgb_bonus + qual_bonus

            yr_a, yr_b = years[i], years[j]
            if yr_a is not None and yr_b is not None:
                yr_pen = min(2.2, abs(yr_a - yr_b) * 0.35)
            else:
                yr_pen = 0.8 if yr_a != yr_b else 0.0
            score = visual - yr_pen
            completion[i, j] = score if same_subject else score - 1.5
            if same_subject and ar_diff <= 0.24 and (shared_ch or same_theme) and pal_score >= 0 and score >= 4.2:
                thematic[i, j] = score

            dt_a, dt_b = dates[i], dates[j]
            if not (dt_a and dt_b and same_subject and ar_diff <= 0.22):
                continue
            sec_apart = abs((dt_a - dt_b).total_seconds())
            if sec_apart > 180 * 86400 or (sec_apart < 1200 and dh_dist < 14):
                continue
            if sec_apart < 180 and a["display_caption"].lower() == b["display_caption"].lower():
                continue
            affinity = visual
            if sec_apart <= 18 * 3600:
                affinity += 4.2
            elif sec_apart <= 96 * 3600:
                affinity += 2.6
            elif (dt_a.year, dt_a.month) == (dt_b.year, dt_b.month):
                affinity += 1.1
            if affinity >= 5.2:
                temporal[i, j] = affinity

    used: Set[int] = set()
    matches = []
    for tier in (temporal, thematic, completion):
        for (i, j), score in sorted(tier.items(), key=lambda edge: -edge[1]):
            if i not in used and j not in used:
                matches.append((i, j, score))
                used.update((i, j))

    def augment(i: int, j: int) -> bool:
        for k in reversed(range(len(matches))):
            u, v, _ = matches[k]
            for x, y in ((u, v), (v, u)):
                ix = (min(i, x), max(i, x))
                jy = (min(j, y), max(j, y))
                if ix in completion and jy in completion:
                    matches[k] = (*ix, completion[ix])
                    matches.append((*jy, completion[jy]))
                    return True
        return False

    remaining = [i for i in range(len(portraits)) if i not in used]
    while len(remaining) >= 2:
        for i, j in combinations(remaining, 2):
            if augment(i, j):
                remaining.remove(i)
                remaining.remove(j)
                break
        else:
            break

    pairs = []
    for i, j, score in matches:
        left, right = portraits[i], portraits[j]
        if (left.get("creation_date") or "") > (right.get("creation_date") or ""):
            left, right = right, left
        pairs.append((left, right, round(score, 3)))
    return pairs


def diptych_resolution_tier(left: Dict[str, Any], right: Dict[str, Any]) -> str:
    tiers = {left.get("resolution_tier"), right.get("resolution_tier")}
    if tiers == {"full_2048"}:
        return "full_2048"
    if "full_2048" in tiers:
        return "mixed_2048"
    return "sub_hd" if "sub_hd" in tiers else "thumb_640"


def build_diptych_slide_record(
    did: str,
    dfname: str,
    left: Dict[str, Any],
    right: Dict[str, Any],
    pair_affinity: float,
    dw: int,
    dh: int,
) -> Dict[str, Any]:
    merged_channels = list(dict.fromkeys(left["channels"] + right["channels"]))
    avg_fscore = round((left["frame_score"] + right["frame_score"]) / 2.0, 2)
    if avg_fscore >= 8.5 and "featured" not in merged_channels:
        merged_channels.insert(0, "featured")
    elif avg_fscore < 8.5:
        merged_channels = [c for c in merged_channels if c != "featured"]
    merged_channels.append("diptychs")

    avg_rgb = [
        int(round((left["accent_rgb"][k] + right["accent_rgb"][k]) / 2.0))
        for k in range(3)
    ]

    dip_date = " · ".join(dict.fromkeys(label for label in (left.get("date_label"), right.get("date_label")) if label))

    primary = left if left["frame_score"] >= right["frame_score"] else right
    secondary = right if primary is left else left
    if left["visual_theme"] == right["visual_theme"] or (left["creation_date"] or "")[:10] == (right["creation_date"] or "")[:10]:
        dip_caption = primary["display_caption"]
    else:
        dip_caption = f"{left['display_caption']} · {right['display_caption']}"
        if len(dip_caption) > 64:
            dip_caption = primary["display_caption"]

    return {
        "id": did,
        "kind": "diptych",
        "in_default_frame": True,
        "member_ids": [left["id"], right["id"]],
        "src": f"/diptychs/{dfname}",
        "rel_path": f"diptychs/{dfname}",
        "width": dw,
        "height": dh,
        "aspect_ratio": round(dw / float(dh), 4),
        "orientation": "landscape",
        "resolution_tier": diptych_resolution_tier(left, right),
        "creation_date": primary["creation_date"],
        "year": primary.get("year", ""),
        "month_day": primary.get("month_day", ""),
        "date_label": dip_date,
        "age_badge": primary.get("age_badge") or secondary.get("age_badge") or "",
        "is_subject": bool(left.get("is_subject") or right.get("is_subject")),
        "is_favorite": bool(left.get("is_favorite") or right.get("is_favorite")),
        "frame_score": avg_fscore,
        "pair_affinity": pair_affinity,
        "channels": merged_channels,
        "color_palette": primary["color_palette"],
        "visual_theme": primary["visual_theme"],
        "display_caption": dip_caption,
        "search_detail": f"{left['display_caption']}; {left.get('search_detail') or ''} | {right['display_caption']}; {right.get('search_detail') or ''}",
        "tags": list(dict.fromkeys((left.get("tags") or []) + (right.get("tags") or [])))[:14],
        "accent_rgb": avg_rgb,
    }


def rerender_manifest_diptychs(
    album_dir: Path,
    photo_by_id: Dict[str, Dict[str, Any]],
    slides: List[Dict[str, Any]],
    *,
    only_changed_ids: Optional[Set[str]] = None,
    force_rebuild: bool = False,
) -> int:
    """Re-render missing or upgraded `1920x1200` diptych JPEGs in place."""
    rebuilt = 0
    for slide in slides:
        if slide.get("kind") != "diptych":
            continue
        members = slide.get("member_ids") or []
        if len(members) < 2 or members[0] not in photo_by_id or members[1] not in photo_by_id:
            continue
        left_id, right_id = members[0], members[1]
        rel = slide.get("rel_path") or slide["src"].lstrip("/")
        dip_dst = album_dir / rel
        if only_changed_ids is not None:
            if left_id not in only_changed_ids and right_id not in only_changed_ids:
                continue
        elif not force_rebuild and dip_dst.is_file():
            continue
        lp, rp = photo_by_id[left_id], photo_by_id[right_id]
        w, h = render_diptych_jpeg(
            album_dir / lp["rel_path"],
            album_dir / rp["rel_path"],
            lp["focal_xy"],
            rp["focal_xy"],
            lp["accent_rgb"],
            rp["accent_rgb"],
            dip_dst,
        )
        slide["width"], slide["height"] = w, h
        slide["aspect_ratio"] = round(w / h, 4)
        slide["resolution_tier"] = diptych_resolution_tier(lp, rp)
        rebuilt += 1
    return rebuilt

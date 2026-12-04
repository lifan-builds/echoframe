#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Zero-hardware, zero-API-key EchoFrame demo pipeline and interactive contact sheet."""

from __future__ import annotations

import argparse
from argparse import Namespace
from contextlib import redirect_stdout
import html
from importlib.resources import files as resource_files
import io
import json
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional
import webbrowser

from echoframe.demo_scenes import (
    DEMO_EMBED_DIM,
    DEMO_EMBED_MODEL,
    DEMO_VISION_MODEL,
    _theme_embedding,
    synthesize_demo_library,
)
from echoframe.extract_iphone_album import (
    RESULTS_FORMAT_V1,
    run_pipeline,
    scan_photo_folder,
)

__all__ = [
    "DEMO_EMBED_DIM",
    "DEMO_EMBED_MODEL",
    "DEMO_VISION_MODEL",
    "main",
    "render_contact_sheet_html",
    "run_demo",
    "synthesize_demo_library",
]


def _format_dropped_items(rejections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{**item, "rel_src": f"source/{item['local_id']}"} for item in rejections]


def _channel_stage_count(client_slides: List[Dict[str, Any]], channel_id: str) -> int:
    if channel_id == "smart_frame":
        return sum(1 for s in client_slides if s["in_default_frame"])
    matches = [s for s in client_slides if channel_id in s["channels"]]
    frame_ready = [s for s in matches if s["in_default_frame"]]
    return len(frame_ready) if frame_ready else len(matches)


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
        w, h = s.get("width", 0), s.get("height", 0)
        client_slides.append(
            {
                "id": s["id"],
                "kind": s["kind"],
                "in_default_frame": bool(s.get("in_default_frame")),
                "src": f"album/{s['rel_path']}",
                "width": w,
                "height": h,
                "orientation": s.get("orientation") or ("portrait" if w < h else ("landscape" if w > h else "square")),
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
        {"id": ch["id"], "name": ch["name"], "count": count}
        for ch in channels
        if (count := _channel_stage_count(client_slides, ch["id"])) > 0
    ]

    slides_json = json.dumps(client_slides).replace("</", "<\\/")
    channels_json = json.dumps(channel_options).replace("</", "<\\/")

    dropped_cards = [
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
        for d in dropped_items
    ]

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

    template = resource_files("echoframe").joinpath("templates", "contact_sheet.html").read_text(encoding="utf-8")
    replacements = {
        "{{SOURCE_CATALOG_COUNT}}": str(manifest.get("source_catalog_count", 0)),
        "{{CURATED_PHOTOS_COUNT}}": str(stats.get("curated_photos", len(photos))),
        "{{DEFAULT_FRAME_SLIDES}}": str(stats.get("default_frame_slides", 0)),
        "{{DIPTYCH_SLIDES}}": str(stats.get("diptych_slides", 0)),
        "{{DROPPED_COUNT}}": str(len(dropped_items)),
        "{{ALL_SLIDES_COUNT}}": str(len(client_slides)),
        "{{SLIDE_CARDS}}": "".join(slide_cards),
        "{{DROPPED_CARDS}}": "".join(dropped_cards),
        "{{SLIDES_JSON}}": slides_json,
        "{{CHANNELS_JSON}}": channels_json,
    }
    page = template
    for token, value in replacements.items():
        page = page.replace(token, value)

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
    catalog_path = target_root / "catalog.json"
    results_path = target_root / "demo_vision_results.json"
    thumbs_dir = target_root / "folder_thumbs"

    specs = synthesize_demo_library(source_dir)
    specs_by_id = {s["filename"]: s for s in specs}

    # Scan once and ignore any extra user files sitting in an existing --out-dir/source/.
    scanned_items = [item for item in scan_photo_folder(source_dir, thumbs_dir) if item["local_id"] in specs_by_id]
    catalog_path.write_text(json.dumps({"items": scanned_items}, indent=2), encoding="utf-8")

    gpu_results = {
        item["local_id"]: {
            "dhash_hex": item["dhash_hex"],
            "vision": specs_by_id[item["local_id"]]["vision"],
            "embedding": _theme_embedding(specs_by_id[item["local_id"]]["group"], idx),
        }
        for idx, item in enumerate(scanned_items)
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
        source_dir=None,
        catalog=catalog_path,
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

    raw_rejections: List[Dict[str, Any]] = []
    if quiet:
        with redirect_stdout(io.StringIO()):
            stats = run_pipeline(pipeline_args, rejections_out=raw_rejections)
    else:
        stats = run_pipeline(pipeline_args, rejections_out=raw_rejections)

    manifest_path = album_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    dropped_items = _format_dropped_items(raw_rejections)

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
    parser.add_argument("--out-dir", type=Path, default=None, help="Output folder for demo assets & contact_sheet.html (default: creates a new temporary directory)")
    parser.add_argument("--open", action="store_true", help="Open contact_sheet.html in your default web browser when done")
    parser.add_argument("--json", action="store_true", help="Print the structured JSON demo summary")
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

# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
from argparse import Namespace
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import numpy as np
from PIL import Image, ImageFilter

from echoframe.extract_iphone_album import (
    LocalGateway, NoEmbeddingAccounts, compute_sharpness_p99, index_album_slides,
    normalize_vision_result, pair_portrait_diptychs, passes_technical_quality, probe_image_dimensions,
    render_diptych_jpeg, run_pipeline, scan_photo_folder, select_curated_winners,
    transcode_to_srgb_jpeg, upgrade_originals_in_place,
)


def make_item(lid, date, dhash, tags=()):
    return {"local_id": lid, "creation_date": date, "dhash_hex": dhash, "scene_tags": list(tags), "aesthetic_score": 7.0}


def vision(theme="snow_mountain", score=8.0, channels=("travel_outdoors",)):
    return {"ambient_safe": True, "frame_score": score, "channels": list(channels), "visual_theme": theme, "display_caption": "Quiet ridge at dawn"}


def portrait(lid, date, **fields):
    return {
        "id": lid, "local_id": lid, "creation_date": date, "year": (date or "")[:4],
        "aspect_ratio": 0.75, "dhash_hex": hashlib.sha256(lid.encode()).hexdigest()[:16],
        "display_caption": f"View from {lid}", "visual_theme": "mountain",
        "channels": ["travel_outdoors"], "color_palette": "alpine_cool",
        "accent_rgb": [70, 90, 140], "frame_score": 8.5, "is_subject": False,
        "resolution_tier": "full_2048", **fields,
    }


def paired_ids(records):
    return sorted(tuple(sorted((left["id"], right["id"]))) for left, right, _ in pair_portrait_diptychs(records))


class CurationTests(unittest.TestCase):
    def test_score_floors_for_archives_favorites_and_recent_photos(self):
        for date, flags, floor in [
            ("2017-12-31", {"is_favorite": True}, 7.3),
            ("2025-01-01", {"allow_soft_archive": True}, 7.3),
            ("2025-01-01", {"is_favorite": True}, 7.2),
            ("2020-01-01", {}, 7.5),
        ]:
            with self.subTest(date=date, flags=flags):
                item = dict(make_item("photo", date, ""), **flags)
                for score, expected in [(floor - 0.1, 0), (floor, 1)]:
                    winners = select_curated_winners([item], {"photo": vision(score=score)}, Path("/nonexistent"))
                    self.assertEqual(len(winners), expected)

    def test_near_duplicate_of_first_winner_after_eighty_other_winners(self):
        items = [make_item("000", "", "0" * 16)]
        for i in range(1, 82):
            items.append(make_item(f"{i:03}", "", hashlib.sha256(str(i).encode()).hexdigest()[:16]))
        items.append(make_item("082", "", "000000000000007f"))
        winners = select_curated_winners(items, {it["local_id"]: vision() for it in items}, Path("/nonexistent"))
        self.assertEqual([w["local_id"] for w in winners], [it["local_id"] for it in items[:-1]])

    def test_standout_event_allows_eight_per_slot_and_fourteen_per_day(self):
        items = [make_item(f"{hour}-{i}", f"2025-10-01T{hour}:00:00Z", "") for hour in (10, 14) for i in range(10)]
        winners = select_curated_winners(items, {it["local_id"]: vision(score=8.7) for it in items}, Path("/nonexistent"))
        self.assertEqual(len(winners), 14)
        self.assertEqual(sum(w["local_id"].startswith("10-") for w in winners), 8)

    def test_only_missing_platform_accounts_defer_embeddings(self):
        client = LocalGateway()
        for path, code, status, expected in [
            ("/embeddings", "no_api_key_accounts", 503, NoEmbeddingAccounts),
            ("/embeddings", "upstream_error", 503, RuntimeError),
            ("/embeddings", "no_api_key_accounts", 401, RuntimeError),
            ("/chat/completions", "no_api_key_accounts", 503, RuntimeError),
        ]:
            with self.subTest(path=path, code=code, status=status):
                body = io.BytesIO(json.dumps({"error": {"code": code}}).encode())
                error = HTTPError("http://localhost", status, "Unavailable", {}, body)
                with patch("urllib.request.urlopen", side_effect=error), self.assertRaises(expected) as raised:
                    client.post_json(path, {}, retries=1)
                self.assertIs(type(raised.exception), expected)

    def test_partial_index_resumes_and_preserves_valid_vectors(self):
        client = Mock()
        slides = [{"id": str(i), "display_caption": f"Image {i}"} for i in range(65)]
        first_batch = np.eye(64, dtype=np.float32)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            client.embed_texts.side_effect = NoEmbeddingAccounts()
            self.assertEqual(index_album_slides(client, out, slides), 0)
            index = out / "album_embeddings.npz"
            with np.load(index) as data:
                self.assertEqual(data["vectors"].shape, (0, 3072))
                self.assertEqual(data["ids"].tolist(), [])
            client.embed_texts.side_effect = [first_batch, NoEmbeddingAccounts()]
            self.assertEqual(index_album_slides(client, out, slides), 64)
            with np.load(index) as data:
                np.testing.assert_array_equal(data["vectors"], first_batch)
                self.assertEqual(data["ids"].tolist(), [s["id"] for s in slides[:64]])
            (out / "manifest.json").write_text(json.dumps({"slides": slides}))
            slides[0]["display_caption"] = "Revised title"
            client.embed_texts.reset_mock()
            client.embed_texts.side_effect = None
            client.embed_texts.return_value = np.stack([first_batch[1], first_batch[3]])
            self.assertEqual(index_album_slides(client, out, slides), 65)
            self.assertEqual(len(client.embed_texts.call_args.args[0]), 2)
            with np.load(index) as data:
                self.assertEqual(data["ids"].tolist(), [s["id"] for s in slides])
                np.testing.assert_array_equal(data["vectors"][1:64], first_batch[1:])
                np.testing.assert_array_equal(data["vectors"][[0, 64]], first_batch[[1, 3]])

    def test_pets_channel_derived_from_tags_and_theme(self):
        by_tag = normalize_vision_result(make_item("a", "2025-01-01T10:00:00Z", "0" * 16, ["dog", "backyard"]), vision())
        by_theme = normalize_vision_result(make_item("b", "2025-01-01T10:00:00Z", "0" * 16), vision(theme="dog_portrait"))
        plain = normalize_vision_result(make_item("c", "2025-01-01T10:00:00Z", "0" * 16, ["hotdog stand"]), vision())
        self.assertIn("pets", by_tag["channels"])
        self.assertIn("pets", by_theme["channels"])
        self.assertNotIn("pets", plain["channels"])

    def test_uncapped_selection_keeps_every_diverse_winner_above_quality_bar(self):
        items, vmap = [], {}
        for i in range(30):
            it = make_item(f"id{i}", f"2025-{(i % 12) + 1:02d}-{(i // 12) + 1:02d}T10:00:00Z", hashlib.sha256(str(i).encode()).hexdigest()[:16])
            items.append(it)
            vmap[it["local_id"]] = normalize_vision_result(it, vision(score=6.0 if i % 3 == 0 else 8.2))
        winners = select_curated_winners(items, vmap, Path("/nonexistent"))
        self.assertEqual(len(winners), 20)
        self.assertTrue(all(w["_vision"]["frame_score"] >= 7.2 for w in winners))
        self.assertEqual(len(select_curated_winners(items, vmap, Path("/nonexistent"), target_count=5)), 5)

    def test_scan_photo_folder_ingests_standalone_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            thumbs = Path(tmp) / "thumbs"
            src.mkdir()
            original = src / "IMG_0001.jpg"
            exif = Image.Exif()
            exif[274] = 6
            texture = np.random.default_rng(10).integers(0, 256, (225, 400), dtype=np.uint8)
            Image.fromarray(texture).resize((1600, 900), Image.Resampling.NEAREST).save(original, exif=exif)
            items = scan_photo_folder(src, thumbs)
            self.assertEqual(len(items), 1)
            item = items[0]
            self.assertEqual(item["local_id"], "IMG_0001.jpg")
            self.assertEqual(len(item["dhash_hex"]), 16)
            self.assertEqual((item["width"], item["height"]), (900, 1600))
            self.assertEqual((item["orig_width"], item["orig_height"]), (900, 1600))
            self.assertEqual(item["aspect_ratio"], 0.5625)
            self.assertEqual(item["orig_bytes"], original.stat().st_size)
            thumb = Path(item["thumb_path"])
            with Image.open(thumb) as preview:
                self.assertEqual(preview.size, (360, 640))
            self.assertAlmostEqual(item["sharpness_p99"], compute_sharpness_p99(thumb))

    @unittest.skipUnless(shutil.which("sips"), "requires macOS sips for HEIC conversion")
    def test_probe_reads_display_dimensions_of_rotated_heic(self):
        with tempfile.TemporaryDirectory() as tmp:
            jpg, heic = Path(tmp) / "camera.jpg", Path(tmp) / "camera.heic"
            exif = Image.Exif()
            exif[274] = 6
            Image.new("RGB", (800, 600)).save(jpg, exif=exif)
            subprocess.run(["sips", "-s", "format", "heic", str(jpg), "--out", str(heic)],
                           capture_output=True, check=True)
            self.assertEqual(probe_image_dimensions(heic), (600, 800))

    def test_transcode_keeps_small_original_at_native_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "original.jpg", Path(tmp) / "export.jpg"
            Image.new("RGB", (800, 600)).save(src)
            self.assertEqual(transcode_to_srgb_jpeg(src, dst, max_dim=2048), (800, 600))
            with Image.open(dst) as exported:
                self.assertEqual(exported.size, (800, 600))

    def test_technical_quality_gates_at_source_boundaries(self):
        for size in [(1280, 720), (720, 1280), (800, 1600), (1960, 800)]:
            with self.subTest(size=size):
                self.assertTrue(passes_technical_quality(*size, 75_000, 95.0)[0])
        for width, height, size_bytes, sharpness, reason in [
            (1279, 720, 75_000, 95.0, "low_res"),
            (719, 1280, 75_000, 95.0, "low_res"),
            (800, 1601, 75_000, 95.0, "extreme_aspect"),
            (1961, 800, 75_000, 95.0, "extreme_aspect"),
            (1280, 720, 74_999, 95.0, "heavy_compression"),
            (1280, 720, 75_000, 94.9, "blurry"),
        ]:
            with self.subTest(width=width, height=height, reason=reason):
                self.assertEqual(passes_technical_quality(width, height, size_bytes, sharpness), (False, reason))

    def test_local_sharp_detail_passes_while_defocused_version_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            sharp, blurred = Path(tmp) / "sharp.png", Path(tmp) / "blurred.png"
            scene = Image.new("L", (640, 480), 128)
            checker = (116 + np.indices((24, 32)).sum(axis=0) % 2 * 24).astype(np.uint8)
            detail = Image.fromarray(checker).resize((160, 120), Image.Resampling.NEAREST)
            scene.paste(detail, (240, 180))
            scene.save(sharp)
            scene.filter(ImageFilter.GaussianBlur(8)).save(blurred)
            self.assertTrue(passes_technical_quality(1600, 1200, 100_000, compute_sharpness_p99(sharp))[0])
            self.assertEqual(passes_technical_quality(1600, 1200, 100_000, compute_sharpness_p99(blurred)), (False, "blurry"))

    def test_selection_applies_quality_to_measured_sources_and_keeps_legacy_catalog(self):
        strong = make_item("sharp", "2025-01-01", "f" * 16)
        strong.update(orig_width=1600, orig_height=1200, orig_bytes=100_000, sharpness_p99=120.0)
        blurry = dict(strong, local_id="blurry", creation_date="2025-02-01", dhash_hex="a" * 16, sharpness_p99=40.0)
        legacy = make_item("legacy", "2025-03-01", "0" * 16)
        items = [strong, blurry, legacy]
        vmap = {it["local_id"]: normalize_vision_result(it, vision(score=9.5)) for it in items}
        winners = select_curated_winners(items, vmap, Path("/nonexistent"))
        self.assertCountEqual([w["local_id"] for w in winners], ["sharp", "legacy"])

    def test_same_outing_prefers_distinct_shots_at_time_and_hash_boundaries(self):
        a = portrait("a", "2025-02-01T10:00:00Z", dhash_hex="0" * 16)
        for time, distance, same_caption, partner in [
            ("10:12:00", 14, False, "b"),
            ("10:12:00", 13, False, "c"),
            ("10:20:00", 11, False, "b"),
            ("10:02:59", 14, True, "c"),
            ("10:03:00", 14, True, "b"),
        ]:
            with self.subTest(time=time, distance=distance, same_caption=same_caption):
                bits = (1 << distance) - 1
                b = portrait("b", f"2025-02-01T{time}Z", dhash_hex=f"{bits:016x}")
                if same_caption:
                    b["display_caption"] = a["display_caption"]
                c = portrait("c", "2025-04-02", dhash_hex=f"{bits ^ (1 << 40):016x}")
                self.assertEqual(paired_ids([a, b, c]), [("a", partner)])

    def test_dated_pair_precedes_visually_closer_undated_portrait(self):
        a = portrait("a", "2021-01-01")
        b = portrait("b", "2021-04-02", visual_theme="forest", channels=["scenic_art"])
        undated = portrait("archive", None, year="2010")
        self.assertEqual(paired_ids([a, undated, b]), [("a", "b")])

    def test_even_pool_pairs_across_all_three_tiers(self):
        a = portrait("a", "2025-03-15T10:00:00Z")
        b = portrait("b", "2025-03-15T15:00:00Z")
        c = portrait("c", "2012-01-01", is_subject=True, aspect_ratio=0.64)
        d = portrait("d", "2020-01-01", is_subject=True, aspect_ratio=0.87)
        e = portrait("e", "2015-01-01", aspect_ratio=0.57, visual_theme="food", channels=["food_gatherings"])
        f = portrait("f", "2017-01-01", aspect_ratio=0.83, visual_theme="dog", channels=["pets"], is_subject=True)
        self.assertEqual(paired_ids([d, e, b, c, f, a]), [("a", "b"), ("c", "d"), ("e", "f")])

    def test_augmenting_swap_recovers_both_otherwise_stranded_portraits(self):
        a = portrait("a", "2025-01-01", aspect_ratio=0.66)
        b = portrait("b", "2025-01-02", aspect_ratio=0.81)
        c = portrait("c", "2016-01-01", aspect_ratio=0.52, is_subject=True)
        d = portrait("d", "2020-01-01", aspect_ratio=0.95, is_subject=True)
        for order in [[a, b, c, d], [d, c, b, a]]:
            self.assertEqual(paired_ids(order), [("a", "c"), ("b", "d")])

    def test_near_duplicates_and_square_frames_never_get_paired(self):
        a = portrait("a", "2025-01-01", aspect_ratio=0.95, dhash_hex="0" * 16)
        square = portrait("square", "2025-01-02", aspect_ratio=0.96)
        duplicate = portrait("duplicate", "2025-01-02", aspect_ratio=0.95, dhash_hex="00000000000003ff")
        self.assertEqual(paired_ids([a, square]), [])
        self.assertEqual(paired_ids([a, duplicate]), [])

    def test_diptych_dimensions_on_disk_and_legacy_canvas_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            left, right, out = (Path(tmp) / f"{name}.jpg" for name in ("left", "right", "pair"))
            Image.new("RGB", (300, 400), "red").save(left)
            Image.new("RGB", (300, 400), "blue").save(right)
            for options, size in [({}, (1920, 1200)), ({"canvas_size": (1600, 960)}, (1600, 960))]:
                with self.subTest(size=size):
                    result = render_diptych_jpeg(left, right, [0.5, 0.5], [0.5, 0.5],
                                                 [100, 80, 60], [60, 80, 100], out, **options)
                    self.assertEqual(result, size)
                    with Image.open(out) as frame:
                        self.assertEqual(frame.size, size)
                        self.assertGreater(frame.getpixel((size[0] // 4, size[1] // 2))[0], 240)
                        self.assertGreater(frame.getpixel((3 * size[0] // 4, size[1] // 2))[2], 240)

    def test_sub_hd_original_updates_photo_and_single_slide_without_upscaling(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            album, originals = root / "album", root / "originals"
            (album / "photos").mkdir(parents=True)
            originals.mkdir()
            image = Image.new("RGB", (800, 600))
            image.save(originals / "camera.jpg")
            image.resize((640, 480)).save(album / "photos" / "p1.jpg")
            photo = dict(id="p1", local_id="camera.jpg", rel_path="photos/p1.jpg", width=640,
                         height=480, aspect_ratio=4 / 3, resolution_tier="thumb_640", accent_rgb=[50, 60, 70])
            slide = dict(photo, photo_id="p1", kind="single")
            manifest_path = album / "manifest.json"
            manifest_path.write_text(json.dumps({"photos": [photo], "slides": [slide], "stats": {}}))
            upgrade_originals_in_place(album, originals, root / "bridge")
            updated = json.loads(manifest_path.read_text())
            for record in [updated["photos"][0], updated["slides"][0]]:
                self.assertEqual(record["resolution_tier"], "sub_hd")
                self.assertEqual((record["width"], record["height"]), (800, 600))
            self.assertEqual(updated["stats"]["full_2048_photos"], 0)
            with Image.open(album / "photos" / "p1.jpg") as exported:
                self.assertEqual(exported.size, (800, 600))

    def test_pipeline_default_excludes_favorite_portraits_including_odd_leftover(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "source"
            src.mkdir()
            rng = np.random.default_rng(524)
            for i, (width, height) in enumerate([(960, 1440)] * 3 + [(1440, 960)]):
                pixels = rng.integers(0, 256, (height // 4, width // 4), dtype=np.uint8)
                Image.fromarray(pixels).resize((width, height), Image.Resampling.NEAREST).save(src / f"{i}.jpg", quality=95)
            items = scan_photo_folder(src, root / "thumbs")
            for i, item in enumerate(items):
                item.update(is_favorite=True, creation_date=f"2025-03-0{i + 1}T10:00:00Z")
            args = Namespace(catalog=root / "catalog.json", out_dir=root / "album", cache=root / "cache.json",
                             usb_originals=root / "originals", usb_daemon_dir=root / "bridge", target_count=None,
                             model="fixture", gateway="http://localhost", workers=1, limit=None, upgrade_originals=False)
            args.catalog.write_text(json.dumps({"items": items}))
            with patch.object(LocalGateway, "evaluate_ambient_photo", return_value=vision(score=9.8)), \
                    patch.object(LocalGateway, "embed_texts", side_effect=NoEmbeddingAccounts()):
                stats = run_pipeline(args)
            manifest = json.loads((args.out_dir / "manifest.json").read_text())
            self.assertEqual(stats["curated_photos"], 4)
            self.assertEqual(stats["diptych_slides"], 1)
            self.assertEqual(stats["default_frame_slides"], 2)
            photos = [s for s in manifest["slides"] if s["kind"] == "single"]
            portraits = [s for s in photos if s["orientation"] == "portrait"]
            self.assertEqual(len(portraits), 3)
            self.assertTrue(all(s["is_favorite"] and not s["in_default_frame"] for s in portraits))
            default = [s for s in manifest["slides"] if s["in_default_frame"]]
            self.assertCountEqual([(s["kind"], s["orientation"]) for s in default],
                                  [("single", "landscape"), ("diptych", "landscape")])


if __name__ == "__main__":
    unittest.main()

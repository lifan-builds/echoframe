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

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import threading

from echoframe.extract_iphone_album import (
    BATCH_FORMAT_V1, DEFAULT_COLAB_EMBED_MODEL, DEFAULT_COLAB_GATEWAY, DEFAULT_COLAB_VISION_MODEL,
    DEFAULT_GATEWAY, DEFAULT_VISION_MODEL, EMBEDDING_MODEL, RESULTS_FORMAT_V1,
    LocalGateway, NoEmbeddingAccounts, compute_sharpness_p99, index_album_slides,
    load_imported_curation_results, main as curate_main, normalize_vision_result,
    pair_portrait_diptychs, parse_json_object, passes_technical_quality, probe_image_dimensions,
    render_diptych_jpeg, resolve_backend_config, run_pipeline, scan_photo_folder,
    select_curated_winners, transcode_to_srgb_jpeg, upgrade_originals_in_place,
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

    def test_colab_backend_defaults_and_openai_backwards_compatibility(self):
        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in {
                "OPENAI_API_KEY", "OPENAI_BASE_URL", "VISION_BASE_URL", "EMBED_BASE_URL",
                "COLAB_BASE_URL", "COLAB_API_KEY", "VISION_MODEL", "EMBED_MODEL", "ECHOFRAME_BACKEND",
            }
        }
        with patch.dict(os.environ, clean_env, clear=True):
            openai_cfg = resolve_backend_config(Namespace())
            self.assertEqual(openai_cfg["backend"], "openai")
            self.assertEqual(openai_cfg["vision_base_url"], "https://api.openai.com/v1")
            self.assertEqual(openai_cfg["embed_base_url"], "https://api.openai.com/v1")
            self.assertEqual(openai_cfg["vision_model"], "gpt-4.1-mini")
            self.assertEqual(openai_cfg["embed_model"], EMBEDDING_MODEL)
            self.assertEqual(openai_cfg["api_key"], "")
            self.assertEqual(openai_cfg["workers"], 28)

            colab_cfg = resolve_backend_config(Namespace(backend="colab"))
            self.assertEqual(colab_cfg["backend"], "colab")
            self.assertEqual(colab_cfg["vision_base_url"], DEFAULT_COLAB_GATEWAY)
            self.assertEqual(colab_cfg["embed_base_url"], DEFAULT_COLAB_GATEWAY)
            self.assertEqual(colab_cfg["vision_model"], DEFAULT_COLAB_VISION_MODEL)
            self.assertEqual(colab_cfg["embed_model"], DEFAULT_COLAB_EMBED_MODEL)
            self.assertEqual(colab_cfg["api_key"], "")
            self.assertEqual(colab_cfg["workers"], 8)

            split_cfg = resolve_backend_config(Namespace(
                backend="colab",
                vision_base_url="http://127.0.0.1:8001/v1",
                embed_base_url="http://127.0.0.1:8002/v1",
                model="Qwen/Qwen2.5-VL-3B-Instruct",
                embed_model="google/siglip2-base-patch16-224",
                workers=4,
            ))
            self.assertEqual(split_cfg["vision_base_url"], "http://127.0.0.1:8001/v1")
            self.assertEqual(split_cfg["embed_base_url"], "http://127.0.0.1:8002/v1")
            self.assertEqual(split_cfg["vision_model"], "Qwen/Qwen2.5-VL-3B-Instruct")
            self.assertEqual(split_cfg["embed_model"], "google/siglip2-base-patch16-224")
            self.assertEqual(split_cfg["workers"], 4)

        self.assertEqual(
            parse_json_object('```json\n{"ambient_safe": true, "frame_score": 8.9}\n```'),
            {"ambient_safe": True, "frame_score": 8.9},
        )

        with tempfile.TemporaryDirectory() as tmp:
            thumb = Path(tmp) / "thumb.jpg"
            Image.new("RGB", (64, 64), "navy").save(thumb)
            item = {"local_id": "a.jpg", "thumb_path": str(thumb), "creation_date": "2025-05-01T10:00:00Z"}
            seen_requests = []

            class FakeResp:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return json.dumps({
                        "choices": [{"message": {"content": '```json\n{"ambient_safe": true, "frame_score": 8.8}\n```'}}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 25},
                    }).encode("utf-8")

            def fake_urlopen(req, timeout=0):
                seen_requests.append((req.full_url, dict(req.header_items()), json.loads(req.data.decode("utf-8"))))
                return FakeResp()

            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                colab_gw = LocalGateway(base_url="http://127.0.0.1:8000/v1", token="", backend="colab")
                out_colab = colab_gw.evaluate_ambient_photo(item, model="Qwen/Qwen2.5-VL-7B-Instruct")
                openai_gw = LocalGateway(base_url=DEFAULT_GATEWAY, token="sk-test", backend="openai")
                out_openai = openai_gw.evaluate_ambient_photo(item, model=DEFAULT_VISION_MODEL)

            self.assertTrue(out_colab["ambient_safe"])
            self.assertTrue(out_openai["ambient_safe"])
            _, colab_headers, colab_body = seen_requests[0]
            _, openai_headers, openai_body = seen_requests[1]
            self.assertNotIn("Authorization", colab_headers)
            self.assertNotIn("store", colab_body)
            self.assertEqual(openai_headers.get("Authorization"), "Bearer sk-test")
            self.assertIs(openai_body.get("store"), False)

    def test_zero_api_key_live_colab_endpoint_vision_and_embeddings(self):
        vision_calls, embed_calls = [], []

        class VisionHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                vision_calls.append((self.path, self.headers.get("Authorization"), body))
                reply = {
                    "choices": [{
                        "message": {
                            "content": (
                                "```json\n"
                                + json.dumps({
                                    "ambient_safe": True,
                                    "frame_score": 9.1,
                                    "channels": ["featured", "travel_outdoors"],
                                    "focal_xy": [0.46, 0.38],
                                    "color_palette": "alpine_cool",
                                    "visual_theme": "snow_mountain",
                                    "display_caption": "Powder turn below pine crest",
                                })
                                + "\n```"
                            )
                        }
                    }],
                    "usage": {"prompt_tokens": 220, "completion_tokens": 48},
                }
                raw = json.dumps(reply).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        class EmbedHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                embed_calls.append((self.path, self.headers.get("Authorization"), body))
                inputs = body["input"]
                data = []
                for idx, text in enumerate(inputs):
                    seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)
                    vec = np.random.default_rng(seed).normal(size=8).astype(np.float32).tolist()
                    data.append({"index": idx, "embedding": vec})
                raw = json.dumps({"data": data, "usage": {"total_tokens": 12 * len(inputs)}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        vis_srv = ThreadingHTTPServer(("127.0.0.1", 0), VisionHandler)
        emb_srv = ThreadingHTTPServer(("127.0.0.1", 0), EmbedHandler)
        t_vis = threading.Thread(target=vis_srv.serve_forever, daemon=True)
        t_emb = threading.Thread(target=emb_srv.serve_forever, daemon=True)
        t_vis.start()
        t_emb.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                src = root / "photos_in"
                src.mkdir()
                rng = np.random.default_rng(77)
                for idx, (w, h) in enumerate([(960, 1440), (960, 1440), (1440, 960)]):
                    px = rng.integers(0, 256, (h // 4, w // 4), dtype=np.uint8)
                    Image.fromarray(px).resize((w, h), Image.Resampling.NEAREST).save(src / f"img_{idx}.jpg", quality=95)

                clean_env = {k: v for k, v in os.environ.items() if k not in {"OPENAI_API_KEY", "COLAB_API_KEY"}}
                with patch.dict(os.environ, clean_env, clear=True):
                    curate_main([
                        "--source-dir", str(src),
                        "--out-dir", str(root / "album"),
                        "--cache", str(root / "cache.json"),
                        "--usb-originals", str(root / "orig"),
                        "--usb-daemon-dir", str(root / "daemon"),
                        "--backend", "colab",
                        "--vision-base-url", f"http://127.0.0.1:{vis_srv.server_port}/v1",
                        "--embed-base-url", f"http://127.0.0.1:{emb_srv.server_port}/v1",
                        "--workers", "2",
                    ])

                manifest = json.loads((root / "album" / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["curation_backend"], "colab")
                self.assertEqual(manifest["vision_model"], DEFAULT_COLAB_VISION_MODEL)
                self.assertEqual(manifest["embedding_model"], DEFAULT_COLAB_EMBED_MODEL)
                self.assertEqual(manifest["embedding_dimensions"], 8)
                self.assertEqual(manifest["stats"]["curated_photos"], 3)
                self.assertEqual(manifest["stats"]["diptych_slides"], 1)
                self.assertEqual(manifest["stats"]["indexed_slides"], 4)
                self.assertEqual(len(vision_calls), 3)
                self.assertTrue(all(auth is None and "store" not in body for _, auth, body in vision_calls))
                self.assertEqual(embed_calls[0][2]["model"], DEFAULT_COLAB_EMBED_MODEL)

                with np.load(root / "album" / "album_embeddings.npz", allow_pickle=False) as npz:
                    self.assertEqual(npz["vectors"].shape, (4, 8))
                    norms = np.linalg.norm(npz["vectors"], axis=1)
                    np.testing.assert_allclose(norms, np.ones(4), atol=1e-5)
        finally:
            vis_srv.shutdown()
            emb_srv.shutdown()
            vis_srv.server_close()
            emb_srv.server_close()

    def test_offline_batch_export_and_import_roundtrip_with_resumable_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "iphone_export"
            src.mkdir()
            rng = np.random.default_rng(296)

            # 2 sharp portraits (pair into diptych), 1 sharp landscape, 1 unsafe shot, 1 blurry shot
            specs = [
                ("01_left_portrait.jpg", (960, 1440), False),
                ("02_right_portrait.jpg", (960, 1440), False),
                ("03_landscape.jpg", (1600, 1000), False),
                ("04_unsafe_receipt.jpg", (1600, 1000), False),
                ("05_blurry.png", (1600, 1000), True),
            ]
            for idx, (fname, (w, h), make_blurry) in enumerate(specs):
                if make_blurry:
                    raw_soft = rng.integers(110, 145, (h // 16, w // 16, 3), dtype=np.uint8)
                    im = Image.fromarray(raw_soft).resize((w, h), Image.Resampling.BICUBIC).filter(
                        ImageFilter.GaussianBlur(14)
                    )
                    im.save(src / fname, format="PNG", compress_level=0)
                else:
                    px = rng.integers(0, 256, (h // 4, w // 4), dtype=np.uint8)
                    Image.fromarray(px).resize((w, h), Image.Resampling.NEAREST).save(src / fname, quality=95)

            batch_path = root / "colab_batch.json"
            results_path = root / "colab_results.json"
            cache_path = root / "cache.json"
            album_dir = root / "album"
            clean_env = {k: v for k, v in os.environ.items() if k not in {"OPENAI_API_KEY", "COLAB_API_KEY"}}

            with patch.dict(os.environ, clean_env, clear=True), \
                    patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network call")):
                curate_main([
                    "--source-dir", str(src),
                    "--out-dir", str(album_dir),
                    "--cache", str(cache_path),
                    "--export-batch", str(batch_path),
                ])

            batch = json.loads(batch_path.read_text(encoding="utf-8"))
            self.assertEqual(batch["format"], BATCH_FORMAT_V1)
            self.assertEqual(batch["vision_model"], DEFAULT_COLAB_VISION_MODEL)
            self.assertEqual(batch["embedding_model"], DEFAULT_COLAB_EMBED_MODEL)
            self.assertEqual(batch["candidate_count"], 5)
            self.assertEqual(batch["uncached_vision_count"], 5)
            for cand in batch["candidates"]:
                raw_jpg = base64.b64decode(cand["thumb_jpeg_b64"])
                with Image.open(io.BytesIO(raw_jpg)) as tim:
                    self.assertLessEqual(max(tim.size), 640)

            # Simulate Colab GPU notebook results (16-dim SigLIP2 vectors)
            vec_l = np.eye(16, dtype=np.float32)[0]
            vec_r = np.eye(16, dtype=np.float32)[1]
            vec_land = np.eye(16, dtype=np.float32)[2]
            gpu_results = {}
            for cand in batch["candidates"]:
                lid = cand["local_id"]
                if "unsafe" in lid:
                    gpu_results[lid] = {
                        "dhash_hex": cand["dhash_hex"],
                        "vision": {
                            "ambient_safe": True,  # Even if VLM said true, EchoFrame safety regex catches 'receipt'
                            "frame_score": 9.0,
                            "channels": ["featured"],
                            "focal_xy": [0.5, 0.5],
                            "color_palette": "soft_neutral",
                            "visual_theme": "paper_receipt",
                            "display_caption": "Store receipt on counter",
                        },
                    }
                else:
                    emb = (
                        vec_l.tolist() if lid.startswith("01_")
                        else (vec_r.tolist() if lid.startswith("02_") else vec_land.tolist())
                    )
                    gpu_results[lid] = {
                        "dhash_hex": cand["dhash_hex"],
                        "vision": {
                            "ambient_safe": True,
                            "frame_score": 9.2,
                            "channels": ["featured", "travel_outdoors"],
                            "focal_xy": [0.35, 0.28],
                            "color_palette": "alpine_cool",
                            "visual_theme": "snow_mountain",
                            "display_caption": f" crisp mountain ridge {lid[:2]}",
                        },
                        "embedding": emb,
                    }

            results_path.write_text(
                json.dumps({
                    "format": RESULTS_FORMAT_V1,
                    "schema_version": 1,
                    "vision_model": DEFAULT_COLAB_VISION_MODEL,
                    "embedding_model": DEFAULT_COLAB_EMBED_MODEL,
                    "embedding_dimensions": 16,
                    "results": gpu_results,
                }),
                encoding="utf-8",
            )

            with patch.dict(os.environ, clean_env, clear=True), \
                    patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network call")):
                curate_main([
                    "--source-dir", str(src),
                    "--out-dir", str(album_dir),
                    "--cache", str(cache_path),
                    "--usb-originals", str(root / "orig"),
                    "--usb-daemon-dir", str(root / "daemon"),
                    "--import-results", str(results_path),
                ])

            manifest = json.loads((album_dir / "manifest.json").read_text(encoding="utf-8"))
            # 04_unsafe_receipt dropped by UNSAFE_TEXT_PATTERN; 05_blurry dropped by passes_technical_quality
            self.assertEqual(manifest["stats"]["curated_photos"], 3)
            self.assertEqual(manifest["stats"]["diptych_slides"], 1)
            self.assertEqual(manifest["stats"]["indexed_slides"], 4)
            self.assertEqual(manifest["embedding_dimensions"], 16)
            for p in manifest["photos"]:
                self.assertEqual(p["focal_xy"], [0.35, 0.28])

            dip_slides = [s for s in manifest["slides"] if s["kind"] == "diptych"]
            self.assertEqual(len(dip_slides), 1)
            dip_id = dip_slides[0]["id"]
            with Image.open(album_dir / dip_slides[0]["rel_path"]) as dip_im:
                self.assertEqual(dip_im.size, (1920, 1200))

            with np.load(album_dir / "album_embeddings.npz", allow_pickle=False) as npz:
                ids = npz["ids"].tolist()
                vecs = npz["vectors"]
                self.assertEqual(vecs.shape, (4, 16))
                dip_vec = vecs[ids.index(dip_id)]
                expected_dip_vec = (vec_l + vec_r) / np.linalg.norm(vec_l + vec_r)
                np.testing.assert_allclose(dip_vec, expected_dip_vec, atol=1e-5)

            # Re-exporting batch hits ambient_vision_cache.json for all 5 items!
            batch2_path = root / "colab_batch_2.json"
            with patch.dict(os.environ, clean_env, clear=True), \
                    patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network call")):
                curate_main([
                    "--source-dir", str(src),
                    "--out-dir", str(album_dir),
                    "--cache", str(cache_path),
                    "--export-batch", str(batch2_path),
                ])
            batch2 = json.loads(batch2_path.read_text(encoding="utf-8"))
            self.assertEqual(batch2["cached_vision_count"], 5)
            self.assertEqual(batch2["uncached_vision_count"], 0)

    def test_import_validation_dhash_guard_and_model_switch_reindexing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "bad.json"
            bad.write_text(json.dumps({"format": "wrong.v0", "results": {}}))
            with self.assertRaises(ValueError):
                load_imported_curation_results(
                    bad, [], root / "cache.json",
                    fallback_vision_model="m", fallback_embed_model="e",
                )

            stale = root / "stale.json"
            stale.write_text(json.dumps({
                "format": RESULTS_FORMAT_V1,
                "results": {
                    "p.jpg": {
                        "dhash_hex": "ffffffffffffffff",
                        "vision": {"ambient_safe": True, "frame_score": 9.5},
                    }
                },
            }))
            bundle = load_imported_curation_results(
                stale,
                [make_item("p.jpg", "2025-01-01", "0000000000000000")],
                root / "cache.json",
                fallback_vision_model="m",
                fallback_embed_model="e",
            )
            self.assertFalse(bundle["vision_map"]["p.jpg"]["ambient_safe"])
            self.assertEqual(bundle["imported_vision_count"], 0)

            # Switching from 3072-dim OpenAI embeddings to 12-dim SigLIP2 embeddings replaces vectors cleanly
            out = root / "album"
            out.mkdir()
            slides = [{"id": "s1", "display_caption": "Mountain"}, {"id": "s2", "display_caption": "Ocean"}]
            (out / "manifest.json").write_text(json.dumps({"embedding_model": EMBEDDING_MODEL, "slides": slides}))
            np.savez_compressed(
                out / "album_embeddings.npz",
                ids=np.array(["s1", "s2"]),
                vectors=np.ones((2, 3072), dtype=np.float32),
            )
            siglip_client = Mock()
            siglip_client.embed_texts.return_value = np.eye(2, 12, dtype=np.float32)
            count = index_album_slides(
                siglip_client, out, slides, embed_model="google/siglip2-so400m-patch14-384"
            )
            self.assertEqual(count, 2)
            with np.load(out / "album_embeddings.npz", allow_pickle=False) as npz:
                self.assertEqual(npz["vectors"].shape, (2, 12))

    def test_api_key_isolation_and_explicit_embed_url_env_and_profile(self):
        from echoframe import extract_iphone_album as eia

        # 1. Colab backend MUST NOT leak OPENAI_API_KEY when COLAB_API_KEY is unset
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-openai-secret"}, clear=True), \
                patch.object(eia, "PROFILE", {}):
            cfg = resolve_backend_config(Namespace(
                backend="colab",
                vision_base_url="https://tunnel.trycloudflare.com/v1",
            ))
            self.assertEqual(cfg["api_key"], "")
            self.assertEqual(cfg["embed_api_key"], "")

        # 2. OpenAI backend with --vision-base-url / --embed-base-url tunnel MUST NOT leak OPENAI_API_KEY
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-openai-secret"}, clear=True), \
                patch.object(eia, "PROFILE", {}):
            cfg_vis = resolve_backend_config(Namespace(
                backend="openai",
                vision_base_url="https://tunnel.trycloudflare.com/v1",
            ))
            self.assertEqual(cfg_vis["api_key"], "")
            self.assertEqual(cfg_vis["embed_api_key"], "")

            cfg_split = resolve_backend_config(Namespace(
                backend="openai",
                embed_base_url="https://embed-tunnel.trycloudflare.com/v1",
            ))
            self.assertEqual(cfg_split["api_key"], "sk-openai-secret")
            self.assertEqual(cfg_split["embed_api_key"], "")

        # 3. COLAB_API_KEY MUST NOT be sent to https://api.openai.com/v1
        with patch.dict(os.environ, {"COLAB_API_KEY": "colab-only-secret"}, clear=True), \
                patch.object(eia, "PROFILE", {}):
            cfg_oa = resolve_backend_config(Namespace(
                backend="colab",
                vision_base_url="https://api.openai.com/v1",
                embed_base_url="https://api.openai.com/v1",
            ))
            self.assertEqual(cfg_oa["api_key"], "")
            self.assertEqual(cfg_oa["embed_api_key"], "")

        # 4. COLAB_EMBED_BASE_URL and PROFILE['embed_base_url'] set explicit_embed_url=True
        with patch.dict(os.environ, {"COLAB_EMBED_BASE_URL": "http://127.0.0.1:8002/v1"}, clear=True), \
                patch.object(eia, "PROFILE", {}):
            cfg_env = resolve_backend_config(Namespace(backend="colab"))
            self.assertTrue(cfg_env["explicit_embed_url"])
            self.assertEqual(cfg_env["embed_base_url"], "http://127.0.0.1:8002/v1")

        with patch.dict(os.environ, {}, clear=True), \
                patch.object(eia, "PROFILE", {"embed_base_url": "http://127.0.0.1:8003/v1"}):
            cfg_prof = resolve_backend_config(Namespace(backend="colab"))
            self.assertTrue(cfg_prof["explicit_embed_url"])
            self.assertEqual(cfg_prof["embed_base_url"], "http://127.0.0.1:8003/v1")

    def test_import_preserves_cached_vision_when_omitted_or_none_and_warns_on_dhash_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_path = root / "ambient_vision_cache.json"
            vmodel = "Qwen/Qwen2.5-VL-7B-Instruct"
            item_omitted = make_item("a.jpg", "2025-01-01", "1111111111111111")
            item_none = make_item("b.jpg", "2025-01-02", "2222222222222222")
            item_mismatch = make_item("c.jpg", "2025-01-03", "3333333333333333")
            cached_a = normalize_vision_result(item_omitted, vision(score=9.4))
            cached_b = normalize_vision_result(item_none, vision(score=8.9))
            cache_path.write_text(json.dumps({
                f"{vmodel}::a.jpg::1111111111111111": cached_a,
                f"{vmodel}::b.jpg::2222222222222222": cached_b,
            }), encoding="utf-8")

            vec_a = [1.0, 0.0, 0.0, 0.0]
            vec_b = [0.0, 1.0, 0.0, 0.0]
            results_path = root / "results.json"
            results_path.write_text(json.dumps({
                "format": RESULTS_FORMAT_V1,
                "vision_model": vmodel,
                "embedding_model": DEFAULT_COLAB_EMBED_MODEL,
                "results": {
                    "a.jpg": {"dhash_hex": "1111111111111111", "embedding": vec_a},
                    "b.jpg": {"dhash_hex": "2222222222222222", "vision": None, "embedding": vec_b},
                    "c.jpg": {"dhash_hex": "ffffffffffffffff", "vision": {"ambient_safe": True, "frame_score": 9.5}},
                },
            }), encoding="utf-8")

            err_buf = io.StringIO()
            with patch("sys.stderr", err_buf):
                bundle = load_imported_curation_results(
                    results_path,
                    [item_omitted, item_none, item_mismatch],
                    cache_path,
                    fallback_vision_model=vmodel,
                    fallback_embed_model=DEFAULT_COLAB_EMBED_MODEL,
                )

            self.assertTrue(bundle["vision_map"]["a.jpg"]["ambient_safe"])
            self.assertEqual(bundle["vision_map"]["a.jpg"]["frame_score"], 9.4)
            self.assertTrue(bundle["vision_map"]["b.jpg"]["ambient_safe"])
            self.assertEqual(bundle["vision_map"]["b.jpg"]["frame_score"], 8.9)
            self.assertIn("a.jpg", bundle["photo_embeddings"])
            self.assertIn("b.jpg", bundle["photo_embeddings"])
            self.assertEqual(bundle["vision_cached_hits"], 2)
            self.assertEqual(bundle["dhash_mismatches"], ["c.jpg"])
            self.assertIn("dHash mismatch", err_buf.getvalue())
            # Cache entries remain intact
            persisted = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertTrue(persisted[f"{vmodel}::a.jpg::1111111111111111"]["ambient_safe"])
            self.assertTrue(persisted[f"{vmodel}::b.jpg::2222222222222222"]["ambient_safe"])

    def test_concurrent_vision_checkpoint_writes_are_thread_safe(self):
        from echoframe.extract_iphone_album import run_ambient_vision_pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_path = root / "ambient_vision_cache.json"
            candidates = [
                make_item(f"img_{i:03d}.jpg", "2025-06-01T10:00:00Z", f"{i:016x}")
                for i in range(120)
            ]

            gw = LocalGateway(base_url="http://127.0.0.1:8000/v1", token="", backend="colab")
            with patch.object(
                gw,
                "evaluate_ambient_photo",
                side_effect=lambda item, model=None: {
                    "ambient_safe": True,
                    "frame_score": 8.8,
                    "channels": ["featured"],
                    "display_caption": f"Caption {item['local_id']}",
                },
            ):
                results = run_ambient_vision_pass(gw, candidates, cache_path, model="test-vlm", workers=16)

            self.assertEqual(len(results), 120)
            saved = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved), 120)
            leftovers = [p for p in root.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_offline_colab_embeddings_preserve_existing_dim_and_synthesize_diptych_from_reused_and_new(self):
        from echoframe.extract_iphone_album import index_slides_from_imported_results

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            dim = 1152
            vec_p1 = np.zeros(dim, dtype=np.float32)
            vec_p1[0] = 1.0
            vec_p2 = np.zeros(dim, dtype=np.float32)
            vec_p2[1] = 1.0

            single_records = [
                {"id": "p1", "local_id": "left.jpg"},
                {"id": "p2", "local_id": "right.jpg"},
            ]
            slides = [
                {"id": "p1", "photo_id": "p1", "kind": "single", "display_caption": "Left portrait"},
                {"id": "p2", "photo_id": "p2", "kind": "single", "display_caption": "Right portrait"},
                {"id": "d1", "kind": "diptych", "member_ids": ["p1", "p2"], "display_caption": "Pair"},
            ]
            # Existing 1152-dim SigLIP2 index has p1 (unchanged), while p2 is newly imported
            (out / "manifest.json").write_text(json.dumps({
                "embedding_model": DEFAULT_COLAB_EMBED_MODEL,
                "slides": [slides[0]],
            }), encoding="utf-8")
            np.savez_compressed(
                out / "album_embeddings.npz",
                ids=np.array(["p1"]),
                vectors=np.stack([vec_p1]),
            )

            # Case 1: vision-only import (no new embeddings, default_dim=None) MUST preserve existing 1152-dim vectors
            count_only_reuse, dim_reuse = index_slides_from_imported_results(
                out_dir=out,
                slides=[slides[0]],
                single_records=[single_records[0]],
                photo_embeddings={},
                slide_embeddings={},
                embed_model=DEFAULT_COLAB_EMBED_MODEL,
                default_dim=None,
            )
            self.assertEqual(count_only_reuse, 1)
            self.assertEqual(dim_reuse, dim)

            # Case 2: diptych combines reused vectors['p1'] + newly imported photo_embeddings['right.jpg']
            count_dip, dim_dip = index_slides_from_imported_results(
                out_dir=out,
                slides=slides,
                single_records=single_records,
                photo_embeddings={"right.jpg": vec_p2},
                slide_embeddings={},
                embed_model=DEFAULT_COLAB_EMBED_MODEL,
                default_dim=None,
            )
            self.assertEqual(count_dip, 3)
            self.assertEqual(dim_dip, dim)
            with np.load(out / "album_embeddings.npz", allow_pickle=False) as npz:
                ids = npz["ids"].tolist()
                self.assertEqual(npz["vectors"].shape, (3, dim))
                dip_vec = npz["vectors"][ids.index("d1")]
                expected = (vec_p1 + vec_p2) / np.linalg.norm(vec_p1 + vec_p2)
                np.testing.assert_allclose(dip_vec, expected, atol=1e-5)

    def test_open_weights_vlm_list_typed_message_content_parses_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            thumb = Path(tmp) / "thumb.jpg"
            Image.new("RGB", (64, 64), "navy").save(thumb)
            item = {"local_id": "vlm.jpg", "thumb_path": str(thumb), "creation_date": "2025-05-01T10:00:00Z"}

            class _ListContentResp:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return json.dumps({
                        "choices": [{
                            "message": {
                                "content": [
                                    {"type": "text", "text": '```json\n{"ambient_safe": true, "frame_score": 9.1}\n```'},
                                ]
                            }
                        }],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 12},
                    }).encode("utf-8")

            gw = LocalGateway(base_url="http://127.0.0.1:8000/v1", token="", backend="colab")
            with patch("urllib.request.urlopen", return_value=_ListContentResp()):
                parsed = gw.evaluate_ambient_photo(item, model="Qwen/Qwen2.5-VL-7B-Instruct")
            self.assertTrue(parsed["ambient_safe"])
            self.assertEqual(parsed["frame_score"], 9.1)

    def test_probe_image_dimensions_without_sips_raises_oserror_not_file_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_heic = Path(tmp) / "IMG_1234.HEIC"
            fake_heic.write_bytes(b"not-a-valid-pillow-image")
            with patch("echoframe.extract_iphone_album.shutil.which", return_value=None):
                with self.assertRaises(OSError) as ctx:
                    probe_image_dimensions(fake_heic)
            self.assertIsNot(type(ctx.exception), FileNotFoundError)

    def test_select_curated_winners_returns_structured_rejections_and_modular_reexports(self):
        from echoframe import colab_batch, diptych, extract_iphone_album, gateway_client

        # Modular re-exports point to the exact extracted symbols
        self.assertIs(extract_iphone_album.LocalGateway, gateway_client.LocalGateway)
        self.assertIs(extract_iphone_album.render_diptych_jpeg, diptych.render_diptych_jpeg)
        self.assertIs(extract_iphone_album.load_imported_curation_results, colab_batch.load_imported_curation_results)

        sharp = make_item("sharp.jpg", "2025-01-01T10:00:00Z", "0000000000000000")
        sharp.update(orig_width=1600, orig_height=1000, orig_bytes=120_000, sharpness_p99=140.0)
        unsafe = dict(sharp, local_id="unsafe.jpg", dhash_hex="ffffffffffffffff")
        low_res = dict(sharp, local_id="lowres.jpg", orig_width=640, orig_height=480, dhash_hex="0f0f0f0f0f0f0f0f")
        dup = dict(sharp, local_id="dup.jpg", dhash_hex="0000000000000003")
        vmap = {
            "sharp.jpg": normalize_vision_result(sharp, vision(score=9.4)),
            "unsafe.jpg": normalize_vision_result(unsafe, {"ambient_safe": False, "frame_score": 2.0}),
            "lowres.jpg": normalize_vision_result(low_res, vision(score=9.0)),
            "dup.jpg": normalize_vision_result(dup, vision(score=8.2)),
        }
        winners, rejections = select_curated_winners(
            [sharp, unsafe, low_res, dup], vmap, Path("/nonexistent"), return_rejections=True
        )
        self.assertEqual([w["local_id"] for w in winners], ["sharp.jpg"])
        self.assertEqual(
            {r["local_id"]: r["gate"] for r in rejections},
            {"unsafe.jpg": "safety_gate", "lowres.jpg": "quality_low_res", "dup.jpg": "burst_duplicate"},
        )

    def test_parse_json_object_normalizes_fences_without_duplicate_parse(self):
        from echoframe import gateway_client

        self.assertEqual(parse_json_object('{"ok": true}'), {"ok": True})
        self.assertEqual(parse_json_object('Here is the JSON: {"ok": true} thanks'), {"ok": True})
        self.assertEqual(parse_json_object([{"type": "text", "text": '```JSON\n{"ok": 1}\n```'}]), {"ok": 1})
        with self.assertRaises(ValueError):
            parse_json_object("[1, 2, 3]")
        with self.assertRaises(ValueError):
            parse_json_object('"not-an-object"')

        with patch.object(gateway_client.json, "loads", wraps=json.loads) as loads_spy:
            out = parse_json_object('```json\n{"ambient_safe": true}\n```')
        self.assertEqual(out, {"ambient_safe": True})
        self.assertEqual(loads_spy.call_count, 1)

    def test_post_json_never_retries_decode_or_local_errors_but_retries_transport(self):
        import http.client
        from urllib.error import URLError

        class _RawResp:
            def __init__(self, body: bytes):
                self._body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._body

        client = LocalGateway(base_url="https://api.openai.com/v1", token="sk-test")

        # Failed JSON decode after a billed 200 POST must never retry
        with patch("urllib.request.urlopen", return_value=_RawResp(b"{not-json")) as open_mock, patch(
            "echoframe.gateway_client.time.sleep"
        ) as sleep_mock:
            with self.assertRaises(json.JSONDecodeError):
                client.post_json("/chat/completions", {"model": "gpt-5-mini"}, retries=3)
        self.assertEqual(open_mock.call_count, 1)
        sleep_mock.assert_not_called()

        # Invalid UTF-8 after a billed 200 POST must never retry
        with patch("urllib.request.urlopen", return_value=_RawResp(b"\xff\xfe")) as open_mock, patch(
            "echoframe.gateway_client.time.sleep"
        ) as sleep_mock:
            with self.assertRaises(UnicodeDecodeError):
                client.post_json("/chat/completions", {"model": "gpt-5-mini"}, retries=3)
        self.assertEqual(open_mock.call_count, 1)
        sleep_mock.assert_not_called()

        # Local non-transport exception must never retry
        with patch("urllib.request.urlopen", side_effect=ValueError("bad request setup")) as open_mock, patch(
            "echoframe.gateway_client.time.sleep"
        ) as sleep_mock:
            with self.assertRaises(ValueError):
                client.post_json("/chat/completions", {"model": "gpt-5-mini"}, retries=3)
        self.assertEqual(open_mock.call_count, 1)
        sleep_mock.assert_not_called()

        # Transient transport errors (URLError, HTTPException, TimeoutError) still retry
        for err in (URLError("dns reset"), http.client.RemoteDisconnected("closed"), TimeoutError("timed out")):
            with self.subTest(err=type(err).__name__):
                with patch(
                    "urllib.request.urlopen", side_effect=[err, _RawResp(b'{"ok": true}')]
                ) as open_mock, patch("echoframe.gateway_client.time.sleep") as sleep_mock:
                    out = client.post_json("/chat/completions", {"model": "gpt-5-mini"}, retries=3)
                self.assertEqual(out, {"ok": True})
                self.assertEqual(open_mock.call_count, 2)
                self.assertEqual(sleep_mock.call_count, 1)

        # Retryable HTTP 429 still retries and succeeds on next attempt
        http_429 = HTTPError("https://api.openai.com/v1/chat/completions", 429, "Too Many Requests", {}, io.BytesIO(b"rate limit"))
        with patch(
            "urllib.request.urlopen", side_effect=[http_429, _RawResp(b'{"ok": true}')]
        ) as open_mock, patch("echoframe.gateway_client.time.sleep") as sleep_mock:
            out = client.post_json("/chat/completions", {"model": "gpt-5-mini"}, retries=3)
        self.assertEqual(out, {"ok": True})
        self.assertEqual(open_mock.call_count, 2)
        self.assertEqual(sleep_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()

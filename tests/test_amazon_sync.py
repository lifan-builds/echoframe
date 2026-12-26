# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from PIL import Image

from echoframe import sync_amazon_photos as sync


class AmazonSyncTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state.json"
        self.delta = self.root / "delta"
        self.names = ["a.jpg", "b.jpg"]
        slides = []
        for idx, name in enumerate(self.names):
            Image.new("RGB", (120, 80), (60 * idx, 50, 0)).save(self.root / name)
            slides.append(dict(id=name[:-4], src="/" + name, kind="single", in_default_frame=True))
        (self.root / "manifest.json").write_text(json.dumps(dict(slides=slides)))
        self.run_tab = mock.patch.object(sync.AlbumTab, "run").start()
        self.evaluate = mock.patch.object(sync.AlbumTab, "evaluate").start()
        self.members = mock.patch.object(sync.AlbumTab, "members").start()
        mock.patch.object(sync, "run_fmu_json", return_value="23").start()
        mock.patch.object(sync.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def perform(self, **opts):
        return sync.sync_delta_to_amazon_photos(
            self.root, self.root / "export", self.delta, self.state, fmu_bin=Path(__file__),
            amazon_album_id="target", poll_timeout_sec=0, **opts,
        )

    def test_null_empty_or_wrong_album_cannot_checkpoint(self):
        self.members.return_value = {}
        for picked in (None, "", "Ambient Mix 2"):
            with self.subTest(picked=picked):
                self.evaluate.side_effect = [True, picked]
                with self.assertRaisesRegex(RuntimeError, "select exactly one"):
                    self.perform()
                self.assertEqual(json.loads(self.state.read_text())["amazon_synced_sha256"], {})
                self.assertEqual(sorted(p.name for p in self.delta.iterdir()), self.names)

    def test_same_count_wrong_names_or_old_member_cannot_checkpoint(self):
        self.members.side_effect = [{"old": "a.jpg"}, {"old": "a.jpg", "other": "x.jpg", "new": "b.jpg"}]
        self.evaluate.side_effect = [True, "Ambient Mix"]
        with self.assertRaisesRegex(TimeoutError, "a.jpg"):
            self.perform()
        self.assertEqual(json.loads(self.state.read_text())["amazon_synced_sha256"], {})

    def test_preserve_verified_batch_and_retry_remaining_only(self):
        self.members.side_effect = [{}, {"id1": "a.jpg"}]
        self.evaluate.side_effect = [True, "Ambient Mix", True, None]
        with self.assertRaisesRegex(RuntimeError, "select exactly one"):
            self.perform(batch_size=1)
        state = json.loads(self.state.read_text())
        self.assertEqual(list(state["amazon_synced_sha256"]), ["a.jpg"])
        self.assertEqual(state["pending_amazon_upload_files"], ["b.jpg"])
        self.assertEqual([p.name for p in self.delta.iterdir()], ["b.jpg"])
        self.members.side_effect = [{"id1": "a.jpg"}, {"id1": "a.jpg", "id2": "b.jpg"}]
        self.evaluate.side_effect = [True, "Ambient Mix"]
        result = self.perform()
        self.assertEqual(result["uploaded"], 1)
        self.assertEqual(result["export_summary"]["pending_amazon_upload_count"], 0)
        self.assertEqual(list(self.delta.iterdir()), [])

    def test_repair_missing_even_when_delta_empty_and_report_stale(self):
        self.members.side_effect = [{}, {"1": "a.jpg", "2": "b.jpg"},
                                   {"1": "a.jpg", "3": "old.jpg"},
                                   {"1": "a.jpg", "3": "old.jpg", "4": "b.jpg"}]
        self.evaluate.side_effect = [True, "Ambient Mix"] * 2
        self.perform()
        result = self.perform()
        self.assertEqual(result["missing_before_sync"], ["b.jpg"])
        self.assertEqual(result["stale_slides"], ["old.jpg"])
        self.assertEqual(result["status"], "review_stale")


class AlbumTabTests(TestCase):
    @mock.patch.object(sync, "run_fmu_json", return_value='"agent:t1"')
    def test_scan_recovers_virtualized_grid_by_remote_id(self, run):
        tab = sync.AlbumTab(Path("fmu"), "https://example.org/album", "Frame")
        run.side_effect = ["", json.dumps(dict(url=tab.url, title="Frame", count="3 items")),
                           json.dumps(dict(items=[["1", "a.jpg"], ["2", "b.jpg"]], top=900)),
                           json.dumps(dict(items=[["2", "b.jpg"], ["3", "b.jpg"]], top=None))]
        self.assertEqual(tab.members(), {"1": "a.jpg", "2": "b.jpg", "3": "b.jpg"})
        self.assertIn('getTab("agent:t1")', run.call_args.args[1]["code"])

    @mock.patch.object(sync, "run_fmu_json", return_value="23")
    def test_incomplete_album_or_wrong_destination_stops_before_upload(self, run):
        tab = sync.AlbumTab(Path("fmu"), "https://example.org/album", "Frame")
        for url, error in [(tab.url, "Incomplete"), ("https://example.org/other", "destination")]:
            run.side_effect = ["", json.dumps(dict(url=url, title="Frame", count="1 item")),
                               json.dumps(dict(items=[], top=None))]
            with self.assertRaisesRegex(RuntimeError, error):
                tab.members()

    @mock.patch.object(sync, "run_fmu_json", return_value="23")
    def test_empty_cli_response_is_not_confirmation(self, run):
        tab = sync.AlbumTab(Path("fmu"), "https://example.org/album", "Frame")
        run.side_effect = ["", "true", "", ""]
        with self.assertRaisesRegex(RuntimeError, "no confirmation"):
            tab.upload(["slide.jpg"], timeout=1)

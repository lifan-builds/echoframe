# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from echoframe import cli
from echoframe.demo import DEMO_EMBED_DIM, run_demo


class DemoTests(unittest.TestCase):
    def test_demo_runs_real_curation_and_diptych_pipeline_offline(self):
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"OPENAI_API_KEY", "COLAB_API_KEY", "OPENAI_BASE_URL", "VISION_BASE_URL"}
        }
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo_out"
            with (
                patch.dict(os.environ, clean_env, clear=True),
                patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network call")),
                patch("echoframe.demo.webbrowser.open") as mock_open,
            ):
                summary = run_demo(target, open_browser=False, quiet=True)

            mock_open.assert_not_called()
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["raw_photos"], 12)
            self.assertEqual(summary["curated_photos"], 8)
            self.assertEqual(summary["diptych_slides"], 2)
            self.assertEqual(summary["default_frame_slides"], 6)
            self.assertEqual(summary["total_searchable_slides"], 10)
            self.assertEqual(summary["indexed_slides"], 10)
            self.assertEqual(summary["dropped_photos"], 4)
            self.assertEqual(
                {d["gate"] for d in summary["dropped"]},
                {"safety_gate", "quality_blurry", "quality_low_res", "burst_duplicate"},
            )

            album_dir = Path(summary["album_dir"])
            manifest = json.loads((album_dir / "manifest.json").read_text(encoding="utf-8"))
            diptychs = [s for s in manifest["slides"] if s["kind"] == "diptych"]
            self.assertEqual(len(diptychs), 2)
            for dip in diptychs:
                dip_file = album_dir / dip["rel_path"]
                self.assertTrue(dip_file.is_file(), f"missing diptych {dip_file}")
                with Image.open(dip_file) as im:
                    self.assertEqual(im.size, (1920, 1200))

            with np.load(album_dir / "album_embeddings.npz", allow_pickle=False) as npz:
                self.assertEqual(npz["vectors"].shape, (10, DEMO_EMBED_DIM))
                norms = np.linalg.norm(npz["vectors"], axis=1)
                np.testing.assert_allclose(norms, np.ones(10), atol=1e-5)

            sheet_path = Path(summary["contact_sheet"])
            self.assertTrue(sheet_path.is_file())
            html_text = sheet_path.read_text(encoding="utf-8")
            self.assertIn("EchoFrame Zero-Hardware Local Demo", html_text)
            for dip in diptychs:
                self.assertIn(f"album/{dip['rel_path']}", html_text)
            for dropped in summary["dropped"]:
                self.assertIn(dropped["rel_src"], html_text)
                self.assertTrue((target / dropped["rel_src"]).is_file())

            if shutil.which("node"):
                script_match = re.search(r"<script>(.*?)</script>", html_text, re.DOTALL)
                self.assertIsNotNone(script_match)
                js_path = target / "contact_sheet_check.js"
                js_path.write_text(script_match.group(1), encoding="utf-8")
                check = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
                self.assertEqual(check.returncode, 0, check.stderr)

    def test_cli_demo_creates_temp_dir_and_supports_json_and_open(self):
        out = io.StringIO()
        with (
            patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network call")),
            patch("echoframe.demo.webbrowser.open") as mock_open,
            redirect_stdout(out),
        ):
            code = cli.main(["demo", "--json", "--open"])

        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        temp_root = Path(payload["out_dir"])
        try:
            self.assertTrue(temp_root.is_dir())
            self.assertTrue(Path(payload["contact_sheet"]).is_file())
            self.assertEqual(payload["diptych_slides"], 2)
            mock_open.assert_called_once_with(Path(payload["contact_sheet"]).as_uri())
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)

    def test_cli_demo_human_output_and_help(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with (
                patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network call")),
                redirect_stdout(out),
            ):
                code = cli.main(["demo", "--out-dir", tmp])
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("EchoFrame Demo Ready", text)
            self.assertIn("1920x1200 diptychs", text)
            self.assertIn("contact_sheet.html", text)

        help_out = io.StringIO()
        with redirect_stdout(help_out), self.assertRaises(SystemExit) as exc:
            cli.main(["demo", "--help"])
        self.assertEqual(exc.exception.code, 0)
        self.assertIn("--out-dir", help_out.getvalue())
        self.assertIn("--open", help_out.getvalue())


if __name__ == "__main__":
    unittest.main()

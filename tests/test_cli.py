# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from echoframe import cli
from echoframe.configure_alexa_ad_free import JUNO_AD_HOSTS, classify_dig_answer, verify_dns_sinkhole


def fake_dig(answers):
    def run(cmd, **_):
        return subprocess.CompletedProcess(cmd, 0, stdout=answers[cmd[-1]], stderr="")

    return run


class VersionTests(unittest.TestCase):
    def test_version_prints_agpl_attribution(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as exc:
            cli.main(["--version"])
        self.assertEqual(exc.exception.code, 0)
        self.assertIn("Based on EchoFrame by lifan-builds (https://github.com/lifan-builds/echoframe)", out.getvalue())


class CurateTests(unittest.TestCase):
    def test_malformed_profile_allows_help_and_reports_execution_error(self):
        with tempfile.TemporaryDirectory() as cwd:
            profile = Path(cwd) / "private" / "profile.json"
            profile.parent.mkdir()
            profile.write_text("{")
            env = dict(os.environ, PYTHONPATH=str(Path(cli.__file__).resolve().parents[1]))
            env.pop("OPENAI_BASE_URL", None)
            env.pop("VISION_MODEL", None)
            command = [sys.executable, "-m", "echoframe.cli", "curate"]
            help_result = subprocess.run(command + ["--help"], cwd=cwd, env=env, capture_output=True, text=True)
            self.assertEqual(help_result.returncode, 0, help_result.stderr)
            self.assertIn("https://api.openai.com/v1", help_result.stdout)
            self.assertIn("gpt-4.1-mini", help_result.stdout)
            self.assertIn("--backend", help_result.stdout)
            self.assertIn("--export-batch", help_result.stdout)
            self.assertIn("--import-results", help_result.stdout)

            conflict = subprocess.run(
                command + ["--export-batch", "a.json", "--import-results", "b.json"],
                cwd=cwd, env=env, capture_output=True, text=True,
            )
            self.assertEqual(conflict.returncode, 2)
            self.assertIn("cannot be used together", conflict.stderr)

            result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("Invalid JSON in", result.stderr)
            self.assertIn("private/profile.json", result.stderr)
            self.assertNotIn("Traceback", result.stderr)


class AdCheckTests(unittest.TestCase):
    def test_classify_dig_answer(self):
        self.assertEqual(classify_dig_answer("0.0.0.0\n")[0], "blocked")
        self.assertEqual(classify_dig_answer("")[0], "blocked")
        self.assertEqual(classify_dig_answer("c.media-amazon.com.\n99.86.100.203\n")[0], "resolves")
        self.assertEqual(classify_dig_answer(";; connection timed out; no servers could be reached\n")[0], "error")

    def test_sinkholed_network_passes_and_leaky_network_fails(self):
        allow = {"m.media-amazon.com": "99.86.100.203\n", "avs-alexa-14-na.amazon.com": "52.94.1.1\n"}
        blocked = {**allow, **{h: "0.0.0.0\n" for h in JUNO_AD_HOSTS}}
        with mock.patch("echoframe.configure_alexa_ad_free.subprocess.run", side_effect=fake_dig(blocked)) as run:
            report = verify_dns_sinkhole("192.168.1.1")
        self.assertTrue(report["ok"])
        self.assertIn("@192.168.1.1", run.call_args.args[0])

        leaky = {**blocked, "prod.na.jet.amazon": "3.3.3.3\n", "m.media-amazon.com": "0.0.0.0\n"}
        with mock.patch("echoframe.configure_alexa_ad_free.subprocess.run", side_effect=fake_dig(leaky)) as run:
            report = verify_dns_sinkhole()
        self.assertFalse(report["ok"])
        self.assertEqual({p["host"] for p in report["probes"] if not p["ok"]}, {"prod.na.jet.amazon", "m.media-amazon.com"})
        self.assertFalse(any(arg.startswith("@") for arg in run.call_args.args[0]))

    def test_cli_ad_check_exit_code(self):
        report = {"dns_server": "system", "ok": False, "probes": [{"host": "prod.na.jet.amazon", "role": "juno_ad", "status": "resolves", "answers": ["3.3.3.3"], "ok": False}]}
        with mock.patch("echoframe.configure_alexa_ad_free.verify_dns_sinkhole", return_value=report), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["ad-check"]), 1)
        self.assertIn("FAIL", out.getvalue())

    def test_cli_forwards_subcommand_args(self):
        with mock.patch("echoframe.export_amazon_photos.main") as export_main:
            self.assertEqual(cli.main(["export", "--album-dir", "x", "--mark-synced"]), 0)
        export_main.assert_called_once_with(["--album-dir", "x", "--mark-synced"], prog="echoframe export")
        with mock.patch("echoframe.extract_iphone_album.main") as curate_main:
            cli.main(["curate", "--source-dir", "pics"])
        curate_main.assert_called_once_with(["--source-dir", "pics"], prog="echoframe curate")
        with mock.patch("echoframe.demo.main", return_value=0) as demo_main:
            self.assertEqual(cli.main(["demo", "--out-dir", "preview"]), 0)
        demo_main.assert_called_once_with(["--out-dir", "preview"], prog="echoframe demo")
        with mock.patch("echoframe.report_issue.main", return_value=0) as report_main:
            self.assertEqual(cli.main(["report-issue", "--help"]), 0)
        report_main.assert_called_once_with(["--help"], prog="echoframe report-issue")

    def test_cli_demo_never_spawns_update_check_even_in_tty(self):
        class _FakeTTY(io.StringIO):
            def isatty(self) -> bool:
                return True

        fake_out = io.StringIO()
        fake_err = _FakeTTY()
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"ECHOFRAME_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI", "PYTEST_CURRENT_TEST"}
        }
        with (
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch("echoframe.demo.main", return_value=0) as demo_main,
            mock.patch("echoframe.update.get_update_status", side_effect=AssertionError("demo must not trigger update check")),
            mock.patch("urllib.request.urlopen", side_effect=AssertionError("demo must stay 100% offline")),
            mock.patch.object(sys, "stdout", fake_out),
            mock.patch.object(sys, "stderr", fake_err),
        ):
            self.assertEqual(cli.main(["demo", "--out-dir", "preview"]), 0)
        demo_main.assert_called_once_with(["--out-dir", "preview"], prog="echoframe demo")
        self.assertEqual(fake_err.getvalue(), "")

    def test_release_workflow_accepts_refs_tags_and_no_blind_continue_on_error(self):
        repo_root = Path(cli.__file__).resolve().parents[1]
        workflow_text = (repo_root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn('removeprefix("refs/tags/")', workflow_text)
        self.assertNotIn("continue-on-error: true", workflow_text)
        self.assertIn("vars.PYPI_TRUSTED_PUBLISHING == 'true'", workflow_text)


if __name__ == "__main__":
    unittest.main()

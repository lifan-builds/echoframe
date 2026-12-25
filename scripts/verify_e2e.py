#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Isolated local end-to-end verification for EchoFrame CLI, export, server, and quality gates."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def _run(
    cmd: list[str],
    *,
    env: dict[str, str],
    cwd: Path = ROOT,
    stdout_path: Path | None = None,
    combine_stderr: bool = False,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if combine_stderr else subprocess.PIPE,
        check=False,
    )
    if stdout_path is not None:
        stdout_path.write_text(proc.stdout, encoding="utf-8")
    if proc.returncode != 0:
        detail = proc.stdout if combine_stderr else (proc.stderr or proc.stdout)
        raise SystemExit(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{detail}")
    return proc


def _resolve_bin(name: str, fallback: str) -> str:
    candidate = ROOT / ".venv" / "bin" / name
    return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else fallback


def _probe_server(py_bin: str, scratch: Path, evidence: Path, env: dict[str, str]) -> dict[str, object]:
    log_path = scratch / "server.log"
    work_dir = scratch / "work"
    with log_path.open("w", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            [
                py_bin,
                "-m",
                "echoframe.serve_album",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--photos",
                str(scratch / "demo" / "album"),
            ],
            cwd=work_dir,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
        )
    try:
        base_url = ""
        for _ in range(50):
            text = log_path.read_text(encoding="utf-8") if log_path.is_file() else ""
            match = re.search(r"^Ambient Frame: (http://127\.0\.0\.1:\d+)/$", text, re.MULTILINE)
            if match:
                base_url = match.group(1)
                break
            time.sleep(0.1)
        if not base_url:
            raise SystemExit(f"Album server did not report URL.\n{log_path.read_text(encoding='utf-8')}")

        for route in ("/", "/gallery", "/remote"):
            with urllib.request.urlopen(base_url + route, timeout=5) as resp:
                if resp.status != 200:
                    raise SystemExit(f"Unexpected status {resp.status} for {route}")

        payloads: dict[str, dict] = {}
        for key, path in (
            ("status", "/api/status"),
            ("state", "/api/state"),
            ("album", "/api/album"),
            ("search", "/api/search?q=mountain"),
        ):
            with urllib.request.urlopen(base_url + path, timeout=5) as resp:
                if resp.status != 200:
                    raise SystemExit(f"Unexpected status {resp.status} for {path}")
                payloads[key] = json.loads(resp.read().decode("utf-8"))

        first_src = payloads["state"]["slides"][0]["src"]
        with urllib.request.urlopen(base_url + first_src, timeout=5) as resp:
            ctype = resp.headers.get("Content-Type")
            if resp.status != 200 or ctype != "image/jpeg":
                raise SystemExit(f"Bad slide response: status={resp.status} content-type={ctype}")
            slide_bytes = len(resp.read())

        slide_count = payloads["status"]["slide_count"]
        if not (slide_count == len(payloads["state"]["slides"]) > 0):
            raise SystemExit("Slide count mismatch or empty deck")

        summary: dict[str, object] = {
            "url": base_url,
            "slide_count": slide_count,
            "channel_count": len(payloads["state"]["channels"]),
            "album_photos": len(payloads["album"]["photos"]),
            "search_results": len(payloads["search"]["results"]),
            "sample_slide_src": first_src,
            "sample_slide_bytes": slide_bytes,
        }
        (evidence / "server-probes.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        return summary
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run isolated EchoFrame E2E verification.")
    parser.add_argument("--evidence-dir", help="Directory to retain verification artifacts.")
    parser.add_argument("--skip-pytest", action="store_true", help="Skip running pytest.")
    args = parser.parse_args(argv)

    evidence = (
        Path(args.evidence_dir).expanduser().resolve()
        if args.evidence_dir
        else Path(tempfile.gettempdir()) / f"verify-ef-evidence-{int(time.time())}"
    )
    evidence.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="verify-ef-scratch."))

    try:
        (scratch / "home").mkdir()
        (scratch / "work").mkdir()
        env = dict(os.environ)
        env["HOME"] = str(scratch / "home")
        env["ECHOFRAME_NO_UPDATE_CHECK"] = "1"
        env["DISABLE_AUTOUPDATER"] = "1"

        ef_bin = _resolve_bin("echoframe", "echoframe")
        py_bin = _resolve_bin("python", sys.executable)

        ver = _run([ef_bin, "--version"], env=env, stdout_path=evidence / "version.txt").stdout
        if "Based on EchoFrame by lifan-builds (https://github.com/lifan-builds/echoframe)" not in ver or "AGPL-3.0-only" not in ver:
            raise SystemExit(f"Missing attribution/license in --version output: {ver!r}")

        help_out = _run([ef_bin, "--help"], env=env, stdout_path=evidence / "help.txt").stdout
        for sub in ("demo", "ad-check", "curate", "export", "update", "report-issue"):
            if sub not in help_out:
                raise SystemExit(f"Missing subcommand {sub!r} in --help output")
            _run([ef_bin, sub, "--help"], env=env)

        legal_out = _run([sys.executable, "scripts/check_legal.py"], env=env, stdout_path=evidence / "legal.txt").stdout
        if "Legal check passed:" not in legal_out:
            raise SystemExit(f"Unexpected check_legal output: {legal_out!r}")

        demo_dir = scratch / "demo"
        demo_raw = _run(
            [ef_bin, "demo", "--out-dir", str(demo_dir), "--json"],
            env=env,
            stdout_path=evidence / "demo.json",
        ).stdout
        demo = json.loads(demo_raw)
        if not (demo.get("ok") is True and demo.get("raw_photos") == 12 and demo.get("diptych_slides", 0) >= 1 and demo.get("dropped_photos", 0) >= 1):
            raise SystemExit(f"Demo assertions failed: {demo}")
        if not (demo_dir / "contact_sheet.html").is_file() or not (demo_dir / "album" / "manifest.json").is_file():
            raise SystemExit("Missing contact_sheet.html or manifest.json after demo")

        export_dir = scratch / "export" / "ambient_mix"
        delta_dir = scratch / "export" / "delta"
        sync_state = scratch / "export" / "sync_state.json"
        export_args = [
            ef_bin,
            "export",
            "--album-dir",
            str(demo_dir / "album"),
            "--export-dir",
            str(export_dir),
            "--delta-dir",
            str(delta_dir),
            "--sync-state",
            str(sync_state),
        ]
        exp1 = _run(export_args, env=env).stdout
        exp2 = _run([*export_args, "--mark-synced"], env=env).stdout
        (evidence / "export.txt").write_text(f"{exp1}--- mark-synced ---\n{exp2}", encoding="utf-8")

        exported_files = [p for p in export_dir.iterdir() if p.is_file()]
        if not exported_files or any(p.suffix.lower() != ".jpg" for p in exported_files):
            raise SystemExit(f"Export directory must contain only .jpg files: {exported_files}")
        remaining_delta = [p for p in delta_dir.iterdir() if p.is_file()] if delta_dir.is_dir() else []
        if remaining_delta:
            raise SystemExit(f"Delta directory not empty after --mark-synced: {remaining_delta}")

        server_summary = _probe_server(py_bin, scratch, evidence, env)

        _run(["ruff", "check", "echoframe", "tests", "scripts"], env=env)
        if not args.skip_pytest:
            _run(["uv", "run", "--no-sync", "pytest", "-q"], env=env, stdout_path=evidence / "pytest.txt", combine_stderr=True)

        print(json.dumps({"ok": True, "evidence_dir": str(evidence), "server": server_summary}))
        return 0
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())

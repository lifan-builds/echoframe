#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Verify required legal files and AGPL-3.0-only + ATTRIBUTION.md SPDX headers."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_LEGAL_FILES = (
    "LICENSE",
    "CLA.md",
    "ATTRIBUTION.md",
    "TRADEMARKS.md",
    "NOTICE",
)
SOURCE_SUFFIXES = {".py", ".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx"}
SPDX_MARKER = "SPDX-License-Identifier: AGPL-3.0-only"
ATTRIBUTION_MARKER = "ATTRIBUTION.md"


def tracked_source_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    paths: list[Path] = []
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        rel = Path(raw.decode("utf-8"))
        if rel.suffix in SOURCE_SUFFIXES and (ROOT / rel).is_file():
            paths.append(rel)
    return paths


def main() -> int:
    errors: list[str] = []

    for rel in REQUIRED_LEGAL_FILES:
        path = ROOT / rel
        if not path.is_file() or path.stat().st_size == 0:
            errors.append(f"Missing or empty required legal file: {rel}")

    source_files = tracked_source_files()
    for rel in source_files:
        head = (ROOT / rel).read_text(encoding="utf-8")[:400]
        if SPDX_MARKER not in head:
            errors.append(f"Missing {SPDX_MARKER} header: {rel}")
        if ATTRIBUTION_MARKER not in head:
            errors.append(f"Missing Section 7 {ATTRIBUTION_MARKER} notice: {rel}")

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print(
        f"Legal check passed: {len(REQUIRED_LEGAL_FILES)} legal files and "
        f"{len(source_files)} tracked source files verified (AGPL-3.0-only + ATTRIBUTION.md)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
from pathlib import Path
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS ImageCaptureCore")
TESTS = Path(__file__).resolve().parent


@pytest.fixture(scope="module")
def bridge_harness(tmp_path_factory):
    build = tmp_path_factory.mktemp("swift-bridge")
    # Give the daemon's entry point a separate name so the test can drive its delegates.
    subprocess.run([
        "swiftc", "-enable-testing", "-module-name", "CameraBridge",
        "-emit-module", "-emit-module-path", "CameraBridge.swiftmodule", "-emit-object",
        "-Xfrontend", "-entry-point-function-name", "-Xfrontend", "bridgeMain",
        TESTS.parent / "swift/USBCameraBridge.swift", "-o", "CameraBridge.o",
    ], cwd=build, check=True)
    subprocess.run([
        "swiftc", "-I", ".", TESTS / "usb_camera_bridge.swift", "CameraBridge.o", "-o", "test-bridge",
    ], cwd=build, check=True)
    return build / "test-bridge"


@pytest.mark.parametrize("scenario", ["catalog", "reconnect", "download"])
def test_usb_camera_session(bridge_harness, scenario, tmp_path):
    subprocess.run([bridge_harness, scenario], cwd=tmp_path, check=True, timeout=30)

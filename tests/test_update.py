# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
from __future__ import annotations

import io
import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from unittest import mock

import pytest

from echoframe import cli, update


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def _clear_disable_envs(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "ECHOFRAME_NO_UPDATE_CHECK",
        "NO_UPDATE_NOTIFIER",
        "CI",
        "PYTEST_CURRENT_TEST",
        "ECHOFRAME_VERSION_CHECK_URL",
    ):
        monkeypatch.delenv(var, raising=False)


def test_parse_version_tuple():
    assert update.parse_version_tuple("0.2.0") > update.parse_version_tuple("0.1.0")
    assert update.parse_version_tuple("1.2") == (1, 2, 0)
    assert update.parse_version_tuple("1.10.0") > update.parse_version_tuple("1.9.9")
    assert update.parse_version_tuple(None) == (0, 0, 0)
    assert update.parse_version_tuple("") == (0, 0, 0)


def test_parse_remote_version_payload_json_and_toml(monkeypatch: pytest.MonkeyPatch):
    pypi_json = json.dumps({"info": {"version": "0.4.2", "name": "echoframe"}})
    assert update._parse_remote_version_payload(pypi_json) == "0.4.2"

    manifest_json = json.dumps({"latest_version": "0.5.0"})
    assert update._parse_remote_version_payload(manifest_json) == "0.5.0"

    gh_release_json = json.dumps({"tag_name": "v0.7.3", "name": "v0.7.3"})
    assert update._parse_remote_version_payload(gh_release_json) == "0.7.3"

    pyproject = '[build-system]\nrequires = ["hatchling"]\n\n[project]\nname = "echoframe"\nversion = "0.6.1"\n'
    assert update._parse_remote_version_payload(pyproject) == "0.6.1"

    # Verify Python 3.10 regex fallback when tomllib is absent
    monkeypatch.setattr(update, "tomllib", None)
    assert update._parse_remote_version_payload(pyproject) == "0.6.1"
    assert update._parse_remote_version_payload("not valid {{{") is None
    assert update._parse_remote_version_payload("") is None


def test_is_update_check_disabled_flags(monkeypatch: pytest.MonkeyPatch):
    _clear_disable_envs(monkeypatch)
    assert update.is_update_check_disabled() is False

    for env_var in ("ECHOFRAME_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI"):
        monkeypatch.setenv(env_var, "1")
        assert update.is_update_check_disabled() is True
        monkeypatch.setenv(env_var, "0")
        assert update.is_update_check_disabled() is False
        monkeypatch.delenv(env_var)

    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_update.py::test_x")
    assert update.is_update_check_disabled() is True
    assert update.is_update_check_disabled(allow_in_tests=True) is False


def test_detect_install_kind_and_upgrade_commands(tmp_path: Path):
    git_repo = tmp_path / "repo"
    (git_repo / ".git").mkdir(parents=True)
    assert update.detect_install_kind(repo_dir=git_repo) == "git"
    assert update.format_upgrade_command(repo_dir=git_repo) == "echoframe update"

    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()

    uvx_mac = "/Users/alex/Library/Caches/uv/archive-v0/abc123/bin/python"
    uvx_linux = "/home/alex/.cache/uv/environments-v2/abc123/bin/python"
    uvx_win = r"C:\Users\alex\AppData\Local\uv\cache\archive-v0\abc123\Scripts\python.exe"
    for exe in (uvx_mac, uvx_linux, uvx_win):
        assert update.detect_install_kind(repo_dir=plain_dir, executable=exe) == "uvx"
        assert (
            update.format_upgrade_command(repo_dir=plain_dir, executable=exe)
            == f"uvx --refresh --from {update.GITHUB_INSTALL_SPEC} echoframe"
        )

    uv_tool_exe = "/Users/alex/.local/share/uv/tools/echoframe/bin/python"
    assert update.detect_install_kind(repo_dir=plain_dir, executable=uv_tool_exe) == "uv_tool"
    assert (
        update.format_upgrade_command(repo_dir=plain_dir, executable=uv_tool_exe)
        == f"uv tool install --upgrade --force {update.GITHUB_INSTALL_SPEC}"
    )

    pipx_exe = "/Users/alex/.local/pipx/venvs/echoframe/bin/python"
    assert update.detect_install_kind(repo_dir=plain_dir, executable=pipx_exe) == "pipx"
    assert (
        update.format_upgrade_command(repo_dir=plain_dir, executable=pipx_exe)
        == f"pipx install --force {update.GITHUB_INSTALL_SPEC}"
    )

    pip_exe = "/Users/alex/venv/bin/python3"
    assert update.detect_install_kind(repo_dir=plain_dir, executable=pip_exe) == "pip"
    assert (
        update.format_upgrade_command(repo_dir=plain_dir, executable=pip_exe)
        == f"pip install -U {update.GITHUB_INSTALL_SPEC}"
    )


def test_never_queries_third_party_pypi_echoframe_by_default(monkeypatch: pytest.MonkeyPatch):
    _clear_disable_envs(monkeypatch)
    urls = update._candidate_version_urls()
    assert urls == [update.RAW_PYPROJECT_URL, update.GITHUB_RELEASES_API_URL]
    assert all("pypi.org" not in u for u in urls)
    for kind in ("uvx", "uv_tool", "pipx", "pip"):
        cmd = update.format_upgrade_command(install_kind=kind)
        assert update.GITHUB_INSTALL_SPEC in cmd
        assert cmd not in {
            "uv tool upgrade echoframe",
            "pipx upgrade echoframe",
            "pip install -U echoframe",
            "uvx --refresh echoframe@latest",
        }


def test_cache_ttl_fallback_snooze_and_url_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _clear_disable_envs(monkeypatch)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    calls: list[tuple[str, float]] = []

    def fake_fetch(url: str, timeout: float) -> str | None:
        calls.append((url, timeout))
        if url == update.RAW_PYPROJECT_URL:
            return None  # force fallback to GitHub Releases API
        if url == update.GITHUB_RELEASES_API_URL:
            return json.dumps({"tag_name": "v0.2.0"})
        return None

    now = 1_700_000_000.0
    first = update.get_update_status(
        allow_in_tests=True,
        fetch_fn=fake_fetch,
        now_fn=lambda: now,
        current_version="0.1.0",
        install_kind="pip",
    )
    assert first.latest_version == "0.2.0"
    assert first.update_available is True
    assert first.should_notify is True
    assert first.upgrade_command == f"pip install -U {update.GITHUB_INSTALL_SPEC}"
    assert [c[0] for c in calls] == [update.RAW_PYPROJECT_URL, update.GITHUB_RELEASES_API_URL]
    assert all(c[1] == update.UPDATE_HTTP_TIMEOUT_SECONDS for c in calls)

    cache_file = tmp_path / ".cache" / "echoframe" / "update-check.json"
    assert cache_file.is_file()
    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved["latest_version"] == "0.2.0"

    # Within 12h TTL: no network call
    calls.clear()
    cached = update.get_update_status(
        allow_in_tests=True,
        fetch_fn=fake_fetch,
        now_fn=lambda: now + 3600.0,
        current_version="0.1.0",
        install_kind="pip",
    )
    assert calls == []
    assert cached.latest_version == "0.2.0"
    assert cached.should_notify is True

    # Mark notified -> snoozed for 24h for version 0.2.0
    update.mark_update_notified("0.2.0", now_fn=lambda: now + 3600.0)
    snoozed = update.get_update_status(
        allow_in_tests=True,
        fetch_fn=fake_fetch,
        now_fn=lambda: now + 3600.0 + 1000.0,
        current_version="0.1.0",
        install_kind="pip",
    )
    assert snoozed.update_available is True
    assert snoozed.should_notify is False

    # After 24h snooze window -> notify again
    after_snooze = update.get_update_status(
        allow_in_tests=True,
        fetch_fn=fake_fetch,
        now_fn=lambda: now + 3600.0 + update.UPDATE_NOTIFY_SNOOZE_SECONDS + 1.0,
        current_version="0.1.0",
        install_kind="pip",
    )
    assert after_snooze.should_notify is True
    assert len(calls) == 2  # also past 12h TTL

    # New version via ECHOFRAME_VERSION_CHECK_URL notifies immediately even if 0.2.0 was just notified
    update.mark_update_notified("0.2.0", now_fn=lambda: now + 100_000.0)
    monkeypatch.setenv("ECHOFRAME_VERSION_CHECK_URL", "https://example.test/version.json")
    calls.clear()

    def override_fetch(url: str, timeout: float) -> str | None:
        calls.append((url, timeout))
        return json.dumps({"info": {"version": "0.3.0"}})

    newer = update.get_update_status(
        force_refresh=True,
        allow_in_tests=True,
        fetch_fn=override_fetch,
        now_fn=lambda: now + 100_010.0,
        current_version="0.1.0",
        install_kind="pip",
    )
    assert [c[0] for c in calls] == ["https://example.test/version.json"]
    assert newer.latest_version == "0.3.0"
    assert newer.should_notify is True


def test_failure_backoff_prevents_repeated_network_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _clear_disable_envs(monkeypatch)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    attempts = 0

    def always_fail(url: str, timeout: float) -> str | None:
        nonlocal attempts
        attempts += 1
        return None

    now = 1_700_000_000.0
    first = update.get_update_status(
        allow_in_tests=True,
        fetch_fn=always_fail,
        now_fn=lambda: now,
        current_version="0.1.0",
    )
    assert first.latest_version is None
    assert first.update_available is False
    assert attempts == 2

    # Within 30m backoff -> 0 new calls
    attempts = 0
    update.get_update_status(
        allow_in_tests=True,
        fetch_fn=always_fail,
        now_fn=lambda: now + 600.0,
        current_version="0.1.0",
    )
    assert attempts == 0

    # After 30m backoff -> retries
    update.get_update_status(
        allow_in_tests=True,
        fetch_fn=always_fail,
        now_fn=lambda: now + update.UPDATE_FAILURE_BACKOFF_SECONDS + 1.0,
        current_version="0.1.0",
    )
    assert attempts == 2


def test_fetch_url_text_uses_timeout_and_handles_errors():
    fake_resp = mock.MagicMock()
    fake_resp.status = 200
    fake_resp.read.return_value = b'{"info": {"version": "0.2.0"}}'
    fake_resp.__enter__.return_value = fake_resp
    fake_resp.__exit__.return_value = None

    with mock.patch("echoframe.update.urllib.request.urlopen", return_value=fake_resp) as open_mock:
        body = update._fetch_url_text(update.RAW_PYPROJECT_URL, timeout=1.5)
    assert body == '{"info": {"version": "0.2.0"}}'
    assert open_mock.call_args.kwargs["timeout"] == 1.5

    with mock.patch(
        "echoframe.update.urllib.request.urlopen",
        side_effect=urllib.error.URLError("offline"),
    ):
        assert update._fetch_url_text(update.RAW_PYPROJECT_URL, timeout=1.5) is None


def test_run_update_check_only_and_install_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _clear_disable_envs(monkeypatch)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    cache_path = update.get_update_check_cache_path()

    # check_only=True
    check_res = update.run_update(
        check_only=True,
        install_kind="pip",
        allow_in_tests=True,
        fetch_fn=lambda url, timeout: json.dumps({"tag_name": "v9.9.9"}),
    )
    assert check_res["ok"] is True
    assert check_res["check_only"] is True
    assert check_res["update_available"] is True
    assert check_res["latest_version"] == "9.9.9"
    assert check_res["upgrade_command"] == f"pip install -U {update.GITHUB_INSTALL_SPEC}"
    assert cache_path.is_file()

    # uvx returns clean manual_action_required and clears cache
    uvx_res = update.run_update(install_kind="uvx")
    assert uvx_res["ok"] is True
    assert uvx_res["manual_action_required"] is True
    assert uvx_res["upgrade_command"] == f"uvx --refresh --from {update.GITHUB_INSTALL_SPEC} echoframe"
    assert not cache_path.exists()

    # git install with uv available
    repo = tmp_path / "echoframe"
    (repo / ".git").mkdir(parents=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "echoframe"\nversion = "0.2.0"\n')
    update._write_update_cache_file(cache_path, {"latest_version": "0.2.0"})

    ran_cmds: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        ran_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="Already up to date.", stderr="")

    with (
        mock.patch(
            "echoframe.update.shutil.which",
            side_effect=lambda name: f"/usr/bin/{name}" if name in {"git", "uv"} else None,
        ),
        mock.patch("echoframe.update.subprocess.run", side_effect=fake_run),
    ):
        git_res = update.run_update(repo_dir=repo, install_kind="git")
    assert git_res["ok"] is True
    assert git_res["version"] == "0.2.0"
    assert ran_cmds == [
        ["/usr/bin/git", "-C", str(repo.resolve()), "pull", "--ff-only"],
        ["/usr/bin/uv", "--directory", str(repo.resolve()), "sync"],
    ]
    assert not cache_path.exists()

    # git install without uv falls back to pip install -e .
    ran_cmds.clear()
    with (
        mock.patch(
            "echoframe.update.shutil.which",
            side_effect=lambda name: "/usr/bin/git" if name == "git" else None,
        ),
        mock.patch("echoframe.update.subprocess.run", side_effect=fake_run),
    ):
        git_pip_res = update.run_update(repo_dir=repo, install_kind="git", executable="/py/python")
    assert git_pip_res["ok"] is True
    assert ran_cmds == [
        ["/usr/bin/git", "-C", str(repo.resolve()), "pull", "--ff-only"],
        ["/py/python", "-m", "pip", "install", "-e", str(repo.resolve())],
    ]

    # uv_tool upgrade
    ran_cmds.clear()
    with (
        mock.patch(
            "echoframe.update.shutil.which",
            side_effect=lambda name: "/usr/bin/uv" if name == "uv" else None,
        ),
        mock.patch("echoframe.update.subprocess.run", side_effect=fake_run),
    ):
        uv_tool_res = update.run_update(install_kind="uv_tool")
    assert uv_tool_res["ok"] is True
    assert ran_cmds == [["/usr/bin/uv", "tool", "install", "--upgrade", "--force", update.GITHUB_INSTALL_SPEC]]

    # pipx upgrade
    ran_cmds.clear()
    with (
        mock.patch(
            "echoframe.update.shutil.which",
            side_effect=lambda name: "/usr/bin/pipx" if name == "pipx" else None,
        ),
        mock.patch("echoframe.update.subprocess.run", side_effect=fake_run),
    ):
        pipx_res = update.run_update(install_kind="pipx")
    assert pipx_res["ok"] is True
    assert ran_cmds == [["/usr/bin/pipx", "install", "--force", update.GITHUB_INSTALL_SPEC]]

    # pip upgrade
    ran_cmds.clear()
    with mock.patch("echoframe.update.subprocess.run", side_effect=fake_run):
        pip_res = update.run_update(install_kind="pip", executable="/py/python")
    assert pip_res["ok"] is True
    assert ran_cmds == [["/py/python", "-m", "pip", "install", "-U", update.GITHUB_INSTALL_SPEC]]


def test_run_update_handles_git_pull_failure_without_clearing_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    cache_path = update.get_update_check_cache_path()
    update._write_update_cache_file(cache_path, {"latest_version": "0.2.0"})

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)

    with (
        mock.patch("echoframe.update.shutil.which", return_value="/usr/bin/git"),
        mock.patch(
            "echoframe.update.subprocess.run",
            return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="fatal: not possible to fast-forward"),
        ),
    ):
        res = update.run_update(repo_dir=repo, install_kind="git")
    assert res["ok"] is False
    assert "git pull --ff-only failed" in res["error"]
    assert len(res["steps"]) == 1
    assert cache_path.is_file()


def test_cli_update_subcommand_text_and_json(capsys: pytest.CaptureFixture[str]):
    fake_check = {
        "ok": True,
        "check_only": True,
        "current_version": "0.1.0",
        "latest_version": "0.2.0",
        "update_available": True,
        "should_notify": True,
        "install_kind": "pip",
        "upgrade_command": "pip install -U echoframe",
        "checked_at": "2026-12-01T00:00:00Z",
        "steps": [],
    }
    with mock.patch("echoframe.update.run_update", return_value=fake_check) as run_mock:
        code = cli.main(["update", "--check"])
    assert code == 0
    run_mock.assert_called_once_with(check_only=True)
    captured = capsys.readouterr()
    assert "Update available: echoframe v0.1.0 -> v0.2.0" in captured.out
    assert "pip install -U echoframe" in captured.out

    with mock.patch("echoframe.update.run_update", return_value=fake_check):
        code = cli.main(["update", "--check", "--json"])
    assert code == 0
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert parsed["latest_version"] == "0.2.0"
    assert captured.err == ""

    fake_fail = {"ok": False, "error": "network unreachable", "steps": []}
    with mock.patch("echoframe.update.run_update", return_value=fake_fail):
        code = cli.main(["update"])
    assert code == 1
    captured = capsys.readouterr()
    assert "Update failed: network unreachable" in captured.err


def test_cli_tty_notice_and_json_suppression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _clear_disable_envs(monkeypatch)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    now = 1_700_000_000.0
    cache_path = update.get_update_check_cache_path()
    update._write_update_cache_file(
        cache_path,
        {
            "checked_ts": now,
            "checked_at": "2026-12-01T00:00:00Z",
            "latest_version": "9.9.9",
            "failed_ts": 0.0,
        },
    )

    report = {
        "dns_server": "system",
        "ok": True,
        "probes": [
            {
                "host": "prod.na.jet.amazon",
                "role": "juno_ad",
                "status": "blocked",
                "answers": ["0.0.0.0"],
                "ok": True,
            }
        ],
    }

    # Interactive TTY run prints notice once to stderr and marks notified
    fake_out = io.StringIO()
    fake_err = _FakeTTY()
    with (
        mock.patch("echoframe.configure_alexa_ad_free.verify_dns_sinkhole", return_value=report),
        mock.patch("echoframe.update.time.time", return_value=now + 10.0),
        mock.patch.object(sys, "stdout", fake_out),
        mock.patch.object(sys, "stderr", fake_err),
    ):
        assert cli.main(["ad-check"]) == 0
    assert "Update available: echoframe v" in fake_err.getvalue()
    assert "9.9.9" in fake_err.getvalue()
    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert saved["last_notified_version"] == "9.9.9"

    # Second TTY run within 24h snooze window prints no notice
    fake_out2 = io.StringIO()
    fake_err2 = _FakeTTY()
    with (
        mock.patch("echoframe.configure_alexa_ad_free.verify_dns_sinkhole", return_value=report),
        mock.patch("echoframe.update.time.time", return_value=now + 60.0),
        mock.patch.object(sys, "stdout", fake_out2),
        mock.patch.object(sys, "stderr", fake_err2),
    ):
        assert cli.main(["ad-check"]) == 0
    assert fake_err2.getvalue() == ""

    # --json output never prints notice even when should_notify is true and stderr is TTY
    update._write_update_cache_file(
        cache_path,
        {
            "checked_ts": now,
            "checked_at": "2026-12-01T00:00:00Z",
            "latest_version": "9.9.9",
            "failed_ts": 0.0,
        },
    )
    json_out = io.StringIO()
    json_err = _FakeTTY()
    with (
        mock.patch("echoframe.configure_alexa_ad_free.verify_dns_sinkhole", return_value=report),
        mock.patch("echoframe.update.time.time", return_value=now + 10.0),
        mock.patch.object(sys, "stdout", json_out),
        mock.patch.object(sys, "stderr", json_err),
    ):
        assert cli.main(["ad-check", "--json"]) == 0
    assert json.loads(json_out.getvalue())["ok"] is True
    assert json_err.getvalue() == ""

    # Non-TTY stderr never prints notice
    non_tty_out = io.StringIO()
    non_tty_err = io.StringIO()
    with (
        mock.patch("echoframe.configure_alexa_ad_free.verify_dns_sinkhole", return_value=report),
        mock.patch("echoframe.update.time.time", return_value=now + 10.0),
        mock.patch.object(sys, "stdout", non_tty_out),
        mock.patch.object(sys, "stderr", non_tty_err),
    ):
        assert cli.main(["ad-check"]) == 0
    assert non_tty_err.getvalue() == ""

    # ECHOFRAME_NO_UPDATE_CHECK=1 suppresses TTY notice even when cache has an update
    monkeypatch.setenv("ECHOFRAME_NO_UPDATE_CHECK", "1")
    disabled_out = io.StringIO()
    disabled_err = _FakeTTY()
    with (
        mock.patch("echoframe.configure_alexa_ad_free.verify_dns_sinkhole", return_value=report),
        mock.patch("echoframe.update.time.time", return_value=now + 10.0),
        mock.patch.object(sys, "stdout", disabled_out),
        mock.patch.object(sys, "stderr", disabled_err),
    ):
        assert cli.main(["ad-check"]) == 0
    assert disabled_err.getvalue() == ""

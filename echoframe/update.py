# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Cached version check, install-kind detection, and self-update helpers for EchoFrame."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version as dist_version
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

PACKAGE_NAME = "echoframe"
GITHUB_REPO = "lifan-builds/echoframe"
GITHUB_INSTALL_SPEC = f"git+https://github.com/{GITHUB_REPO}"
RAW_PYPROJECT_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/pyproject.toml"
GITHUB_RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
# Bare 'echoframe' on PyPI belongs to an unrelated third-party package; keep unset until an owned PyPI name is configured.
PYPI_PACKAGE_NAME: str | None = None

UPDATE_CHECK_TTL_SECONDS: float = 43200.0
UPDATE_FAILURE_BACKOFF_SECONDS: float = 1800.0
UPDATE_NOTIFY_SNOOZE_SECONDS: float = 86400.0
UPDATE_HTTP_TIMEOUT_SECONDS: float = 1.5

REPO_ROOT: Path = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class UpdateStatus:
    current_version: str
    checked_at: str | None = None
    latest_version: str | None = None
    update_available: bool = False
    should_notify: bool = False
    install_kind: str = "pip"
    upgrade_command: str = f"pip install -U {GITHUB_INSTALL_SPEC}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_version_tuple(raw: str | None) -> tuple[int, ...]:
    if not raw:
        return (0, 0, 0)
    nums = [int(x) for x in re.findall(r"\d+", raw)]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _parse_pyproject_version_regex(text: str) -> str | None:
    in_project = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            in_project = line == "[project]"
            continue
        if in_project:
            match = re.match(r'^version\s*=\s*["\']([^"\']+)["\']$', line)
            if match:
                return match.group(1).strip() or None
    return None


def _parse_remote_version_payload(text: str) -> str | None:
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        info = data.get("info")
        if isinstance(info, dict):
            ver = str(info.get("version") or "").strip()
            if ver:
                return ver
        ver = str(data.get("latest_version") or data.get("version") or "").strip()
        if ver:
            return ver
        tag = str(data.get("tag_name") or "").strip().lstrip("vV")
        return tag or None

    if tomllib is not None:
        try:
            parsed = tomllib.loads(stripped)
        except ValueError:
            return None
        proj = parsed.get("project") if isinstance(parsed, dict) else None
        if not isinstance(proj, dict):
            return None
        ver = str(proj.get("version") or "").strip()
        return ver or None

    return _parse_pyproject_version_regex(stripped)


def _read_pyproject_version(root: Path) -> str | None:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return None
    try:
        return _parse_remote_version_payload(pyproject.read_text(encoding="utf-8"))
    except OSError:
        return None


def get_current_version(repo_dir: Path | None = None) -> str:
    try:
        return dist_version(PACKAGE_NAME)
    except PackageNotFoundError:
        pass
    local_ver = _read_pyproject_version((repo_dir or REPO_ROOT).resolve())
    return local_ver or "0.0.0"


def get_update_check_cache_path() -> Path:
    return Path.home() / ".cache" / "echoframe" / "update-check.json"


def _truthy_env(name: str) -> bool:
    val = os.environ.get(name, "").strip().lower()
    return val not in {"", "0", "false", "no", "off"}


def is_update_check_disabled(*, allow_in_tests: bool = False) -> bool:
    if (
        _truthy_env("ECHOFRAME_NO_UPDATE_CHECK")
        or _truthy_env("NO_UPDATE_NOTIFIER")
        or _truthy_env("CI")
    ):
        return True
    return not allow_in_tests and bool(os.environ.get("PYTEST_CURRENT_TEST"))


def detect_install_kind(
    repo_dir: Path | None = None,
    *,
    executable: str | None = None,
) -> str:
    if repo_dir is not None:
        if (repo_dir.resolve() / ".git").exists():
            return "git"
    elif executable is None:
        if (REPO_ROOT / ".git").exists() and (REPO_ROOT / "pyproject.toml").is_file():
            return "git"

    candidates = [executable] if executable is not None else [sys.executable, sys.prefix]
    for raw_path in candidates:
        if not raw_path:
            continue
        norm = raw_path.replace("\\", "/").lower()
        if (
            ("/uv/" in norm and ("/archive-v" in norm or "/environments-v" in norm))
            or "/uv/cache/" in norm
            or "/caches/uv/" in norm
            or "/cache/uv/" in norm
        ):
            return "uvx"
        if "/uv/tools/" in norm:
            return "uv_tool"
        if "/pipx/venvs/" in norm:
            return "pipx"
    return "pip"


def _install_spec() -> str:
    return PYPI_PACKAGE_NAME or GITHUB_INSTALL_SPEC


def format_upgrade_command(
    repo_dir: Path | None = None,
    *,
    install_kind: str | None = None,
    executable: str | None = None,
) -> str:
    kind = install_kind or detect_install_kind(repo_dir, executable=executable)
    spec = _install_spec()
    if kind == "uvx":
        if PYPI_PACKAGE_NAME:
            return f"uvx --refresh {PYPI_PACKAGE_NAME}@latest"
        return f"uvx --refresh --from {GITHUB_INSTALL_SPEC} {PACKAGE_NAME}"
    if kind == "uv_tool":
        if PYPI_PACKAGE_NAME:
            return f"uv tool upgrade {PYPI_PACKAGE_NAME}"
        return f"uv tool install --upgrade --force {GITHUB_INSTALL_SPEC}"
    if kind == "pipx":
        if PYPI_PACKAGE_NAME:
            return f"pipx upgrade {PYPI_PACKAGE_NAME}"
        return f"pipx install --force {GITHUB_INSTALL_SPEC}"
    if kind == "git":
        return "echoframe update"
    return f"pip install -U {spec}"


def _candidate_version_urls() -> list[str]:
    override = os.environ.get("ECHOFRAME_VERSION_CHECK_URL", "").strip()
    if override:
        return [override]
    urls = [RAW_PYPROJECT_URL, GITHUB_RELEASES_API_URL]
    if PYPI_PACKAGE_NAME:
        urls.append(f"https://pypi.org/pypi/{PYPI_PACKAGE_NAME}/json")
    return urls


def _read_update_cache_file(cache_path: Path) -> dict[str, Any]:
    if not cache_path.is_file():
        return {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_update_cache_file(cache_path: Path, data: dict[str, Any]) -> None:
    tmp_path: Path | None = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=cache_path.parent, delete=False, encoding="utf-8"
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.write("\n")
        tmp_path.replace(cache_path)
    except OSError:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _fetch_url_text(url: str, timeout: float = UPDATE_HTTP_TIMEOUT_SECONDS) -> str | None:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"echoframe/{get_current_version()}",
            "Accept": "application/json, text/plain;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status >= 400:
                return None
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def _build_update_status_from_cache(
    cache_data: dict[str, Any],
    *,
    current_version: str,
    repo_dir: Path | None,
    install_kind: str | None,
    executable: str | None,
    now_ts: float,
) -> UpdateStatus:
    kind = install_kind or detect_install_kind(repo_dir, executable=executable)
    upgrade_cmd = format_upgrade_command(repo_dir, install_kind=kind, executable=executable)
    latest_ver = str(cache_data.get("latest_version") or "").strip() or None
    checked_at = str(cache_data.get("checked_at") or "").strip() or None

    update_available = bool(
        latest_ver and parse_version_tuple(latest_ver) > parse_version_tuple(current_version)
    )

    last_notified_ver = str(cache_data.get("last_notified_version") or "").strip()
    last_notified_ts = float(cache_data.get("last_notified_ts") or 0.0)
    if update_available and latest_ver:
        should_notify = (
            last_notified_ver != latest_ver
            or (now_ts - last_notified_ts) >= UPDATE_NOTIFY_SNOOZE_SECONDS
        )
    else:
        should_notify = False

    return UpdateStatus(
        current_version=current_version,
        checked_at=checked_at,
        latest_version=latest_ver,
        update_available=update_available,
        should_notify=should_notify,
        install_kind=kind,
        upgrade_command=upgrade_cmd,
    )


def get_update_status(
    *,
    repo_dir: Path | None = None,
    cached_only: bool = False,
    force_refresh: bool = False,
    allow_in_tests: bool = False,
    fetch_fn: Callable[[str, float], str | None] | None = None,
    now_fn: Callable[[], float] | None = None,
    current_version: str | None = None,
    install_kind: str | None = None,
    executable: str | None = None,
) -> UpdateStatus:
    """Return cached or freshly checked EchoFrame version status."""
    now_ts = (now_fn or time.time)()
    cur_ver = current_version or get_current_version(repo_dir)
    cache_path = get_update_check_cache_path()
    cached = _read_update_cache_file(cache_path)

    checked_ts = float(cached.get("checked_ts") or 0.0)
    failed_ts = float(cached.get("failed_ts") or 0.0)
    cache_fresh = checked_ts > 0 and (now_ts - checked_ts) < UPDATE_CHECK_TTL_SECONDS
    in_backoff = failed_ts > 0 and (now_ts - failed_ts) < UPDATE_FAILURE_BACKOFF_SECONDS

    if not force_refresh and (
        cached_only
        or is_update_check_disabled(allow_in_tests=allow_in_tests)
        or cache_fresh
        or in_backoff
    ):
        return _build_update_status_from_cache(
            cached,
            current_version=cur_ver,
            repo_dir=repo_dir,
            install_kind=install_kind,
            executable=executable,
            now_ts=now_ts,
        )

    fetcher = fetch_fn or _fetch_url_text
    fetched_version: str | None = None
    for url in _candidate_version_urls():
        text = fetcher(url, UPDATE_HTTP_TIMEOUT_SECONDS)
        if not text:
            continue
        parsed = _parse_remote_version_payload(text)
        if parsed:
            fetched_version = parsed
            break

    if fetched_version is not None:
        iso_now = datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        updated_cache = {
            **cached,
            "checked_ts": now_ts,
            "checked_at": iso_now,
            "failed_ts": 0.0,
            "latest_version": fetched_version,
        }
        _write_update_cache_file(cache_path, updated_cache)
        return _build_update_status_from_cache(
            updated_cache,
            current_version=cur_ver,
            repo_dir=repo_dir,
            install_kind=install_kind,
            executable=executable,
            now_ts=now_ts,
        )

    _write_update_cache_file(cache_path, {**cached, "failed_ts": now_ts})
    return _build_update_status_from_cache(
        cached,
        current_version=cur_ver,
        repo_dir=repo_dir,
        install_kind=install_kind,
        executable=executable,
        now_ts=now_ts,
    )


def mark_update_notified(
    latest_version: str,
    *,
    now_fn: Callable[[], float] | None = None,
) -> None:
    cache_path = get_update_check_cache_path()
    cached = _read_update_cache_file(cache_path)
    cached["last_notified_version"] = latest_version
    cached["last_notified_ts"] = (now_fn or time.time)()
    _write_update_cache_file(cache_path, cached)


def clear_update_check_cache() -> None:
    get_update_check_cache_path().unlink(missing_ok=True)


def _run_step(step: str, cmd: list[str], *, timeout: int = 300) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "step": step,
            "command": cmd,
            "ok": False,
            "stdout": "",
            "stderr": str(exc)[-400:],
        }
    return {
        "step": step,
        "command": cmd,
        "ok": proc.returncode == 0,
        "stdout": proc.stdout.strip()[-400:],
        "stderr": proc.stderr.strip()[-400:],
    }


def run_update(
    *,
    check_only: bool = False,
    repo_dir: Path | None = None,
    install_kind: str | None = None,
    executable: str | None = None,
    allow_in_tests: bool = False,
    fetch_fn: Callable[[str, float], str | None] | None = None,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Check for updates or upgrade EchoFrame using the command matching its install kind."""
    kind = install_kind or detect_install_kind(repo_dir, executable=executable)
    upgrade_cmd = format_upgrade_command(repo_dir, install_kind=kind, executable=executable)

    if check_only:
        status = get_update_status(
            repo_dir=repo_dir,
            force_refresh=True,
            allow_in_tests=allow_in_tests,
            fetch_fn=fetch_fn,
            now_fn=now_fn,
            install_kind=kind,
            executable=executable,
        )
        ok = status.latest_version is not None
        payload: dict[str, Any] = {
            "ok": ok,
            "check_only": True,
            **status.to_dict(),
            "steps": [],
        }
        if not ok:
            payload["error"] = "Failed to check for updates from GitHub."
        return payload

    cur_ver = get_current_version(repo_dir)
    steps: list[dict[str, Any]] = []

    if kind == "uvx":
        clear_update_check_cache()
        return {
            "ok": True,
            "check_only": False,
            "updated": False,
            "manual_action_required": True,
            "install_kind": "uvx",
            "current_version": cur_ver,
            "upgrade_command": upgrade_cmd,
            "message": f"Ephemeral uvx install detected. Run `{upgrade_cmd}` to launch the latest version.",
            "steps": steps,
        }

    if kind == "git":
        root = (repo_dir or REPO_ROOT).resolve()
        git_exe = shutil.which("git")
        if not git_exe:
            return {
                "ok": False,
                "check_only": False,
                "install_kind": "git",
                "repo_dir": str(root),
                "current_version": cur_ver,
                "upgrade_command": upgrade_cmd,
                "steps": steps,
                "error": "git executable not found in PATH.",
            }

        pull_step = _run_step("git_pull", [git_exe, "-C", str(root), "pull", "--ff-only"], timeout=120)
        steps.append(pull_step)
        if not pull_step["ok"]:
            return {
                "ok": False,
                "check_only": False,
                "install_kind": "git",
                "repo_dir": str(root),
                "current_version": cur_ver,
                "upgrade_command": upgrade_cmd,
                "steps": steps,
                "error": "git pull --ff-only failed; commit or stash local edits and retry.",
            }

        uv_exe = shutil.which("uv")
        if uv_exe:
            sync_step = _run_step("uv_sync", [uv_exe, "--directory", str(root), "sync"], timeout=300)
        else:
            py_exe = executable or sys.executable
            sync_step = _run_step(
                "pip_install_editable",
                [py_exe, "-m", "pip", "install", "-e", str(root)],
                timeout=300,
            )
        steps.append(sync_step)
        if not sync_step["ok"]:
            return {
                "ok": False,
                "check_only": False,
                "install_kind": "git",
                "repo_dir": str(root),
                "current_version": cur_ver,
                "upgrade_command": upgrade_cmd,
                "steps": steps,
                "error": f"{sync_step['step']} failed: {sync_step['stderr'] or 'see command output'}",
            }

        clear_update_check_cache()
        new_ver = _read_pyproject_version(root) or get_current_version(root)
        return {
            "ok": True,
            "check_only": False,
            "updated": True,
            "install_kind": "git",
            "repo_dir": str(root),
            "current_version": cur_ver,
            "version": new_ver,
            "upgrade_command": upgrade_cmd,
            "steps": steps,
        }

    if kind == "uv_tool":
        uv_exe = shutil.which("uv")
        if not uv_exe:
            return {
                "ok": False,
                "check_only": False,
                "install_kind": "uv_tool",
                "current_version": cur_ver,
                "upgrade_command": upgrade_cmd,
                "steps": steps,
                "error": "uv executable not found in PATH.",
            }
        uv_cmd = (
            [uv_exe, "tool", "upgrade", PYPI_PACKAGE_NAME]
            if PYPI_PACKAGE_NAME
            else [uv_exe, "tool", "install", "--upgrade", "--force", GITHUB_INSTALL_SPEC]
        )
        step = _run_step("uv_tool_upgrade", uv_cmd, timeout=300)
        steps.append(step)
    elif kind == "pipx":
        pipx_exe = shutil.which("pipx")
        if not pipx_exe:
            return {
                "ok": False,
                "check_only": False,
                "install_kind": "pipx",
                "current_version": cur_ver,
                "upgrade_command": upgrade_cmd,
                "steps": steps,
                "error": "pipx executable not found in PATH.",
            }
        pipx_cmd = (
            [pipx_exe, "upgrade", PYPI_PACKAGE_NAME]
            if PYPI_PACKAGE_NAME
            else [pipx_exe, "install", "--force", GITHUB_INSTALL_SPEC]
        )
        step = _run_step("pipx_upgrade", pipx_cmd, timeout=300)
        steps.append(step)
    else:
        py_exe = executable or sys.executable
        step = _run_step("pip_upgrade", [py_exe, "-m", "pip", "install", "-U", _install_spec()], timeout=300)
        steps.append(step)

    if not step["ok"]:
        return {
            "ok": False,
            "check_only": False,
            "install_kind": kind,
            "current_version": cur_ver,
            "upgrade_command": upgrade_cmd,
            "steps": steps,
            "error": f"{step['step']} failed: {step['stderr'] or 'see command output'}",
        }

    clear_update_check_cache()
    return {
        "ok": True,
        "check_only": False,
        "updated": True,
        "install_kind": kind,
        "current_version": cur_ver,
        "version": get_current_version(repo_dir),
        "upgrade_command": upgrade_cmd,
        "steps": steps,
    }

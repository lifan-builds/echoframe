# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Cached version check, install-kind detection, and self-update helpers for EchoFrame."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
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
AUTO_UPDATE_RETRY_COOLDOWN_SECONDS: float = 21600.0
AUTO_UPDATE_LOCK_STALE_SECONDS: float = 900.0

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
    auto_update_enabled: bool = False
    auto_updated_to: str | None = None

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


def get_auto_update_lock_path() -> Path:
    return get_update_check_cache_path().parent / "auto-update.lock"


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


def is_auto_update_disabled(*, allow_in_tests: bool = False) -> bool:
    return (
        is_update_check_disabled(allow_in_tests=allow_in_tests)
        or _truthy_env("ECHOFRAME_NO_AUTO_UPDATE")
        or _truthy_env("DISABLE_AUTOUPDATER")
    )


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
        if (
            "/opt/homebrew/" in norm
            or "/usr/local/cellar/" in norm
            or "linuxbrew" in norm
        ):
            return "homebrew"
    return "pip"


def _install_spec() -> str:
    return PYPI_PACKAGE_NAME or GITHUB_INSTALL_SPEC


def _pip_writable_targets(executable: str | None = None) -> list[Path]:
    targets: list[Path] = []
    if executable is None:
        purelib = sysconfig.get_paths().get("purelib")
        if purelib:
            targets.append(Path(purelib))
        if sys.prefix:
            targets.append(Path(sys.prefix))
    else:
        exe_path = Path(executable)
        bin_dir = exe_path.parent
        prefix = bin_dir.parent if bin_dir.name.lower() in {"bin", "scripts"} else bin_dir
        for sp in (
            *sorted(prefix.glob("lib/python*/site-packages")),
            prefix / "Lib" / "site-packages",
        ):
            if sp.exists():
                targets.append(sp)
        targets.append(prefix)
    return targets


def _is_pip_prefix_writable(executable: str | None = None) -> bool:
    targets = _pip_writable_targets(executable)
    if not targets:
        return False
    existing = [p for p in targets if p.exists()]
    if existing:
        return all(os.access(p, os.W_OK) for p in existing)
    probe = targets[0]
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return probe.exists() and os.access(probe, os.W_OK)


def _is_auto_updatable_install(
    *,
    repo_dir: Path | None = None,
    install_kind: str | None = None,
    executable: str | None = None,
) -> bool:
    kind = install_kind or detect_install_kind(repo_dir, executable=executable)
    if kind in {"uvx", "uv_tool", "pipx"}:
        return True
    if kind == "pip":
        return _is_pip_prefix_writable(executable)
    return False


def can_auto_update(
    *,
    repo_dir: Path | None = None,
    install_kind: str | None = None,
    executable: str | None = None,
    allow_in_tests: bool = False,
) -> bool:
    if is_auto_update_disabled(allow_in_tests=allow_in_tests):
        return False
    return _is_auto_updatable_install(
        repo_dir=repo_dir,
        install_kind=install_kind,
        executable=executable,
    )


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
    if kind == "homebrew":
        return f"brew upgrade {PACKAGE_NAME}"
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
    allow_in_tests: bool = False,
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

    raw_auto_updated = str(cache_data.get("auto_updated_to") or "").strip() or None
    auto_updated_to = (
        raw_auto_updated
        if raw_auto_updated
        and parse_version_tuple(raw_auto_updated) > parse_version_tuple(current_version)
        else None
    )
    auto_update_enabled = can_auto_update(
        repo_dir=repo_dir,
        install_kind=kind,
        executable=executable,
        allow_in_tests=allow_in_tests,
    )

    return UpdateStatus(
        current_version=current_version,
        checked_at=checked_at,
        latest_version=latest_ver,
        update_available=update_available,
        should_notify=should_notify,
        install_kind=kind,
        upgrade_command=upgrade_cmd,
        auto_update_enabled=auto_update_enabled,
        auto_updated_to=auto_updated_to,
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
            allow_in_tests=allow_in_tests,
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
            allow_in_tests=allow_in_tests,
        )

    _write_update_cache_file(cache_path, {**cached, "failed_ts": now_ts})
    return _build_update_status_from_cache(
        cached,
        current_version=cur_ver,
        repo_dir=repo_dir,
        install_kind=install_kind,
        executable=executable,
        now_ts=now_ts,
        allow_in_tests=allow_in_tests,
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


def _background_child_env() -> dict[str, str]:
    return {
        **os.environ,
        "ECHOFRAME_NO_AUTO_UPDATE": "1",
        "ECHOFRAME_NO_UPDATE_CHECK": "1",
        "DISABLE_AUTOUPDATER": "1",
    }


def _is_lock_stale(lock_path: Path, now_ts: float) -> bool:
    try:
        mtime = lock_path.stat().st_mtime
    except OSError:
        return False
    return (now_ts - mtime) >= AUTO_UPDATE_LOCK_STALE_SECONDS


def _is_auto_update_lock_active(now_ts: float) -> bool:
    lock_path = get_auto_update_lock_path()
    if not lock_path.exists():
        return False
    return not _is_lock_stale(lock_path, now_ts)


def _acquire_auto_update_lock(*, now_ts: float, use_custom_mtime: bool = False) -> bool:
    lock_path = get_auto_update_lock_path()
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False

    for attempt in range(2):
        try:
            fd = os.open(
                str(lock_path),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
        except FileExistsError:
            if attempt == 0 and _is_lock_stale(lock_path, now_ts):
                try:
                    lock_path.unlink(missing_ok=True)
                except OSError:
                    return False
                continue
            return False
        except OSError:
            return False
        try:
            payload = json.dumps({"pid": os.getpid(), "ts": now_ts}).encode("utf-8")
            os.write(fd, payload)
        except OSError:
            pass
        finally:
            os.close(fd)
        if use_custom_mtime:
            try:
                os.utime(lock_path, (now_ts, now_ts))
            except OSError:
                pass
        return True
    return False


def _release_auto_update_lock() -> None:
    try:
        get_auto_update_lock_path().unlink(missing_ok=True)
    except OSError:
        pass


def _build_package_upgrade_step(
    kind: str,
    *,
    executable: str | None = None,
    quiet_pip: bool = False,
) -> tuple[str, list[str] | None, str | None]:
    spec = _install_spec()
    if kind == "uvx":
        uvx_exe = shutil.which("uvx")
        if not uvx_exe:
            return ("uvx_refresh", None, "uvx executable not found in PATH.")
        refresh_pkg = PYPI_PACKAGE_NAME or PACKAGE_NAME
        return (
            "uvx_refresh",
            [uvx_exe, "--refresh-package", refresh_pkg, "--from", spec, PACKAGE_NAME, "--version"],
            None,
        )
    if kind == "uv_tool":
        uv_exe = shutil.which("uv")
        if not uv_exe:
            return ("uv_tool_upgrade", None, "uv executable not found in PATH.")
        uv_cmd = (
            [uv_exe, "tool", "upgrade", PYPI_PACKAGE_NAME]
            if PYPI_PACKAGE_NAME
            else [uv_exe, "tool", "install", "--upgrade", "--force", spec]
        )
        return ("uv_tool_upgrade", uv_cmd, None)
    if kind == "pipx":
        pipx_exe = shutil.which("pipx")
        if not pipx_exe:
            return ("pipx_upgrade", None, "pipx executable not found in PATH.")
        pipx_cmd = (
            [pipx_exe, "upgrade", PYPI_PACKAGE_NAME]
            if PYPI_PACKAGE_NAME
            else [pipx_exe, "install", "--force", spec]
        )
        return ("pipx_upgrade", pipx_cmd, None)
    py_exe = executable or sys.executable
    pip_cmd = (
        [py_exe, "-m", "pip", "install", "--upgrade", "--quiet", spec]
        if quiet_pip
        else [py_exe, "-m", "pip", "install", "-U", spec]
    )
    return ("pip_upgrade", pip_cmd, None)


def _run_step(
    step: str,
    cmd: list[str],
    *,
    timeout: int = 300,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "check": False,
        "timeout": timeout,
    }
    if env is not None:
        run_kwargs["env"] = env
    try:
        proc = subprocess.run(cmd, **run_kwargs)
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


def maybe_trigger_auto_update(
    status: UpdateStatus | None = None,
    *,
    repo_dir: Path | None = None,
    install_kind: str | None = None,
    executable: str | None = None,
    allow_in_tests: bool = False,
    now_fn: Callable[[], float] | None = None,
) -> bool:
    """Spawn a detached background updater when an update is available and auto-update is allowed."""
    if is_auto_update_disabled(allow_in_tests=allow_in_tests):
        return False

    now_ts = (now_fn or time.time)()
    if status is None:
        status = get_update_status(
            repo_dir=repo_dir,
            cached_only=True,
            allow_in_tests=allow_in_tests,
            now_fn=lambda: now_ts,
            install_kind=install_kind,
            executable=executable,
        )

    if not status.update_available or not status.latest_version:
        return False

    kind = install_kind or status.install_kind or detect_install_kind(repo_dir, executable=executable)
    if not _is_auto_updatable_install(repo_dir=repo_dir, install_kind=kind, executable=executable):
        return False

    cache_path = get_update_check_cache_path()
    cached = _read_update_cache_file(cache_path)

    already_updated = str(cached.get("auto_updated_to") or "").strip()
    if already_updated and parse_version_tuple(already_updated) >= parse_version_tuple(status.latest_version):
        return False

    attempted_ver = str(cached.get("auto_update_attempted_version") or "").strip()
    attempted_ts = float(cached.get("auto_update_attempted_ts") or 0.0)
    if (
        attempted_ver == status.latest_version
        and attempted_ts > 0
        and (now_ts - attempted_ts) < AUTO_UPDATE_RETRY_COOLDOWN_SECONDS
    ):
        return False

    if _is_auto_update_lock_active(now_ts):
        return False

    updated_cache = {
        **cached,
        "latest_version": cached.get("latest_version") or status.latest_version,
        "auto_update_attempted_version": status.latest_version,
        "auto_update_attempted_ts": now_ts,
    }
    updated_cache.pop("auto_update_error", None)
    _write_update_cache_file(cache_path, updated_cache)

    py_exe = executable or sys.executable
    cmd = [py_exe, "-m", "echoframe.update", "--background-apply"]
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": _background_child_env(),
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        )
    else:
        popen_kwargs["start_new_session"] = True

    try:
        subprocess.Popen(cmd, **popen_kwargs)
    except OSError as exc:
        updated_cache["auto_update_error"] = str(exc)[:200]
        _write_update_cache_file(cache_path, updated_cache)
        return False
    return True


def run_background_auto_update(
    *,
    repo_dir: Path | None = None,
    install_kind: str | None = None,
    executable: str | None = None,
    target_version: str | None = None,
    current_version: str | None = None,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Apply a pending background auto-update under an exclusive lockfile."""
    now_ts = (now_fn or time.time)()
    kind = install_kind or detect_install_kind(repo_dir, executable=executable)
    if not _is_auto_updatable_install(repo_dir=repo_dir, install_kind=kind, executable=executable):
        return {
            "ok": False,
            "skipped": True,
            "reason": f"unsupported_install_kind:{kind}",
            "install_kind": kind,
        }

    cache_path = get_update_check_cache_path()
    cached = _read_update_cache_file(cache_path)
    latest_ver = target_version or str(cached.get("latest_version") or "").strip() or None
    cur_ver = current_version or get_current_version(repo_dir)
    if not latest_ver or parse_version_tuple(latest_ver) <= parse_version_tuple(cur_ver):
        return {
            "ok": True,
            "skipped": True,
            "reason": "up_to_date",
            "install_kind": kind,
        }

    if not _acquire_auto_update_lock(now_ts=now_ts, use_custom_mtime=now_fn is not None):
        return {
            "ok": False,
            "skipped": True,
            "reason": "locked",
            "install_kind": kind,
        }

    try:
        cached = _read_update_cache_file(cache_path)
        already_updated = str(cached.get("auto_updated_to") or "").strip()
        if already_updated and parse_version_tuple(already_updated) >= parse_version_tuple(latest_ver):
            return {
                "ok": True,
                "skipped": True,
                "reason": "already_updated",
                "install_kind": kind,
                "auto_updated_to": already_updated,
            }

        cached["auto_update_attempted_version"] = latest_ver
        cached["auto_update_attempted_ts"] = now_ts
        _write_update_cache_file(cache_path, cached)

        step_name, cmd, err = _build_package_upgrade_step(
            kind,
            executable=executable,
            quiet_pip=True,
        )
        if err or cmd is None:
            cached = _read_update_cache_file(cache_path)
            cached["auto_update_attempted_version"] = latest_ver
            cached["auto_update_attempted_ts"] = now_ts
            cached["auto_update_error"] = (err or "upgrade command unavailable")[:200]
            _write_update_cache_file(cache_path, cached)
            return {
                "ok": False,
                "updated": False,
                "install_kind": kind,
                "error": cached["auto_update_error"],
            }

        step = _run_step(step_name, cmd, timeout=300, env=_background_child_env())
        cached = _read_update_cache_file(cache_path)
        cached["auto_update_attempted_version"] = latest_ver
        cached["auto_update_attempted_ts"] = now_ts
        if step["ok"]:
            cached["auto_updated_to"] = latest_ver
            cached.pop("auto_update_error", None)
            _write_update_cache_file(cache_path, cached)
            return {
                "ok": True,
                "updated": True,
                "install_kind": kind,
                "auto_updated_to": latest_ver,
                "step": step,
            }

        short_err = (step["stderr"] or step["stdout"] or f"{step_name} failed").strip()[:200]
        cached["auto_update_error"] = short_err
        _write_update_cache_file(cache_path, cached)
        return {
            "ok": False,
            "updated": False,
            "install_kind": kind,
            "error": short_err,
            "step": step,
        }
    finally:
        _release_auto_update_lock()


def _parse_version_from_cli_output(text: str) -> str | None:
    match = re.search(r"echoframe\s+v?(\d+(?:\.\d+)+)", text or "", flags=re.IGNORECASE)
    return match.group(1) if match else None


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

    if kind == "homebrew":
        return {
            "ok": True,
            "check_only": False,
            "updated": False,
            "manual_action_required": True,
            "install_kind": "homebrew",
            "current_version": cur_ver,
            "upgrade_command": upgrade_cmd,
            "message": f"Homebrew install detected. Run `{upgrade_cmd}` to upgrade.",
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

    step_name, cmd, err = _build_package_upgrade_step(
        kind,
        executable=executable,
        quiet_pip=False,
    )
    if err or cmd is None:
        return {
            "ok": False,
            "check_only": False,
            "install_kind": kind,
            "current_version": cur_ver,
            "upgrade_command": upgrade_cmd,
            "steps": steps,
            "error": err or "upgrade command unavailable",
        }
    step = _run_step(step_name, cmd, timeout=300)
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
    new_ver = (
        _parse_version_from_cli_output(step["stdout"]) if kind == "uvx" else None
    ) or get_current_version(repo_dir)
    return {
        "ok": True,
        "check_only": False,
        "updated": True,
        "install_kind": kind,
        "current_version": cur_ver,
        "version": new_ver,
        "upgrade_command": upgrade_cmd,
        "steps": steps,
    }


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m echoframe.update")
    parser.add_argument(
        "--background-apply",
        action="store_true",
        help="Apply a pending background auto-update under an exclusive lock.",
    )
    args = parser.parse_args(argv)
    if args.background_apply:
        res = run_background_auto_update()
        return 0 if res.get("ok") else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())

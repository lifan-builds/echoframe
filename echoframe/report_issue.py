# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""Local sanitized issue draft builder, GitHub Issue URL generator, and opt-in `gh` submitter.

Zero cloud phone-home: draft mode is 100% offline. Sensitive content is hard-rejected
at the single validation boundary rather than silently stripped and submitted.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from echoframe.update import GITHUB_REPO, detect_install_kind, get_current_version

GITHUB_ISSUES_NEW_URL = f"https://github.com/{GITHUB_REPO}/issues/new"
VALID_CATEGORIES: Tuple[str, ...] = (
    "bug",
    "wrong_behavior",
    "missing_feature",
    "compatibility",
    "docs",
    "other",
)
TITLE_MIN_LEN = 3
TITLE_MAX_LEN = 160
DESCRIPTION_MIN_LEN = 10
DESCRIPTION_MAX_LEN = 4000
MAX_PAYLOAD_BYTES = 16 * 1024
MAX_ISSUE_URL_CHARS = 6000
URL_TRUNCATION_NOTICE = (
    "\n\n---\n"
    "*[Truncated to fit GitHub Issue URL limit; copy full markdown from CLI output.]*"
)

_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"

_SANITIZER_RULES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    (
        "api_key",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{35}|xox[baprs]-[A-Za-z0-9-]{10,})\b"
        ),
    ),
    (
        "github_token",
        re.compile(r"\b(?:gh[a-z]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    ),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\b"),
    ),
    (
        "auth_header",
        re.compile(r"(?i)\b(?:authorization\s*:\s*)?bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    ),
    (
        "cookie_header",
        re.compile(
            r"(?i)(?:(?:^|[\r\n])\s*(?:set-)?cookie\s*:\s*\S+|\bcookie\s*:\s*[A-Za-z0-9_.-]+\s*=\s*\S+)"
        ),
    ),
    (
        "profile_json",
        re.compile(
            r'(?i)"(?:openai_api_key|colab_api_key|amazon_album_id|amazon_album_title|'
            r"subject_name|subject_birth_date|family_channel_name|family_channel_description|"
            r"baby_repo|usb_originals_dir|usb_daemon_dir|"
            r'catalog_path|gateway_token|r2_token|cloudflare_api_token)"\s*:'
            r'|"(?:api_key|apiKey|access_token|refresh_token|secret_key|client_secret|password|passwd)"\s*:\s*"[^"]{4,}"'
            r"|\b(?:OPENAI_API_KEY|COLAB_API_KEY|AMAZON_ALBUM_ID|CLOUDFLARE_API_TOKEN|GITHUB_TOKEN|GH_TOKEN)"
            r'\s*=\s*["\']?(?!\s*(?:$|\$|your[_-]|xxx|<|\.\.\.))[^\s"\']{6,}'
        ),
    ),
    (
        "device_serial",
        re.compile(
            r'(?i)"?(?:deviceSerialNumber|serialNumber|deviceOwnerCustomerId|customerId|'
            r'device_serial|serial_number|dsn)"?\s*[:=]\s*"?[A-Z0-9][A-Z0-9-]{7,}'
        ),
    ),
    (
        "device_serial",
        re.compile(
            r"\bG(?:0[0-9A-Z]|2[0-9A-Z])(?=[0-9A-Z]*[A-Z])(?=[0-9A-Z]*\d)[0-9A-Z]{13}\b"
            r"|\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}\b"
        ),
    ),
    (
        "private_or_tv_ip",
        re.compile(
            r"(?i)(?:--tv-ip|\btv_ip\b)\s*[=:\s]\s*(?!0\.0\.0\.0\b|127\.0\.0\.1\b)"
            + rf"{_OCTET}\.{_OCTET}\.{_OCTET}\.{_OCTET}\b"
        ),
    ),
    (
        "private_or_tv_ip",
        re.compile(
            r"(?<![\d.])(?:"
            + rf"10\.{_OCTET}\.{_OCTET}\.{_OCTET}"
            + rf"|192\.168\.{_OCTET}\.{_OCTET}"
            + rf"|172\.(?:1[6-9]|2\d|3[01])\.{_OCTET}\.{_OCTET}"
            + rf"|169\.254\.{_OCTET}\.{_OCTET}"
            + r")(?![\d.])"
        ),
    ),
    ("mac_address", re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("ssn", re.compile(r"\b(?!000|666|9\d{2})\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
    (
        "phone_number",
        re.compile(
            r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\d)"
            r"|(?<!\w)\+[1-9]\d{0,2}[\s.-]\d{1,4}[\s.-]\d{3,4}[\s.-]\d{3,4}(?!\d)"
        ),
    ),
    (
        "home_path",
        re.compile(
            r"(?<![A-Za-z0-9_])/(?:Users|home)/[A-Za-z0-9._-]+"
            r"|(?<![A-Za-z0-9_])[A-Za-z]:[\\/]Users[\\/][A-Za-z0-9._-]+"
        ),
    ),
)

_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_HOME_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:/(?:Users|home)/[A-Za-z0-9._-]+|[A-Za-z]:[\\/]Users[\\/][A-Za-z0-9._-]+)"
)


class IssueValidationError(ValueError):
    """Raised when issue report input violates schema or sanitizer boundaries."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "validation_error",
        findings: Optional[Sequence[str]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.findings = list(findings) if findings else []


def _luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or len(set(digits)) == 1:
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        num = int(ch)
        if idx % 2 == 1:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    return total % 10 == 0


def _contains_card_number(text: str) -> bool:
    for match in _CARD_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"[ -]", "", match.group(0))
        if _luhn_valid(digits):
            return True
    return False


def scan_sensitive_content(text: str) -> List[str]:
    """Return sorted unique sanitizer rule names detected in `text` (never returns raw values)."""
    findings: set[str] = set()
    for rule_name, pattern in _SANITIZER_RULES:
        if pattern.search(text):
            findings.add(rule_name)
    if _contains_card_number(text):
        findings.add("card_number")
    return sorted(findings)


def sanitize_home_paths(text: str, *, home: Optional[Path] = None) -> str:
    """Replace user home directory prefixes in diagnostic strings with `~`."""
    out = text
    raw_home = home or Path.home()
    for candidate in (str(raw_home), str(raw_home.resolve())):
        if candidate and candidate not in {"/", "\\"}:
            out = out.replace(candidate, "~")
            out = out.replace(candidate.replace("\\", "/"), "~")
    out = _HOME_PATH_RE.sub("~", out)
    return out


def collect_diagnostics(*, cwd: Optional[Path] = None, home: Optional[Path] = None) -> Dict[str, str]:
    """Collect a minimal, auto-sanitized version and OS summary."""
    current_cwd = cwd or Path.cwd()
    return {
        "echoframe_version": get_current_version(),
        "install_kind": detect_install_kind(),
        "python_version": platform.python_version(),
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "executable": sanitize_home_paths(sys.executable, home=home),
        "cwd": sanitize_home_paths(str(current_cwd), home=home),
    }


def _render_markdown(
    category: str,
    description: str,
    diagnostics: Optional[Dict[str, str]] = None,
) -> str:
    parts = [
        "### Category",
        f"`{category}`",
        "",
        "### Description",
        description,
    ]
    if diagnostics:
        parts.extend(
            [
                "",
                "### Diagnostics",
                f"- EchoFrame: `{diagnostics['echoframe_version']}` ({diagnostics['install_kind']})",
                f"- Python: `{diagnostics['python_version']}`",
                f"- OS: `{diagnostics['os']}`",
                f"- Executable: `{diagnostics['executable']}`",
                f"- Working directory: `{diagnostics['cwd']}`",
            ]
        )
    return "\n".join(parts)


def _encode_issue_url(title: str, body: str, labels: Sequence[str]) -> str:
    query = urlencode(
        [
            ("title", title),
            ("body", body),
            ("labels", ",".join(labels)),
        ],
        safe=",",
    )
    return f"{GITHUB_ISSUES_NEW_URL}?{query}"


def build_github_issue_url(
    title: str,
    body: str,
    labels: Sequence[str],
    *,
    max_chars: int = MAX_ISSUE_URL_CHARS,
) -> Tuple[str, bool]:
    """Build a pre-filled GitHub Issue URL capped at `max_chars` with a truncation notice."""
    full_url = _encode_issue_url(title, body, labels)
    if len(full_url) <= max_chars:
        return full_url, False

    lo, hi = 0, len(body)
    best_url: Optional[str] = None
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate_body = body[:mid].rstrip() + URL_TRUNCATION_NOTICE
        candidate_url = _encode_issue_url(title, candidate_body, labels)
        if len(candidate_url) <= max_chars:
            best_url = candidate_url
            lo = mid + 1
        else:
            hi = mid - 1

    if best_url is not None:
        return best_url, True

    fallback_url = _encode_issue_url(title, "", labels)
    return fallback_url[:max_chars], True


def build_issue_draft(
    *,
    category: str,
    title: str,
    description: str,
    include_diagnostics: bool = False,
    max_url_chars: int = MAX_ISSUE_URL_CHARS,
) -> Dict[str, Any]:
    """Validate and sanitize issue inputs at a single boundary and return a draft payload."""
    if category not in VALID_CATEGORIES:
        raise IssueValidationError(
            f"Invalid category {category!r}; expected one of: {', '.join(VALID_CATEGORIES)}.",
            code="invalid_category",
        )

    if "\n" in title or "\r" in title:
        raise IssueValidationError(
            "Title must be a single line without newline characters.",
            code="invalid_title",
        )
    clean_title = title.strip()
    if not (TITLE_MIN_LEN <= len(clean_title) <= TITLE_MAX_LEN):
        raise IssueValidationError(
            f"Title must be {TITLE_MIN_LEN}..{TITLE_MAX_LEN} characters (got {len(clean_title)}).",
            code="invalid_title",
        )

    clean_description = description.strip()
    if not (DESCRIPTION_MIN_LEN <= len(clean_description) <= DESCRIPTION_MAX_LEN):
        raise IssueValidationError(
            f"Description must be {DESCRIPTION_MIN_LEN}..{DESCRIPTION_MAX_LEN} characters "
            f"(got {len(clean_description)}).",
            code="invalid_description",
        )

    raw_bytes = len(clean_title.encode("utf-8")) + len(clean_description.encode("utf-8"))
    if raw_bytes > MAX_PAYLOAD_BYTES:
        raise IssueValidationError(
            f"Report payload exceeds maximum size of {MAX_PAYLOAD_BYTES} bytes.",
            code="payload_too_large",
        )

    diagnostics = collect_diagnostics() if include_diagnostics else None
    markdown = _render_markdown(category, clean_description, diagnostics)

    total_bytes = len(clean_title.encode("utf-8")) + len(markdown.encode("utf-8"))
    if total_bytes > MAX_PAYLOAD_BYTES:
        raise IssueValidationError(
            f"Rendered report payload exceeds maximum size of {MAX_PAYLOAD_BYTES} bytes.",
            code="payload_too_large",
        )

    findings = scan_sensitive_content(f"{clean_title}\n{markdown}")
    if findings:
        raise IssueValidationError(
            "Sensitive content detected ("
            + ", ".join(findings)
            + "). Remove secrets, PII, device identifiers, and raw home paths before retrying; "
            "echoframe never silently strips and submits user data.",
            code="sensitive_content_detected",
            findings=findings,
        )

    labels = ["agent-report", category]
    github_issue_url, url_truncated = build_github_issue_url(
        clean_title,
        markdown,
        labels,
        max_chars=max_url_chars,
    )

    draft: Dict[str, Any] = {
        "ok": True,
        "status": "draft_ready",
        "submitted": False,
        "repository": GITHUB_REPO,
        "category": category,
        "labels": labels,
        "title": clean_title,
        "markdown": markdown,
        "githubIssueUrl": github_issue_url,
        "urlTruncated": url_truncated,
    }
    if diagnostics is not None:
        draft["diagnostics"] = diagnostics
    return draft


def _extract_created_issue_url(stdout: str) -> str:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("https://") or line.startswith("http://"):
            return line
    return lines[-1] if lines else ""


def submit_or_prepare_issue(
    *,
    category: str,
    title: str,
    description: str,
    include_diagnostics: bool = False,
    confirm: bool = False,
    max_url_chars: int = MAX_ISSUE_URL_CHARS,
) -> Dict[str, Any]:
    """Create a sanitized draft, and optionally submit via `gh issue create` when confirmed."""
    report = build_issue_draft(
        category=category,
        title=title,
        description=description,
        include_diagnostics=include_diagnostics,
        max_url_chars=max_url_chars,
    )
    if not confirm:
        return report

    gh_bin = shutil.which("gh")
    if not gh_bin:
        report["fallbackReason"] = "gh_not_installed"
        return report

    try:
        auth_proc = subprocess.run(
            [gh_bin, "auth", "status"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        report["fallbackReason"] = "gh_not_authenticated"
        return report
    if auth_proc.returncode != 0:
        report["fallbackReason"] = "gh_not_authenticated"
        return report

    create_cmd = [
        gh_bin,
        "issue",
        "create",
        "--repo",
        GITHUB_REPO,
        "--title",
        report["title"],
        "--body-file",
        "-",
        "--label",
        ",".join(report["labels"]),
    ]
    try:
        create_proc = subprocess.run(
            create_cmd,
            input=report["markdown"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        report["ok"] = False
        report["status"] = "gh_failed"
        report["error"] = str(exc)
        return report
    if create_proc.returncode != 0:
        detail = (create_proc.stderr or create_proc.stdout).strip()[:400]
        report["ok"] = False
        report["status"] = "gh_failed"
        report["error"] = detail or f"gh issue create exited with status {create_proc.returncode}"
        return report

    report["status"] = "submitted"
    report["submitted"] = True
    report["issueUrl"] = _extract_created_issue_url(create_proc.stdout)
    return report


def build_parser(prog: str = "echoframe report-issue") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Create a local sanitized GitHub Issue draft and pre-filled issue URL for EchoFrame "
            "(zero cloud phone-home; pass --confirm to submit via authenticated `gh`)."
        ),
    )
    p.add_argument(
        "--category",
        required=True,
        choices=VALID_CATEGORIES,
        help="Issue category label (added alongside `agent-report`).",
    )
    p.add_argument(
        "--title",
        required=True,
        help=f"Single-line issue title ({TITLE_MIN_LEN}..{TITLE_MAX_LEN} chars).",
    )
    p.add_argument(
        "--description",
        required=True,
        help=f"Issue description ({DESCRIPTION_MIN_LEN}..{DESCRIPTION_MAX_LEN} chars).",
    )
    p.add_argument(
        "--include-diagnostics",
        action="store_true",
        help="Include an auto-sanitized EchoFrame version and OS summary (home dirs replaced with ~/).",
    )
    p.add_argument(
        "--confirm",
        action="store_true",
        help="Submit the sanitized issue via `gh issue create` if `gh` is authenticated; otherwise return the pre-filled URL.",
    )
    p.add_argument("--json", action="store_true", help="Print the full JSON response.")
    return p


def main(argv: Optional[List[str]] = None, *, prog: str = "echoframe report-issue") -> int:
    parser = build_parser(prog=prog)
    args = parser.parse_args(argv)

    try:
        report = submit_or_prepare_issue(
            category=args.category,
            title=args.title,
            description=args.description,
            include_diagnostics=args.include_diagnostics,
            confirm=args.confirm,
        )
    except IssueValidationError as exc:
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "status": "validation_error",
                        "code": exc.code,
                        "error": str(exc),
                        "findings": exc.findings,
                    },
                    indent=2,
                )
            )
        else:
            print(f"Error ({exc.code}): {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    elif report["submitted"]:
        print(f"Issue created: {report['issueUrl']}")
    elif not report["ok"]:
        print(f"gh issue create failed: {report['error']}", file=sys.stderr)
        print(f"Pre-filled GitHub Issue URL: {report['githubIssueUrl']}", file=sys.stderr)
    else:
        reason = report.get("fallbackReason")
        if reason == "gh_not_installed":
            print("`gh` CLI not found; falling back to pre-filled GitHub Issue URL.")
        elif reason == "gh_not_authenticated":
            print("`gh` CLI not authenticated; falling back to pre-filled GitHub Issue URL.")
        else:
            print("Draft ready (not submitted; pass --confirm to submit via `gh`).")
        print(f"GitHub Issue URL: {report['githubIssueUrl']}")
        if report["urlTruncated"]:
            print("\nURL truncated to fit GitHub length limit. Full markdown draft:\n")
            print(report["markdown"])

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

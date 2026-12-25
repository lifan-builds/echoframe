# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pytest

from echoframe import cli, report_issue


def test_build_issue_draft_valid_and_url_structure() -> None:
    draft = report_issue.build_issue_draft(
        category="bug",
        title="Diptych pairing skips square crops",
        description=(
            "Running echoframe demo with ~/Pictures/iPhone-Export on 127.0.0.1 "
            "and 0.0.0.0 sinkhole checks skips portrait candidates."
        ),
    )

    assert draft["ok"] is True
    assert draft["status"] == "draft_ready"
    assert draft["submitted"] is False
    assert draft["labels"] == ["agent-report", "bug"]
    assert draft["urlTruncated"] is False

    url = draft["githubIssueUrl"]
    assert url.startswith("https://github.com/lifan-builds/echoframe/issues/new?")
    assert "labels=agent-report,bug" in url
    assert len(url) <= report_issue.MAX_ISSUE_URL_CHARS

    parsed = urlsplit(url)
    params = parse_qs(parsed.query)
    assert params["title"] == ["Diptych pairing skips square crops"]
    assert params["labels"] == ["agent-report,bug"]
    assert "### Description" in params["body"][0]
    assert "~/Pictures/iPhone-Export" in params["body"][0]


def test_include_diagnostics_replaces_home_dirs_with_tilde() -> None:
    fake_home = Path("/Users/alice")
    fake_cwd = Path("/Users/alice/projects/echoframe")
    with (
        mock.patch.object(Path, "home", return_value=fake_home),
        mock.patch.object(Path, "cwd", return_value=fake_cwd),
        mock.patch.object(report_issue.sys, "executable", "/Users/alice/.venv/bin/python"),
    ):
        draft = report_issue.build_issue_draft(
            category="compatibility",
            title="Echo Show Vega OS playback stalls",
            description="Ambient slideshow stops advancing after two hours of playback.",
            include_diagnostics=True,
        )

    assert draft["status"] == "draft_ready"
    diag = draft["diagnostics"]
    assert diag["cwd"] == "~/projects/echoframe"
    assert diag["executable"] == "~/.venv/bin/python"
    assert "/Users/alice" not in draft["markdown"]
    assert "/Users/alice" not in draft["githubIssueUrl"]
    assert "### Diagnostics" in draft["markdown"]


def test_schema_validation_bounds() -> None:
    with pytest.raises(report_issue.IssueValidationError) as exc_cat:
        report_issue.build_issue_draft(
            category="invalid_cat",
            title="Valid title",
            description="Valid description text here.",
        )
    assert exc_cat.value.code == "invalid_category"

    with pytest.raises(report_issue.IssueValidationError) as exc_short_title:
        report_issue.build_issue_draft(
            category="bug",
            title="ab",
            description="Valid description text here.",
        )
    assert exc_short_title.value.code == "invalid_title"

    with pytest.raises(report_issue.IssueValidationError) as exc_multiline:
        report_issue.build_issue_draft(
            category="bug",
            title="First line\nSecond line",
            description="Valid description text here.",
        )
    assert exc_multiline.value.code == "invalid_title"

    with pytest.raises(report_issue.IssueValidationError) as exc_long_title:
        report_issue.build_issue_draft(
            category="bug",
            title="x" * (report_issue.TITLE_MAX_LEN + 1),
            description="Valid description text here.",
        )
    assert exc_long_title.value.code == "invalid_title"

    with pytest.raises(report_issue.IssueValidationError) as exc_short_desc:
        report_issue.build_issue_draft(
            category="docs",
            title="Valid title",
            description="too short",
        )
    assert exc_short_desc.value.code == "invalid_description"

    with pytest.raises(report_issue.IssueValidationError) as exc_long_desc:
        report_issue.build_issue_draft(
            category="docs",
            title="Valid title",
            description="a" * (report_issue.DESCRIPTION_MAX_LEN + 1),
        )
    assert exc_long_desc.value.code == "invalid_description"

    # 4000 4-byte emoji chars (16000 B) + 120 4-byte emoji title (480 B) exceeds 16384 B (16 KiB) cap
    with pytest.raises(report_issue.IssueValidationError) as exc_16k:
        report_issue.build_issue_draft(
            category="other",
            title="\U0001f4f7" * 120,
            description="\U0001f4f7" * 4000,
        )
    assert exc_16k.value.code == "payload_too_large"


def test_url_length_cap_and_markdown_fallback() -> None:
    # Percent-encoded brackets/quotes/newlines push the query URL well past 6000 chars
    long_desc = ('[frame/pair] {"step": "render"}; retrying!\n' * 92).strip()
    assert len(long_desc) <= report_issue.DESCRIPTION_MAX_LEN

    draft = report_issue.build_issue_draft(
        category="wrong_behavior",
        title="Long issue description triggers URL truncation cap",
        description=long_desc,
    )

    assert draft["urlTruncated"] is True
    assert len(draft["githubIssueUrl"]) <= report_issue.MAX_ISSUE_URL_CHARS
    assert long_desc in draft["markdown"]

    parsed = urlsplit(draft["githubIssueUrl"])
    url_body = parse_qs(parsed.query)["body"][0]
    assert "Truncated to fit GitHub Issue URL limit" in url_body

    out = io.StringIO()
    with redirect_stdout(out):
        code = report_issue.main(
            [
                "--category",
                "wrong_behavior",
                "--title",
                "Long issue description triggers URL truncation cap",
                "--description",
                long_desc,
            ]
        )
    assert code == 0
    rendered = out.getvalue()
    assert "Full markdown draft:" in rendered
    assert long_desc in rendered


@pytest.mark.parametrize(
    ("secret_text", "expected_rule"),
    [
        ("-----BEGIN OPENSSH PRIVATE KEY-----\nabcdef", "private_key"),
        ("OpenAI key sk-proj-abc1234567890xyz failed", "api_key"),
        ("GitHub token ghp_1234567890abcdef123456 failed", "github_token"),
        ("AWS key AKIAIOSFODNN7EXAMPLE in logs", "aws_access_key"),
        (
            "JWT eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            "jwt",
        ),
        ("Header Authorization: Bearer super_secret_token_999", "auth_header"),
        ("Header Cookie: session_id=abc123def456", "cookie_header"),
        ('{"openai_api_key": "abc", "amazon_album_id": "album123"}', "profile_json"),
        ("Echo Show serial G0911M0794250ABC failed", "device_serial"),
        ('{"deviceSerialNumber": "ABCD1234EFGH5678"}', "device_serial"),
        ("iPhone UDID 00008110-001234567890123E disconnected", "device_serial"),
        ("Deploying to webOS TV at 192.168.1.42 timed out", "private_or_tv_ip"),
        ("Ran deploy_webos_tv --tv-ip 203.0.113.55 and hung", "private_or_tv_ip"),
        ("Router MAC aa:bb:cc:dd:ee:ff dropped connection", "mac_address"),
        ("Contact me at alice@example.com for details", "email"),
        ("Accidentally pasted SSN 123-45-6789 in note", "ssn"),
        ("Billing card 4532-0151-1283-0366 declined", "card_number"),
        ("Call me at +1-415-555-0199 about this bug", "phone_number"),
        ("Crash reading /Users/alice/Pictures/img.heic", "home_path"),
        ("Crash reading /home/bob/data/album.json", "home_path"),
        (r"Crash reading C:\Users\alice\Pictures\img.jpg", "home_path"),
    ],
)
def test_sanitizer_hard_rejects_sensitive_content_without_echoing_secret(
    secret_text: str, expected_rule: str
) -> None:
    with pytest.raises(report_issue.IssueValidationError) as exc_info:
        report_issue.build_issue_draft(
            category="bug",
            title="Curation failed during export step",
            description=f"Error reproduced with details: {secret_text}",
        )

    assert exc_info.value.code == "sensitive_content_detected"
    assert expected_rule in exc_info.value.findings
    # Ensure raw secret value is never echoed back in error output
    assert secret_text not in str(exc_info.value)


def test_sanitizer_rejects_secret_in_title_and_never_runs_gh() -> None:
    with mock.patch("echoframe.report_issue.subprocess.run") as run_mock:
        with pytest.raises(report_issue.IssueValidationError) as exc_info:
            report_issue.submit_or_prepare_issue(
                category="bug",
                title="Failure for alice@example.com",
                description="Clean description with enough length for validation.",
                confirm=True,
            )
    assert "email" in exc_info.value.findings
    run_mock.assert_not_called()


def test_confirm_submits_via_authenticated_gh() -> None:
    auth_ok = subprocess.CompletedProcess(["gh", "auth", "status"], 0, stdout="Logged in", stderr="")
    create_ok = subprocess.CompletedProcess(
        ["gh", "issue", "create"],
        0,
        stdout="https://github.com/lifan-builds/echoframe/issues/42\n",
        stderr="",
    )
    with (
        mock.patch("echoframe.report_issue.shutil.which", return_value="/usr/local/bin/gh"),
        mock.patch("echoframe.report_issue.subprocess.run", side_effect=[auth_ok, create_ok]) as run_mock,
    ):
        result = report_issue.submit_or_prepare_issue(
            category="missing_feature",
            title="Support custom diptych border color",
            description="Allow configuring the matte accent color in echoframe curate.",
            confirm=True,
        )

    assert result["ok"] is True
    assert result["status"] == "submitted"
    assert result["submitted"] is True
    assert result["issueUrl"] == "https://github.com/lifan-builds/echoframe/issues/42"
    assert run_mock.call_count == 2
    auth_call, create_call = run_mock.call_args_list
    assert auth_call.args[0] == ["/usr/local/bin/gh", "auth", "status"]
    assert create_call.args[0] == [
        "/usr/local/bin/gh",
        "issue",
        "create",
        "--repo",
        "lifan-builds/echoframe",
        "--title",
        "Support custom diptych border color",
        "--body-file",
        "-",
        "--label",
        "agent-report,missing_feature",
    ]
    assert "### Description" in create_call.kwargs["input"]


def test_confirm_falls_back_to_url_when_gh_missing_or_unauthenticated() -> None:
    with mock.patch("echoframe.report_issue.shutil.which", return_value=None):
        no_gh = report_issue.submit_or_prepare_issue(
            category="bug",
            title="Missing gh binary fallback",
            description="Verify fallback returns githubIssueUrl when gh is absent.",
            confirm=True,
        )
    assert no_gh["ok"] is True
    assert no_gh["status"] == "draft_ready"
    assert no_gh["submitted"] is False
    assert no_gh["fallbackReason"] == "gh_not_installed"
    assert no_gh["githubIssueUrl"].startswith("https://github.com/lifan-builds/echoframe/issues/new?")

    auth_fail = subprocess.CompletedProcess(["gh", "auth", "status"], 1, stdout="", stderr="not logged in")
    with (
        mock.patch("echoframe.report_issue.shutil.which", return_value="/usr/local/bin/gh"),
        mock.patch("echoframe.report_issue.subprocess.run", return_value=auth_fail) as run_mock,
    ):
        unauth = report_issue.submit_or_prepare_issue(
            category="bug",
            title="Unauthenticated gh fallback",
            description="Verify fallback returns githubIssueUrl when gh is not logged in.",
            confirm=True,
        )
    assert unauth["ok"] is True
    assert unauth["status"] == "draft_ready"
    assert unauth["submitted"] is False
    assert unauth["fallbackReason"] == "gh_not_authenticated"
    assert run_mock.call_count == 1


def test_confirm_reports_gh_create_failure_with_url_fallback() -> None:
    auth_ok = subprocess.CompletedProcess(["gh", "auth", "status"], 0, stdout="Logged in", stderr="")
    create_fail = subprocess.CompletedProcess(
        ["gh", "issue", "create"], 1, stdout="", stderr="HTTP 403 forbidden"
    )
    out = io.StringIO()
    err = io.StringIO()
    with (
        mock.patch("echoframe.report_issue.shutil.which", return_value="/usr/local/bin/gh"),
        mock.patch("echoframe.report_issue.subprocess.run", side_effect=[auth_ok, create_fail]),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        code = report_issue.main(
            [
                "--category",
                "bug",
                "--title",
                "Handle gh create failure",
                "--description",
                "Verify failed gh issue create exits 1 and surfaces fallback URL.",
                "--confirm",
                "--json",
            ]
        )

    assert code == 1
    payload = json.loads(out.getvalue())
    assert payload["ok"] is False
    assert payload["status"] == "gh_failed"
    assert "403" in payload["error"]
    assert payload["githubIssueUrl"].startswith("https://github.com/lifan-builds/echoframe/issues/new?")


def test_cli_report_issue_json_and_zero_phone_home() -> None:
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"ECHOFRAME_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI", "PYTEST_CURRENT_TEST"}
    }
    out = io.StringIO()
    err = io.StringIO()
    with (
        mock.patch.dict(os.environ, clean_env, clear=True),
        mock.patch(
            "echoframe.update.get_update_status",
            side_effect=AssertionError("report-issue must not trigger update check"),
        ),
        mock.patch(
            "urllib.request.urlopen",
            side_effect=AssertionError("report-issue draft must stay 100% offline"),
        ),
        mock.patch.object(sys, "stdout", out),
        mock.patch.object(sys, "stderr", err),
    ):
        code = cli.main(
            [
                "report-issue",
                "--category",
                "docs",
                "--title",
                "Clarify NextDNS static IP step",
                "--description",
                "Explain how to open Advanced Options when joining Wi-Fi on Echo Show.",
                "--json",
            ]
        )

    assert code == 0
    payload = json.loads(out.getvalue())
    assert payload["ok"] is True
    assert payload["status"] == "draft_ready"
    assert payload["labels"] == ["agent-report", "docs"]
    assert err.getvalue() == ""

    err_out = io.StringIO()
    with redirect_stdout(err_out):
        bad_code = cli.main(
            [
                "report-issue",
                "--category",
                "bug",
                "--title",
                "Leaked key test",
                "--description",
                "My key sk-proj-secret1234567890 failed during curate.",
                "--json",
            ]
        )
    assert bad_code == 2
    err_payload = json.loads(err_out.getvalue())
    assert err_payload["ok"] is False
    assert err_payload["code"] == "sensitive_content_detected"
    assert "api_key" in err_payload["findings"]
    assert "sk-proj-secret1234567890" not in err_out.getvalue()

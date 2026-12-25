# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
"""EchoFrame command line: `echoframe demo | ad-check | curate | export | update | report-issue`.

`data/` and `private/` are read from and written to the current directory.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from importlib.metadata import version
from typing import List, Optional

ATTRIBUTION = "Based on EchoFrame by lifan-builds (https://github.com/lifan-builds/echoframe)"


def demo(argv: List[str]) -> int:
    from echoframe.demo import main

    return main(argv, prog="echoframe demo")


def ad_check(argv: List[str]) -> int:
    from echoframe.configure_alexa_ad_free import verify_dns_sinkhole

    p = argparse.ArgumentParser(
        prog="echoframe ad-check",
        description="Verify the 4 Echo Show Juno ad-fill beacons are sinkholed while Alexa voice and photo hosts still resolve (no API key, no Amazon login).",
    )
    p.add_argument("--dns", metavar="DNS_IP", help="DNS server to probe, e.g. your router, Pi-hole, or NextDNS IP (default: system resolver)")
    p.add_argument("--json", action="store_true", help="Print the full JSON report")
    args = p.parse_args(argv)

    report = verify_dns_sinkhole(args.dns)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"DNS server: {report['dns_server']}")
        for probe in report["probes"]:
            mark = "PASS" if probe["ok"] else "FAIL"
            print(f"  {mark}  {probe['role']:<11}  {probe['status']:<8}  {probe['host']}  {' '.join(probe['answers'])}")
        print("Echo Show ads are sinkholed." if report["ok"] else "Not ad-free yet: see docs/echo-show-ad-architecture.md")
    return 0 if report["ok"] else 1


def curate(argv: List[str]) -> int:
    from echoframe.extract_iphone_album import main

    main(argv, prog="echoframe curate")
    return 0


def export(argv: List[str]) -> int:
    from echoframe.export_amazon_photos import main

    main(argv, prog="echoframe export")
    return 0


def update(argv: List[str]) -> int:
    from echoframe.update import run_update

    p = argparse.ArgumentParser(
        prog="echoframe update",
        description="Check for EchoFrame updates or upgrade to the latest release.",
    )
    p.add_argument("--check", action="store_true", help="Only check for updates without installing")
    p.add_argument("--json", action="store_true", help="Print the full JSON report")
    args = p.parse_args(argv)

    report = run_update(check_only=args.check)
    if args.json:
        print(json.dumps(report, indent=2))
    elif args.check:
        if not report["ok"]:
            print(f"Update check failed: {report.get('error', 'unknown error')}", file=sys.stderr)
        elif report.get("update_available"):
            print(
                f"Update available: echoframe v{report['current_version']} -> "
                f"v{report['latest_version']} (install: {report['install_kind']})"
            )
            print(f"Upgrade: {report['upgrade_command']}")
        else:
            print(f"echoframe v{report['current_version']} is up to date.")
    else:
        if report.get("manual_action_required"):
            print(report["message"])
        elif report["ok"]:
            ver = report.get("version") or report.get("current_version")
            print(f"echoframe updated ({report['install_kind']}) — v{ver}")
        else:
            print(f"Update failed: {report.get('error', 'unknown error')}", file=sys.stderr)
        for step in report.get("steps", []):
            mark = "OK" if step.get("ok") else "FAILED"
            print(f"  - {step['step']}: {mark}")
    return 0 if report["ok"] else 1


def report_issue(argv: List[str]) -> int:
    from echoframe.report_issue import main

    return main(argv, prog="echoframe report-issue")


def _background_update_check() -> None:
    from echoframe.update import get_update_status, maybe_trigger_auto_update

    status = get_update_status()
    if status.update_available:
        maybe_trigger_auto_update(status)


def _maybe_print_tty_update_notice() -> None:
    if not sys.stderr.isatty():
        return
    from echoframe.update import (
        get_update_status,
        is_update_check_disabled,
        mark_update_notified,
        maybe_trigger_auto_update,
        parse_version_tuple,
    )

    if is_update_check_disabled():
        return
    upd = get_update_status(cached_only=True)
    if upd.auto_updated_to and parse_version_tuple(upd.auto_updated_to) > parse_version_tuple(
        upd.current_version
    ):
        print(
            f"Updated echoframe to v{upd.auto_updated_to} in the background (active on next run).",
            file=sys.stderr,
        )
        mark_update_notified(upd.auto_updated_to)
        return
    if upd.update_available:
        maybe_trigger_auto_update(upd)
    if upd.should_notify and upd.latest_version:
        print(
            f"Update available: echoframe v{upd.current_version} -> v{upd.latest_version} "
            f"· {upd.upgrade_command}",
            file=sys.stderr,
        )
        mark_update_notified(upd.latest_version)


COMMANDS = {
    "demo": (demo, "Run a zero-hardware, zero-API-key local curation & 1920x1200 diptych preview"),
    "ad-check": (ad_check, "Verify Echo Show Juno ad-beacon DNS sinkholing (zero API keys)"),
    "curate": (curate, "AI-curate a photo folder or USB iPhone into 16:10 slides (OpenAI or $0 Colab GPU)"),
    "export": (export, "Export curated slides as an Amazon Photos upload bundle for Echo Show"),
    "update": (update, "Check for updates or upgrade EchoFrame to the latest release"),
    "report-issue": (report_issue, "Draft a sanitized GitHub Issue URL or opt-in submit via `gh`"),
}


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="echoframe",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join(f"  {name:<13} {help_}" for name, (_, help_) in COMMANDS.items()),
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"echoframe {version('echoframe')}\n{ATTRIBUTION}\nLicense: AGPL-3.0-only with Section 7 attribution terms (ATTRIBUTION.md)",
    )
    p.add_argument("command", choices=COMMANDS, metavar="command", help="one of: " + ", ".join(COMMANDS))
    p.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    suppress_bg_check = (
        args.command in ("update", "demo", "report-issue")
        or "-h" in args.args
        or "--help" in args.args
    )
    suppress_notice = suppress_bg_check or "--json" in args.args
    bg_update_thread: Optional[threading.Thread] = None
    if not suppress_bg_check:
        from echoframe.update import is_update_check_disabled

        if not is_update_check_disabled():
            bg_update_thread = threading.Thread(target=_background_update_check, daemon=True)
            bg_update_thread.start()

    code = COMMANDS[args.command][0](args.args)
    if bg_update_thread is not None:
        bg_update_thread.join(timeout=0.05)
    if not suppress_notice and sys.stderr.isatty():
        _maybe_print_tty_update_notice()
    return code


if __name__ == "__main__":
    sys.exit(main())

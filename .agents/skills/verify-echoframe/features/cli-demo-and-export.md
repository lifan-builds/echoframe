# CLI Demo & Export

Covered by `scripts/verify_e2e.py`: version attribution + `AGPL-3.0-only`, subcommand help (including `report-issue`), synthetic `demo` (`contact_sheet.html`, `manifest.json`, diptych + dropped counts), pure-JPEG `export`, and delta clear.

Gotchas:
- `ad-check` probes live DNS (exits `1` without sinkhole); test classification in `tests/test_cli.py`.
- `report-issue` is offline by default (`draft_ready` + pre-filled `githubIssueUrl`; `--confirm` uses `gh` only when authenticated) and hard-rejects secrets, PII, device serials, private/TV IPs, MACs, and raw home paths; see `tests/test_report_issue.py`.
- Keep update checks disabled offline; never open Finder/browser windows headless.

# CLI Demo & Export

Covered by `scripts/verify_e2e.py`: version attribution + `AGPL-3.0-only`, subcommand help, synthetic `demo` (`contact_sheet.html`, `manifest.json`, diptych + dropped counts), pure-JPEG `export`, and delta clear.

Gotchas:
- `ad-check` probes live DNS (exits `1` without sinkhole); test classification in `tests/test_cli.py`.
- Keep update checks disabled offline; never open Finder/browser windows headless.

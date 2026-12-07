# Legal/SPDX, Python Test Suite & Lint Gates

## Sub-features
- Required legal file and AGPL-3.0-only + Section 7 `ATTRIBUTION.md` SPDX header check (`scripts/check_legal.py`)
- Full unit & integration test suite (`pytest`) covering CLI, curation, demo, export, server, standalone, update, webOS, and WhisperLink
- Static lint check (`ruff check`)

## How to get to it (user POV)
Maintainers and GitHub Actions CI run these gates before shipping commits or cutting a tagged release.

## Driving it with CLI
```bash
python3 scripts/check_legal.py
uv run --no-sync pytest -q > "$EF_EVIDENCE/pytest.txt" 2>&1
ruff check echoframe tests scripts
```
Verify: All three commands exit `0` and `pytest.txt` reports all tests passing with zero failures.

## Gotchas
- Every tracked `.py`, `.js`, `.ts`, `.mjs`, `.cjs`, `.jsx`, or `.tsx` file must contain both `SPDX-License-Identifier: AGPL-3.0-only` and `ATTRIBUTION.md` within its first 400 characters or `scripts/check_legal.py` will fail CI.
- CI installs dependencies with `uv sync --locked --group dev`; run `uv lock` whenever modifying dependencies in `pyproject.toml`.

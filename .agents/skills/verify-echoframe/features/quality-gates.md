# Quality Gates

Covered by `scripts/verify_e2e.py`: `scripts/check_legal.py`, `uv run --no-sync pytest -q`, `ruff check echoframe tests scripts`.

Gotchas:
- Tracked `.py`/`.js`/`.ts` files need `SPDX-License-Identifier: AGPL-3.0-only` + `ATTRIBUTION.md` in first 400 chars.
- Run `uv lock` after `pyproject.toml` dependency changes (CI uses `--locked`).

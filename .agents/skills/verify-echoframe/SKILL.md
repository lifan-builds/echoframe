---
name: verify-echoframe
description: "End-to-end verification for EchoFrame (CLI demo/export pipeline, local multi-device album server, legal/SPDX compliance, and test suite). Use whenever proving behavior changes in echoframe."
disable-model-invocation: true
triggers: [user]
---

# Verify EchoFrame

Verification stays 100% local and read-only toward user data: never touch `private/profile.json`, live `data/`, USB iPhones, Amazon Photos, or live Echo Show devices, and never require an OpenAI API key.

## Launch

Isolate `HOME`, working directory, and generated demo/export artifacts in a temporary directory:

```bash
export EF_EVIDENCE="${TMPDIR:-/tmp}/verify-ef-evidence-$(date +%s)"
export EF_SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/verify-ef-scratch.XXXXXX")"
mkdir -p "$EF_EVIDENCE" "$EF_SCRATCH/home" "$EF_SCRATCH/work"
export ECHOFRAME_NO_UPDATE_CHECK=1
export DISABLE_AUTOUPDATER=1
```

Prefer `.venv/bin/echoframe` (or `uv run --no-sync echoframe` / `echoframe` on PATH) and `.venv/bin/python` for `python -m echoframe.serve_album`. Because `echoframe` resolves `data/` and `private/` relative to the current working directory, pass explicit `--out-dir` / `--album-dir` / `--export-dir` / `--delta-dir` / `--sync-state` paths or run inside `$EF_SCRATCH/work`.

## Doctor

```bash
EF_BIN="$PWD/.venv/bin/echoframe"; [ -x "$EF_BIN" ] || EF_BIN="echoframe"
env HOME="$EF_SCRATCH/home" ECHOFRAME_NO_UPDATE_CHECK=1 DISABLE_AUTOUPDATER=1 \
  "$EF_BIN" --version > "$EF_EVIDENCE/version.txt"
env HOME="$EF_SCRATCH/home" ECHOFRAME_NO_UPDATE_CHECK=1 DISABLE_AUTOUPDATER=1 \
  "$EF_BIN" --help > "$EF_EVIDENCE/help.txt"
python3 scripts/check_legal.py > "$EF_EVIDENCE/legal.txt"
```

Verify exit code `0`, `"Based on EchoFrame by lifan-builds (https://github.com/lifan-builds/echoframe)"` and `AGPL-3.0-only` in `version.txt`, all five subcommands (`demo`, `ad-check`, `curate`, `export`, `update`) in `help.txt`, and `Legal check passed:` in `legal.txt`.

## Drive

- **Zero-hardware synthetic demo:** Run `env HOME="$EF_SCRATCH/home" ECHOFRAME_NO_UPDATE_CHECK=1 DISABLE_AUTOUPDATER=1 "$EF_BIN" demo --out-dir "$EF_SCRATCH/demo" --json > "$EF_EVIDENCE/demo.json"` and confirm `ok == true`, curated slides + `1920x1200` diptychs + dropped shots, and `$EF_SCRATCH/demo/contact_sheet.html` exists.
- **Offline Amazon Photos export & delta checkpoint:** Run `"$EF_BIN" export --album-dir "$EF_SCRATCH/demo/album" --export-dir "$EF_SCRATCH/export/ambient_mix" --delta-dir "$EF_SCRATCH/export/delta" --sync-state "$EF_SCRATCH/export/sync_state.json"`, verify pure-JPEG export + delta staging, then re-run with `--mark-synced` and verify the delta folder clears cleanly.
- **Local multi-device album server:** Start `.venv/bin/python -m echoframe.serve_album --host 127.0.0.1 --port 0 --photos "$EF_SCRATCH/demo/album"` from `$EF_SCRATCH/work`, probe `/`, `/gallery`, `/remote`, `/api/status`, `/api/state`, `/api/album`, and `/api/search?q=mountain`, confirm HTTP `200` and curated slide payloads, then stop the server.
- **Test, lint & legal gates:** `python3 scripts/check_legal.py`, `uv run --no-sync pytest -q`, and `ruff check echoframe tests scripts`.

See [features/README.md](features/README.md) for per-feature user POV flows.

## Evidence

Store outputs in `$EF_EVIDENCE/`:
- `version.txt`, `help.txt`, `legal.txt`
- `demo.json` (synthetic curation + `1920x1200` diptych summary)
- `export.txt` (offline Amazon Photos bundle + `--mark-synced` delta verification)
- `server-probes.json` (local album server `/api/status`, `/api/state`, `/api/album`, `/api/search` outputs)
- `pytest.txt` (test suite summary)

## Cleanup

```bash
[ -n "${EF_SERVER_PID:-}" ] && kill "$EF_SERVER_PID" 2>/dev/null || true
rm -rf "$EF_SCRATCH"
ls -la "$EF_EVIDENCE"
```

Confirm `$EF_EVIDENCE` survives teardown and zero stray temp album or background server remains.

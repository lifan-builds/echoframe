# Synthetic Demo, Curation & Amazon Photos Export

## Sub-features
- CLI `--version` AGPL-3.0-only + Section 7 attribution and subcommand `--help` surfaces (`demo`, `ad-check`, `curate`, `export`, `update`)
- Zero-hardware, zero-API-key `echoframe demo` pipeline (synthesizes 12 photos, runs quality/safety/dHash filters, renders `1920x1200` portrait diptychs, writes `manifest.json` + interactive `contact_sheet.html`)
- Offline `echoframe export` pure-JPEG Amazon Photos bundle staging, EXIF dating, and `--mark-synced` delta clearing

## How to get to it (user POV)
A user previews the curation + diptych pipeline locally without an iPhone or OpenAI key, then exports the curated `Ambient Mix` slides into an upload-ready Amazon Photos folder with incremental delta tracking.

## Driving it with CLI
```bash
EF_BIN="$PWD/.venv/bin/echoframe"; [ -x "$EF_BIN" ] || EF_BIN="echoframe"
for sub in demo ad-check curate export update; do
  env HOME="$EF_SCRATCH/home" ECHOFRAME_NO_UPDATE_CHECK=1 DISABLE_AUTOUPDATER=1 \
    "$EF_BIN" "$sub" --help > /dev/null
done
env HOME="$EF_SCRATCH/home" ECHOFRAME_NO_UPDATE_CHECK=1 DISABLE_AUTOUPDATER=1 \
  "$EF_BIN" demo --out-dir "$EF_SCRATCH/demo" --json > "$EF_EVIDENCE/demo.json"
test -f "$EF_SCRATCH/demo/contact_sheet.html"
test -f "$EF_SCRATCH/demo/album/manifest.json"
{
  env HOME="$EF_SCRATCH/home" ECHOFRAME_NO_UPDATE_CHECK=1 DISABLE_AUTOUPDATER=1 \
    "$EF_BIN" export \
      --album-dir "$EF_SCRATCH/demo/album" \
      --export-dir "$EF_SCRATCH/export/ambient_mix" \
      --delta-dir "$EF_SCRATCH/export/delta" \
      --sync-state "$EF_SCRATCH/export/sync_state.json"
  echo "--- mark-synced ---"
  env HOME="$EF_SCRATCH/home" ECHOFRAME_NO_UPDATE_CHECK=1 DISABLE_AUTOUPDATER=1 \
    "$EF_BIN" export \
      --album-dir "$EF_SCRATCH/demo/album" \
      --export-dir "$EF_SCRATCH/export/ambient_mix" \
      --delta-dir "$EF_SCRATCH/export/delta" \
      --sync-state "$EF_SCRATCH/export/sync_state.json" \
      --mark-synced
} > "$EF_EVIDENCE/export.txt"
```
Verify: Every command exits `0`; `demo.json` has `"ok": true`, `raw_photos == 12`, `diptych_slides >= 1`, and `dropped_photos >= 1`; `ambient_mix/` contains only `.jpg` files; and `delta/` is empty after `--mark-synced`.

## Gotchas
- `echoframe ad-check` probes live DNS (`dig`) and intentionally exits `1` whenever Juno ad beacons are not sinkholed on the host resolver—verify DNS classification logic via `tests/test_cli.py` instead of expecting exit `0` on arbitrary networks.
- `echoframe update --check` queries GitHub over HTTPS unless mocked; keep verification offline and disable background update checks via `ECHOFRAME_NO_UPDATE_CHECK=1 DISABLE_AUTOUPDATER=1`.
- Never pass `--reveal` or `--open-amazon-photos` in headless verification runs.

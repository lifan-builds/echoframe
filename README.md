# EchoFrame

Make your Echo Show worth keeping on the counter again — turning thousands of buried iPhone photos into a calm, ad-free, **AI-native ambient photo album** that runs **24/7 with your Mac closed and your iPhone unplugged**.

- **Overview & Interactive Architecture:** [https://clifan.com/echoframe/](https://clifan.com/echoframe/)
- **Echo Show Vega OS & Fire OS Ad Analysis:** [`docs/echo-show-ad-architecture.md`](docs/echo-show-ad-architecture.md)

---

## The Story Behind EchoFrame

Most households have thousands of great photos sitting unread inside an iPhone camera roll—dinners with friends, dogs, mountain trips, family milestones—and an Echo Show sitting in the kitchen or entryway that mostly shows cooking timers and full-screen "Sponsored" ads for dish sponges.

Even dedicated $200 Wi-Fi frames go stale because nobody keeps up with manually dragging photos into an album every month, while dumping a raw camera roll onto a horizontal screen surfaces parking receipts, screenshots, 15-shot burst duplicates, and vertical 9:16 portraits chopped across people's foreheads.

**EchoFrame** fixes both halves—acting like a thoughtful gallery editor over your raw iPhone library and reclaiming Echo Show hardware so it stays quiet and useful:

1. **AI-Native Curation Over Your Raw iPhone Library (`echoframe curate` + `swift/USBCameraBridge.swift`):**
   - Scans any exported photo folder (`--source-dir`) or reads directly from a USB-connected iPhone on macOS via `ImageCaptureCore` (strictly read-only, zero iCloud required).
   - Scores every shot with OpenAI Vision (`gpt-4.1-mini`) or open-weights Colab GPUs (`Qwen2.5-VL-7B-Instruct` + `SigLIP2` for **$0 API spend**) to drop receipts, screenshots, clutter, closed eyes, and private/awkward frames while surfacing food, pets, family, travel, and quiet scenery.
   - Deduplicates bursts (`64-bit dHash` + 2-hour/daily caps) and paces memories across every year and season in your archive so one recent trip never drowns out five years of life.
2. **Zero-Crop `1920×1200` (`16:10`) Museum Diptychs:**
   - Detects `focal_xy` face/subject coordinates and pairs vertical iPhone portraits that share color mood (`warm_gold`, `alpine_cool`, `lush_green`, `soft_neutral`, `vibrant`) and capture windows side by side on a `#0b0e13` + dominant-accent matte—so `1024×600` and `960×480` screens never clip foreheads.
3. **Search & Cast by Memory (`text-embedding-3-large` / `SigLIP2`):**
   - Indexes every slide semantically so you can open `/remote` or `/gallery` on your phone, type *"snowy mountain ski trip"* or *"shared hotpot dinner"*, and cast that exact mood across your home displays.
4. **Reclaiming Echo Show From "Sponsored" Ads (`echoframe ad-check` + [`docs/echo-show-ad-architecture.md`](docs/echo-show-ad-architecture.md)):**
   - Reverse-engineered from Vega OS 1.3 (`hypnos`) and Fire OS 5.5 (`knight`): sinkholes the 4 outbound `Juno` ad-fill beacons (`advertising.amazon.dev`, `jet.amazon`, `amazon-adsystem.com`, `unagi-na.amazon.com`) via Echo Show's built-in Wi-Fi `DNS 1 / DNS 2` or NextDNS while keeping Alexa voice, timers, and `m.media-amazon.com` photos working, paired with rolling 3-hour `"Start Photo Frame"` routines and lossless EXIF-dated `2048px` sync (`~390` slides = `~286 MB`, `< 6%` of Amazon Photos' free 5 GB tier).

---

## Quick Start

### 1. Try the Zero-Hardware, Zero-API-Key Demo

Preview the real EchoFrame technical quality gates, safety filter, `64-bit dHash` burst deduplication, and `1920×1200` (`16:10`) museum-matte portrait diptych pairing locally—no iPhone, Echo Show, Apple Photos, or API key required:

```bash
uvx --from git+https://github.com/lifan-builds/echoframe echoframe demo
```

*(Pass `--open` to launch the interactive `contact_sheet.html` preview in your browser automatically. Always include `--from git+...`—the `echoframe` name on PyPI currently belongs to an unrelated project.)*

`echoframe demo` synthesizes a 12-photo mini library (sharp landscapes, harmonious portrait pairs, plus a receipt, blurry frame, low-res thumbnail, and burst duplicate), runs the real curation/pairing pipeline, and writes curated slides + an interactive `contact_sheet.html` preview to a temporary folder (or pass `--out-dir ./demo-preview` and `--json`).

To use all commands without cloning, add a shell alias:

```bash
alias echoframe='uvx --from git+https://github.com/lifan-builds/echoframe echoframe'
echoframe --help
```

`echoframe` reads and writes `data/` (curated album + exports) and `private/profile.json` in the directory you run it from.

### 2. Check Whether Echo Show Ads Are Already Blocked (Zero API Keys)

```bash
echoframe ad-check                        # probe your system resolver
echoframe ad-check --dns 192.168.1.1      # probe your router / Pi-hole / NextDNS IP
```

Passes when the 4 Juno ad-fill beacons (`advertising.amazon.dev`, `jet.amazon`, `amazon-adsystem.com`, `unagi-na.amazon.com`) resolve to `0.0.0.0`/NXDOMAIN while `m.media-amazon.com` and `avs-alexa-*.amazon.com` still resolve; exits `1` otherwise (`--json` for the full report). No Amazon login or OpenAI key needed; only `dig` must be installed.

### 3. Curate Your iPhone Photos & Render `16:10` Diptychs

Point EchoFrame at any exported folder of iPhone photos (HEIC/JPEG/PNG/WebP):

```bash
export OPENAI_API_KEY="sk-..."
echoframe curate --source-dir ~/Pictures/iPhone-Export
```

#### `$0` Colab GPU Curation (Zero OpenAI API Key)

Curate 10,000+ photos for `$0` API spend using `Qwen/Qwen2.5-VL-7B-Instruct` + `google/siglip2-so400m-patch14-384` on Google Colab (`L4`/`A100`/`H100`) or any local vLLM/OpenAI-compatible GPU server—preserving every safety gate, `focal_xy` `1920×1200` diptych, and resumable cache:

```bash
# Option A: Offline Google Drive / Colab batch (only 640px thumbs leave your Mac; 2048px masters stay local)
echoframe curate --source-dir ~/Pictures/iPhone-Export --export-batch data/colab_batch.json
# -> Run echoframe_gpu_curator.ipynb on Colab GPU -> produces colab_results.json
echoframe curate --source-dir ~/Pictures/iPhone-Export --import-results data/colab_results.json

# Option B: Live Colab tunnel / local vLLM OpenAI-compatible endpoint
echoframe curate --source-dir ~/Pictures/iPhone-Export --backend colab \
  --vision-base-url http://127.0.0.1:8000/v1 --api-key "$COLAB_API_KEY"
```

*(Optional macOS direct USB mode — zero iCloud required: from a clone, compile the read-only `ImageCaptureCore` daemon with `swiftc -O swift/USBCameraBridge.swift -o data/bin/USBCameraBridge`, connect and unlock your iPhone, and run `./data/bin/USBCameraBridge ./data/usb_daemon` to pull `2048px` masters automatically.)*

### 4. Export for Native 24/7 Echo Show Playback (Zero Mac Open)

```bash
echoframe export --reveal
```

Upload the deduplicated `16:10` JPEGs in `data/export/amazon_photos_ambient_mix/` to an Amazon Photos album (e.g. **`Ambient Mix`**) and bind your Echo Show(s) to that album at `https://www.amazon.com/photos/device-personalization`. Future runs stage only changed JPEGs in `data/export/amazon_photos_delta/`.

### 5. Silence Echo Show "Sponsored" Ads

See [`docs/echo-show-ad-architecture.md`](docs/echo-show-ad-architecture.md) for the full Vega OS / Fire OS breakdown:
1. **Sinkhole the 4 Juno ad-fill domains** (`advertising.amazon.dev`, `jet.amazon`, `amazon-adsystem.com`, `unagi-na.amazon.com`) on a dedicated NextDNS / Pi-hole profile—either per-Echo via *Settings -> Network -> Forget Wi-Fi -> Rejoin -> See Advanced Options -> IP Settings: Static -> DNS 1 / DNS 2* or on your router—while leaving `m.media-amazon.com`, `avs-alexa-*.amazon.com`, and `ntp-g7g.amazon.com` unblocked.
2. **Automate 3-hour `"Start Photo Frame"` routines** across your Echo Shows (via the Alexa app or `python3 -m echoframe.configure_alexa_ad_free --apply-routines` from a clone). Re-run `echoframe ad-check` to confirm.

### 6. Optional: Local LAN Server or Private Cloudflare R2 Web Frame

The release wheel includes the LAN server and web UI. Run the command below in the environment where you installed the wheel. From a clone, use `uv run python` in place of `python`.

```bash
# Serve /, /gallery, and /remote over home Wi-Fi:
WIFI_IP=$(ipconfig getifaddr en0)
python -m echoframe.serve_album --host "$WIFI_IP" --port 8765
```

| Route | Purpose |
| :--- | :--- |
| `http://<WIFI_IP>:8765/?autostart=1` | **Ambient Display** — ES5 dual-buffer crossfade, `1920×1200` diptychs, dominant-color radial glow, offline `sw.js` cache |
| `http://<WIFI_IP>:8765/gallery` | **Semantic Gallery** — Natural-language `text-embedding-3-large` search, channel tabs, one-click cast & hide |
| `http://<WIFI_IP>:8765/remote` | **Pocket Remote** — Transport (`Prev` / `Pause` / `Next`), prompt casting, cadence (`10s / 30s / 60s / 5m`), live display heartbeats |

For Cloudflare or webOS, start from a clone (`git clone https://github.com/lifan-builds/echoframe.git && cd echoframe && uv sync`). To deploy an always-on private edge mirror on Cloudflare Workers + R2 (`$0/mo` free tier), copy `wrangler.jsonc.example` to `wrangler.jsonc` and run `uv run python -m echoframe.stage_cloud_bundle --generate-key` + `--push`.

### 7. Optional: Rooted LG webOS TV Idle Screensaver, No Signal Gallery & TV App

If you have a rooted LG webOS TV (webOS 5+ with Homebrew / Telnet), you can deploy all curated slides as `1920×1080` `16:9` baseline JPEGs directly onto TV internal storage (`/media/developer/echoframe`) for 24/7 offline playback with zero Mac required:

```bash
uv run python -m echoframe.deploy_webos_tv --tv-ip <TV_IP>
```

- **System Idle Screensaver (`com.webos.app.screensaver`):** Boot-persistent `mount --bind` QML overlay with dual-`Image` crossfades, dominant-color matte, captions, and clock pill.
- **No Signal HDMI Screen (`com.webos.app.inputcommon`):** Full-screen `16:9` `Ambient Mix` photo slideshow on unused inputs.
- **Launchable `EchoFrame` TV App (`com.echoframe.webos`) + LAN Remote:** Local Node.js server on port `18663` serving `/`, `/gallery`, and `/remote` over home Wi-Fi.

---

## Repository Layout

| Path | Description |
| :--- | :--- |
| `echoframe/cli.py` | `echoframe` console entrypoint: `demo`, `ad-check`, `curate`, `export`, `update`, `report-issue` |
| `echoframe/report_issue.py` | Local sanitized GitHub Issue draft builder, URL-capped pre-filled issue link, and opt-in `gh issue create` submitter |
| `echoframe/demo.py` | Zero-hardware, zero-API-key synthetic mini photo library, real curation/diptych pipeline run, and interactive `contact_sheet.html` preview |
| `echoframe/extract_iphone_album.py` | AI Vision safety/aesthetic pass, temporal & `dHash` deduplication, `focal_xy` `1920×1200` portrait diptych renderer, and `text-embedding-3-large` indexer |
| `echoframe/export_amazon_photos.py` | Lossless EXIF `DateTimeOriginal` injector, solo-portrait `16:10` gallery matter, and SHA-256 incremental delta exporter |
| `echoframe/configure_alexa_ad_free.py` | Alexa `behaviors/automations` 3-hour Photo Frame scheduler, live preview trigger, and DNS sinkhole verifier |
| `echoframe/serve_album.py` | Zero-dependency multi-device HTTP server (`/`, `/gallery`, `/remote`, semantic/lexical search, display heartbeats) |
| `echoframe/deploy_webos_tv.py` + `webos/` | Standalone LG webOS TV exporter/deployer (QML idle screensaver, No Signal full-screen gallery, local `:18663` server, and `com.echoframe.webos` `.ipk` app) |
| `echoframe/stage_cloud_bundle.py` + `cloudflare/worker.js` | Private 256-bit token-gated Cloudflare Worker + `float16` edge vector search + Private R2 sync |
| `echoframe/instant_share.py` + `whisperlink_info.py` | Account-free Echo Show Gen 1 Silk Instant Share J-PAKE launcher (`NIST-3072`) & read-only WhisperLink discovery |
| `swift/USBCameraBridge.swift` | Read-only macOS `ImageCaptureCore` iPhone USB catalog, `640px` thumbnail, and `2048px` master downloader |

## Reporting Issues

Generate a local, sanitized GitHub Issue draft and pre-filled issue URL (zero cloud phone-home; secrets, PII, `profile.json` fields, device serials, private/TV IPs, MACs, and raw user home paths are hard-rejected rather than silently stripped):

```bash
echoframe report-issue \
  --category bug \
  --title "Short single-line summary" \
  --description "Steps to reproduce and observed vs. expected behavior." \
  --include-diagnostics \
  --json
```

By default, `echoframe report-issue` stays 100% offline and returns a pre-filled `githubIssueUrl` (with full markdown fallback if the URL exceeds ~6000 chars). Pass `--confirm` to submit directly via `gh issue create` when `gh` is authenticated (falling back to `githubIssueUrl` otherwise).

## Updates

`echoframe` checks for newer releases in the background and automatically updates `uvx`, `uv tool`, `pipx`, and writable `pip` installs with zero startup latency (developer `git` checkouts, Homebrew, and read-only system installs are never auto-updated; run `echoframe update` or `echoframe update --check` anytime).

- Disable background auto-updates: `DISABLE_AUTOUPDATER=1` or `ECHOFRAME_NO_AUTO_UPDATE=1`
- Disable update checks completely: `ECHOFRAME_NO_UPDATE_CHECK=1` (also disabled automatically in `CI`)

## Verification

```bash
uv run --group dev pytest -q
node --check web/album.js
node --check web/sw.js
node --check web/gallery.js
node --check web/remote.js
node --check cloudflare/worker.js
node --check webos/tv_server.js
```

## License

Open source under [AGPL-3.0-only](https://github.com/lifan-builds/echoframe/blob/main/LICENSE), with Section 7 attribution terms in [ATTRIBUTION.md](https://github.com/lifan-builds/echoframe/blob/main/ATTRIBUTION.md) and legal notices in [NOTICE](https://github.com/lifan-builds/echoframe/blob/main/NOTICE). Copies and modified versions must keep this credit in their README and `--version` or About output and mark their changes:

> Based on EchoFrame by lifan-builds (https://github.com/lifan-builds/echoframe)

Under AGPL-3.0 Section 13, anyone modifying or hosting EchoFrame for remote network interaction (such as a hosted web frame or Cloudflare Worker) must prominently offer all users the Complete Corresponding Source under `AGPL-3.0-only`. **EchoFrame**, `echoframe`, and **lifan-builds** are trademarks of lifan-builds; no trademark rights are granted (see [TRADEMARKS.md](https://github.com/lifan-builds/echoframe/blob/main/TRADEMARKS.md)).

Copyright © 2026 [lifan-builds](https://github.com/lifan-builds). Pull requests are welcome under [CONTRIBUTING.md](https://github.com/lifan-builds/echoframe/blob/main/CONTRIBUTING.md) with a one-time [CLA](https://github.com/lifan-builds/echoframe/blob/main/CLA.md). For licensing outside AGPL, open an issue.

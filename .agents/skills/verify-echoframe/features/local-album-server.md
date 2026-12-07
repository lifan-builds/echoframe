# Local Ambient Frame, Gallery, Remote & Search Server

## Sub-features
- Multi-device web surfaces: ambient frame (`/`), gallery browser (`/gallery`), and pocket remote (`/remote`)
- Curated album state and status APIs (`/api/status`, `/api/state`, `/api/album`)
- Offline lexical search fallback (`/api/search?q=...`) and static slide/diptych JPEG serving (`/photos/...`, `/diptychs/...`)

## How to get to it (user POV)
A user starts the local Python HTTP server against a curated album directory and opens the frame, gallery, or phone remote on `127.0.0.1` without external cloud dependencies.

## Driving it with CLI
```bash
EF_PY="$PWD/.venv/bin/python"; [ -x "$EF_PY" ] || EF_PY="python3"
(cd "$EF_SCRATCH/work" && env HOME="$EF_SCRATCH/home" \
  "$EF_PY" -m echoframe.serve_album --host 127.0.0.1 --port 0 \
  --photos "$EF_SCRATCH/demo/album" > "$EF_SCRATCH/server.log" 2>&1) &
EF_SERVER_PID=$!

EF_URL=""
for _ in $(seq 1 40); do
  EF_URL="$(sed -n 's|^Ambient Frame: \(http://127\.0\.0\.1:[0-9]*\)/$|\1|p' "$EF_SCRATCH/server.log" | head -n 1)"
  [ -n "$EF_URL" ] && break
  sleep 0.1
done
test -n "$EF_URL"

curl -fsS "$EF_URL/" > /dev/null
curl -fsS "$EF_URL/gallery" > /dev/null
curl -fsS "$EF_URL/remote" > /dev/null
"$EF_PY" - "$EF_URL" > "$EF_EVIDENCE/server-probes.json" <<'PY'
import json, sys, urllib.request
base = sys.argv[1]
out = {}
for key, path in [
    ("status", "/api/status"),
    ("state", "/api/state"),
    ("album", "/api/album"),
    ("search", "/api/search?q=mountain"),
]:
    with urllib.request.urlopen(base + path, timeout=5) as resp:
        assert resp.status == 200, (path, resp.status)
        out[key] = json.loads(resp.read().decode("utf-8"))
first_src = out["state"]["slides"][0]["src"]
with urllib.request.urlopen(base + first_src, timeout=5) as resp:
    assert resp.status == 200 and resp.headers.get("Content-Type") == "image/jpeg"
    out["sample_slide_bytes"] = len(resp.read())
assert out["status"]["slide_count"] == len(out["state"]["slides"]) > 0
print(json.dumps({
    "url": base,
    "slide_count": out["status"]["slide_count"],
    "channel_count": len(out["state"]["channels"]),
    "album_photos": len(out["album"]["photos"]),
    "search_results": len(out["search"]["results"]),
    "sample_slide_src": first_src,
    "sample_slide_bytes": out["sample_slide_bytes"],
}, indent=2))
PY
kill "$EF_SERVER_PID" && wait "$EF_SERVER_PID" 2>/dev/null || true
unset EF_SERVER_PID
```
Verify: All HTML routes return HTTP `200`, `server-probes.json` records `slide_count > 0`, `channel_count > 0`, `album_photos > 0`, valid `search_results`, and a non-empty `image/jpeg` slide response.

## Gotchas
- Launch `serve_album` from `$EF_SCRATCH/work` so it never reads a local `private/profile.json` in the repo root.
- Always bind `--host 127.0.0.1 --port 0` so verification uses an ephemeral localhost port and never exposes a LAN socket or collides with port `8765`.
